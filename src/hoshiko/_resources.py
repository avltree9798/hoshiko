"""Server resource storage for independently identified KV, buckets, and queues.

Metadata lives in DATA_DIR/resources/resources.sqlite3; bucket bodies live in blobs/.
Operations are serialized by the store lock and dispatched from worker threads.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

MAX_KV_KEY = 512
MAX_KV_METADATA = 1024
MAX_R2_KEY = 1024
MAX_LIST = 1000
MAX_QUEUE_MESSAGE = 128 * 1024
MAX_QUEUE_BATCH = 100
MIN_KV_TTL = 60


class ResourceError(ValueError):
    """The request was invalid; reported to the application as an exception."""


def _cursor(offset_key: str) -> str:
    return base64.urlsafe_b64encode(offset_key.encode()).decode().rstrip("=")


def _uncursor(cursor: str | None) -> str:
    if not cursor:
        return ""
    try:
        return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except Exception as exc:  # noqa: BLE001
        raise ResourceError("invalid cursor") from exc


class ResourceStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.blobs = self.root / "blobs"
        self.blobs.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.root / "resources.sqlite3", autocommit=True, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS response_cache (
                namespace TEXT, url TEXT, headers TEXT, expires REAL, body BLOB,
                PRIMARY KEY(namespace,url)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS response_cache_expiry ON response_cache(expires);
            CREATE TABLE IF NOT EXISTS rate_limits (
                namespace TEXT NOT NULL, key TEXT NOT NULL, period INTEGER NOT NULL,
                expires INTEGER NOT NULL, count INTEGER NOT NULL,
                PRIMARY KEY (namespace, key, period)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS rate_limits_expiry ON rate_limits (expires);
            CREATE TABLE IF NOT EXISTS kv (
                namespace TEXT NOT NULL, key TEXT NOT NULL, value BLOB NOT NULL,
                metadata TEXT, expiration REAL, PRIMARY KEY (namespace, key)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS r2 (
                bucket TEXT NOT NULL, key TEXT NOT NULL, size INTEGER NOT NULL, etag TEXT NOT NULL,
                version TEXT NOT NULL, uploaded REAL NOT NULL, http_metadata TEXT NOT NULL,
                custom_metadata TEXT NOT NULL, blob TEXT NOT NULL, PRIMARY KEY (bucket, key)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS queue (
                id TEXT PRIMARY KEY, queue TEXT NOT NULL, body BLOB NOT NULL, content_type TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, visible_at REAL NOT NULL, created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS queue_ready ON queue (queue, visible_at);
            """
        )
        if 'origin_queue' not in {r[1] for r in self.conn.execute('PRAGMA table_info(queue)')}:
            self.conn.execute('ALTER TABLE queue ADD COLUMN origin_queue TEXT')
        self.lock = threading.Lock()

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    async def run(self, kind: str, op: str, target: str, args: dict, body: bytes) -> tuple[dict, bytes]:
        fn = getattr(self, f"{kind}_{op}", None)
        if fn is None or op.startswith("_"):
            raise ResourceError(f"unknown {kind} operation {op!r}")

        def call():
            with self.lock:
                return fn(target, args, body)

        return await asyncio.to_thread(call)

    def _tx(self):
        conn = self.conn

        @contextlib.contextmanager
        def tx():
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

        return tx()

    def cache_put(self,ns,args,body):
        if len(body)>1024*1024: raise ResourceError("cached responses are limited to 1 MiB")
        self.conn.execute("DELETE FROM response_cache WHERE expires<=?",(time.time(),))
        self.conn.execute("INSERT OR REPLACE INTO response_cache VALUES (?,?,?,?,?)",(ns,args['url'],json.dumps(args['headers']),args['expires'],body))
        return {},b''

    def cache_get(self,ns,args,body):
        row=self.conn.execute("SELECT headers,body FROM response_cache WHERE namespace=? AND url=? AND expires>?",(ns,args['url'],args.get('now',time.time()))).fetchone()
        return ({"found":True,"headers":json.loads(row[0])},bytes(row[1])) if row else ({"found":False},b'')

    def cache_delete(self,ns,args,body):
        result=self.conn.execute("DELETE FROM response_cache WHERE namespace=? AND url=?",(ns,args['url']))
        return {"deleted":result.rowcount>0},b''

    def ratelimit_limit(self, ns: str, args: dict, body: bytes):
        key = args.get("key")
        if not isinstance(key, str) or not key or len(key.encode()) > 1024:
            raise ResourceError("rate limit key must be a non-empty string of at most 1024 UTF-8 bytes")
        limit, period = args.get("limit"), args.get("period")
        if type(limit) is not int or not 1 <= limit <= 1_000_000_000 or type(period) is not int or period not in (10, 60):
            raise ResourceError("invalid rate limit policy")
        now = int(time.time())
        expires = (now // period + 1) * period
        with self._tx():
            self.conn.execute("DELETE FROM rate_limits WHERE expires<=?", (now,))
            row = self.conn.execute(
                "SELECT count FROM rate_limits WHERE namespace=? AND key=? AND period=?", (ns, key, period)
            ).fetchone()
            if row is not None and row[0] >= limit:
                return {"success": False}, b""
            if row is None:
                if self.conn.execute("SELECT count(*) FROM rate_limits").fetchone()[0] >= 100_000:
                    raise ResourceError("rate limit key capacity reached")
                self.conn.execute("INSERT INTO rate_limits VALUES (?, ?, ?, ?, 1)", (ns, key, period, expires))
            else:
                self.conn.execute(
                    "UPDATE rate_limits SET count=count+1 WHERE namespace=? AND key=? AND period=?", (ns, key, period)
                )
        return {"success": True}, b""

    # ------------------------------------------------------------------ KV

    @staticmethod
    def _kv_key(key) -> str:
        if not isinstance(key, str) or not key or key in (".", ".."):
            raise ResourceError("KV keys must be non-empty strings other than '.' and '..'")
        if len(key.encode()) > MAX_KV_KEY:
            raise ResourceError(f"KV keys are limited to {MAX_KV_KEY} bytes")
        return key

    def kv_get(self, ns: str, args: dict, body: bytes):
        key = self._kv_key(args.get("key"))
        row = self.conn.execute("SELECT value, metadata, expiration FROM kv WHERE namespace=? AND key=?",
                                (ns, key)).fetchone()
        if row is None or (row[2] is not None and row[2] <= time.time()):
            return {"found": False}, b""
        return {"found": True, "metadata": json.loads(row[1]) if row[1] else None, "expiration": row[2]}, bytes(row[0])

    def kv_put(self, ns: str, args: dict, body: bytes):
        key = self._kv_key(args.get("key"))
        expiration = args.get("expiration")
        ttl = args.get("expiration_ttl")
        now = time.time()
        if ttl is not None:
            if not isinstance(ttl, (int, float)) or ttl < MIN_KV_TTL:
                raise ResourceError(f"expiration_ttl must be at least {MIN_KV_TTL} seconds")
            expiration = now + ttl
        elif expiration is not None:
            if not isinstance(expiration, (int, float)) or expiration < now + MIN_KV_TTL:
                raise ResourceError(f"expiration must be at least {MIN_KV_TTL} seconds in the future")
        metadata = args.get("metadata")
        meta_text = None
        if metadata is not None:
            meta_text = json.dumps(metadata)
            if len(meta_text.encode()) > MAX_KV_METADATA:
                raise ResourceError(f"KV metadata is limited to {MAX_KV_METADATA} bytes of JSON")
        self.conn.execute(
            "INSERT INTO kv (namespace, key, value, metadata, expiration) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (namespace, key) DO UPDATE SET value=excluded.value, metadata=excluded.metadata, "
            "expiration=excluded.expiration",
            (ns, key, body, meta_text, expiration),
        )
        return {}, b""

    def kv_delete(self, ns: str, args: dict, body: bytes):
        self.conn.execute("DELETE FROM kv WHERE namespace=? AND key=?", (ns, self._kv_key(args.get("key"))))
        return {}, b""

    def kv_list(self, ns: str, args: dict, body: bytes):
        prefix = args.get("prefix") or ""
        limit = min(int(args.get("limit") or MAX_LIST), MAX_LIST)
        after = _uncursor(args.get("cursor"))
        now = time.time()
        self.conn.execute("DELETE FROM kv WHERE namespace=? AND expiration IS NOT NULL AND expiration <= ?", (ns, now))
        rows = self.conn.execute(
            "SELECT key, metadata, expiration FROM kv WHERE namespace=? AND key > ? AND substr(key, 1, ?) = ? "
            "ORDER BY key LIMIT ?",
            (ns, after, len(prefix), prefix, limit + 1),
        ).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        keys = [{"name": k, **({"expiration": int(e)} if e else {}), **({"metadata": json.loads(m)} if m else {})}
                for k, m, e in rows]
        return {"result": {"keys": keys, "list_complete": not more,
                           **({"cursor": _cursor(rows[-1][0])} if more else {})}}, b""

    # ------------------------------------------------------------------ R2

    @staticmethod
    def _r2_key(key) -> str:
        if not isinstance(key, str) or not key:
            raise ResourceError("object keys must be non-empty strings")
        if len(key.encode()) > MAX_R2_KEY:
            raise ResourceError(f"object keys are limited to {MAX_R2_KEY} bytes")
        return key

    @staticmethod
    def _r2_object(row) -> dict:
        key, size, etag, version, uploaded, http_meta, custom_meta = row[:7]
        return {"key": key, "size": size, "etag": etag, "version": version, "uploaded": uploaded,
                "http_metadata": json.loads(http_meta), "custom_metadata": json.loads(custom_meta)}

    def r2_put(self, bucket: str, args: dict, body: bytes):
        key = self._r2_key(args.get("key"))
        http_meta = args.get("http_metadata") or {}
        custom_meta = args.get("custom_metadata") or {}
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in {**http_meta, **custom_meta}.items()):
            raise ResourceError("http_metadata and custom_metadata must map strings to strings")
        etag = hashlib.md5(body, usedforsecurity=False).hexdigest()
        version = uuid.uuid4().hex
        blob = f"{hashlib.sha256(f'{bucket}/{key}'.encode()).hexdigest()}-{version}"
        path = self.blobs / blob[:2] / blob
        path.parent.mkdir(mode=0o700, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        old = self.conn.execute("SELECT blob FROM r2 WHERE bucket=? AND key=?", (bucket, key)).fetchone()
        now = time.time()
        self.conn.execute(
            "INSERT INTO r2 (bucket, key, size, etag, version, uploaded, http_metadata, custom_metadata, blob) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (bucket, key) DO UPDATE SET size=excluded.size, "
            "etag=excluded.etag, version=excluded.version, uploaded=excluded.uploaded, "
            "http_metadata=excluded.http_metadata, custom_metadata=excluded.custom_metadata, blob=excluded.blob",
            (bucket, key, len(body), etag, version, now, json.dumps(http_meta), json.dumps(custom_meta), blob),
        )
        if old:
            self._unlink_blob(old[0])
        return {"object": {"key": key, "size": len(body), "etag": etag, "version": version, "uploaded": now,
                           "http_metadata": http_meta, "custom_metadata": custom_meta}}, b""

    def _unlink_blob(self, blob: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.blobs / blob[:2] / blob)

    def _r2_row(self, bucket: str, key: str):
        return self.conn.execute(
            "SELECT key, size, etag, version, uploaded, http_metadata, custom_metadata, blob FROM r2 "
            "WHERE bucket=? AND key=?", (bucket, key)).fetchone()

    def r2_head(self, bucket: str, args: dict, body: bytes):
        row = self._r2_row(bucket, self._r2_key(args.get("key")))
        return ({"object": self._r2_object(row)} if row else {"object": None}), b""

    def r2_get(self, bucket: str, args: dict, body: bytes):
        row = self._r2_row(bucket, self._r2_key(args.get("key")))
        if row is None:
            return {"object": None}, b""
        data = (self.blobs / row[7][:2] / row[7]).read_bytes()
        rng = args.get("range")
        if rng:
            offset = int(rng.get("offset") or 0)
            length = rng.get("length")
            if "suffix" in rng:
                offset = max(len(data) - int(rng["suffix"]), 0)
                length = None
            data = data[offset: None if length is None else offset + int(length)]
        return {"object": self._r2_object(row)}, data

    def r2_delete(self, bucket: str, args: dict, body: bytes):
        keys = args.get("keys") or []
        for key in keys:
            row = self._r2_row(bucket, self._r2_key(key))
            if row:
                self.conn.execute("DELETE FROM r2 WHERE bucket=? AND key=?", (bucket, key))
                self._unlink_blob(row[7])
        return {}, b""

    def r2_list(self, bucket: str, args: dict, body: bytes):
        prefix = args.get("prefix") or ""
        delimiter = args.get("delimiter") or ""
        limit = min(int(args.get("limit") or MAX_LIST), MAX_LIST)
        after = _uncursor(args.get("cursor"))
        objects, prefixes, last = [], [], None
        rows = self.conn.execute(
            "SELECT key, size, etag, version, uploaded, http_metadata, custom_metadata FROM r2 "
            "WHERE bucket=? AND key > ? AND substr(key, 1, ?) = ? ORDER BY key",
            (bucket, after, len(prefix), prefix))
        truncated = False
        for row in rows:
            key = row[0]
            if delimiter:
                rest = key[len(prefix):]
                if delimiter in rest:
                    common = prefix + rest.split(delimiter, 1)[0] + delimiter
                    if prefixes and prefixes[-1] == common:
                        last = key
                        continue
                    if len(objects) + len(prefixes) >= limit:
                        truncated = True
                        break
                    prefixes.append(common)
                    last = key
                    continue
            if len(objects) + len(prefixes) >= limit:
                truncated = True
                break
            objects.append(self._r2_object(row))
            last = key
        return {"result": {"objects": objects, "delimited_prefixes": prefixes, "truncated": truncated,
                           **({"cursor": _cursor(last)} if truncated and last else {})}}, b""

    # ------------------------------------------------------------------ queues

    def queue_send(self, queue: str, args: dict, body: bytes):
        messages = args.get("messages") or []
        if not 1 <= len(messages) <= MAX_QUEUE_BATCH:
            raise ResourceError(f"send between 1 and {MAX_QUEUE_BATCH} messages at a time")
        now = time.time()
        offset = 0
        rows = []
        for m in messages:
            size = int(m["size"])
            if size > MAX_QUEUE_MESSAGE:
                raise ResourceError(f"queue messages are limited to {MAX_QUEUE_MESSAGE} bytes")
            delay = float(m.get("delay_seconds") or 0)
            if not 0 <= delay <= 43200:
                raise ResourceError("delay_seconds must be between 0 and 43200")
            rows.append((uuid.uuid4().hex, queue, body[offset:offset + size], m.get("content_type", "json"),
                         now + delay, now))
            offset += size
        with self._tx():
            self.conn.executemany(
                "INSERT INTO queue (id, queue, body, content_type, visible_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                rows)
        return {"ids": [r[0] for r in rows]}, b""

    # Consumer side (called by the supervisor only).

    def queue_lease(self, queue: str, limit: int, lease: float) -> list[dict]:
        with self.lock:
            now = time.time()
            with self._tx():
                rows = self.conn.execute(
                    "SELECT id, body, content_type, attempts, created_at FROM queue WHERE queue=? AND visible_at <= ? "
                    "ORDER BY visible_at, created_at LIMIT ?", (queue, now, limit)).fetchall()
                self.conn.executemany("UPDATE queue SET visible_at=?, attempts=attempts+1 WHERE id=?",
                                      [(now + lease, r[0]) for r in rows])
        return [{"id": r[0], "body": bytes(r[1]), "content_type": r[2], "attempts": r[3] + 1, "timestamp": r[4]}
                for r in rows]

    def queue_oldest_ready(self, queue: str) -> tuple[int, float | None]:
        with self.lock:
            row = self.conn.execute("SELECT count(*), min(visible_at) FROM queue WHERE queue=? AND visible_at <= ?",
                                    (queue, time.time())).fetchone()
        return row[0], row[1]

    def queue_next_visible(self, queue: str) -> float | None:
        with self.lock:
            row = self.conn.execute("SELECT min(visible_at) FROM queue WHERE queue=?", (queue,)).fetchone()
        return row[0]

    def queue_settle(self, acked: list[str], retried: dict[str, float], dead: dict[str, str | None]) -> None:
        """Delete acked messages, make retried ones visible again and dead-letter the exhausted ones."""
        with self.lock, self._tx():
            now = time.time()
            self.conn.executemany("DELETE FROM queue WHERE id=?", [(i,) for i in acked])
            self.conn.executemany("UPDATE queue SET visible_at=? WHERE id=?",
                                  [(now + d, i) for i, d in retried.items()])
            for i, dlq in dead.items():
                if dlq:
                    self.conn.execute("UPDATE queue SET origin_queue=COALESCE(origin_queue,queue), queue=?, attempts=0, visible_at=? WHERE id=?", (dlq, now, i))
                else:
                    self.conn.execute("DELETE FROM queue WHERE id=?", (i,))

    def queue_depths(self) -> dict[str, int]:
        with self.lock:
            return dict(self.conn.execute("SELECT queue, count(*) FROM queue GROUP BY queue").fetchall())
