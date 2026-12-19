"""Data directory layout, locks, identities and the control database."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import struct
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

MIN_SQLITE = (3, 35, 0)
LAYOUT_VERSION = 1


class StorageError(RuntimeError):
    pass


class DataDirInUse(StorageError):
    pass


# --------------------------------------------------------------------------
# Layout


@dataclass(frozen=True)
class DataDir:
    root: Path

    @property
    def supervisor_lock(self) -> Path:
        return self.root / "supervisor.lock"

    @property
    def control_db(self) -> Path:
        return self.root / "control" / "control.sqlite3"

    @property
    def objects(self) -> Path:
        return self.root / "objects"

    @property
    def locks(self) -> Path:
        return self.root / "locks"

    @property
    def databases(self) -> Path:
        return self.root / "databases"

    @property
    def deployments(self) -> Path:
        return self.root / "deployments"

    @property
    def run(self) -> Path:
        return self.root / "run"

    @property
    def management_socket(self) -> Path:
        return self.run / "manage.sock"

    def deployment_dir(self, app_id: str, version: int) -> Path:
        return self.deployments / app_id / f"v{version}"

    def database_db(self, app_id: str, digest: str) -> Path:
        return self.databases / app_id / f"{digest}.sqlite3"

    def object_db(self, app_id: str, digest: str) -> Path:
        return self.objects / app_id / digest[:2] / f"{digest}.sqlite3"

    def object_lock(self, digest: str) -> Path:
        return self.locks / digest[:2] / f"{digest}.lock"

    def ensure(self) -> None:
        for d in (self.root, self.root / "control", self.objects, self.locks, self.databases,
                  self.deployments, self.run):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)


# --------------------------------------------------------------------------
# Identity


def identity_digest(app_id: str, namespace_id: str, name: str) -> str:
    """SHA-256 of the length-prefixed (application, namespace, name) tuple."""
    h = hashlib.sha256()
    for part in (app_id, namespace_id, name):
        raw = part.encode("utf-8")
        h.update(struct.pack(">Q", len(raw)))
        h.update(raw)
    return h.hexdigest()


def database_digest(app_id: str, database_id: str) -> str:
    return identity_digest(app_id, "\x00database", database_id)


def validate_object_name(name: object, max_bytes: int) -> str:
    if not isinstance(name, str):
        raise TypeError("object names must be str")
    try:
        encoded = name.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("object names must be valid UTF-8 text") from None
    if not encoded:
        raise ValueError("object names must not be empty")
    if len(encoded) > max_bytes:
        raise ValueError(f"object name is {len(encoded)} bytes; the maximum is {max_bytes}")
    return name


# --------------------------------------------------------------------------
# Locks


class FileLock:
    """An exclusive advisory lock on a file (flock). Never unlinked."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.fd: int | None = None

    def try_acquire(self) -> bool:
        if self.fd is not None:
            return True
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        return True

    def acquire(self, timeout: float, poll: float = 0.01) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            if self.try_acquire():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)
            poll = min(poll * 2, 0.1)

    def release(self) -> None:
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)  # closing the descriptor releases the flock


def acquire_directory_lock(data: DataDir) -> FileLock:
    lock = FileLock(data.supervisor_lock)
    if not lock.try_acquire():
        raise DataDirInUse(f"another Hoshiko supervisor is using {data.root}")
    os.ftruncate(lock.fd, 0)
    os.write(lock.fd, f"{os.getpid()}\n".encode())
    return lock


# --------------------------------------------------------------------------
# Start-up checks


def check_sqlite() -> None:
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        need = ".".join(map(str, MIN_SQLITE))
        raise StorageError(
            f"Hoshiko requires SQLite {need} or later (for RETURNING); "
            f"Python's sqlite3 is linked against {sqlite3.sqlite_version}"
        )


def check_data_dir(data: DataDir) -> None:
    """Verify WAL and locking work in the selected directory."""
    probe_dir = data.root / "probe"
    probe_dir.mkdir(mode=0o700, exist_ok=True)
    db = probe_dir / f"wal-{os.getpid()}.sqlite3"
    try:
        a = sqlite3.connect(db, autocommit=True)
        b = sqlite3.connect(db, autocommit=True)
        try:
            mode = a.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode.lower() != "wal":
                raise StorageError(f"{data.root} does not support SQLite WAL mode (got {mode!r})")
            a.execute("CREATE TABLE IF NOT EXISTS t (x)")
            a.execute("BEGIN IMMEDIATE")
            a.execute("INSERT INTO t VALUES (1)")
            try:
                b.execute("PRAGMA busy_timeout=0")
                b.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                pass
            else:
                raise StorageError(f"SQLite write locking does not work in {data.root}")
            a.execute("COMMIT")
            if b.execute("SELECT count(*) FROM t").fetchone()[0] < 1:
                raise StorageError(f"SQLite WAL visibility check failed in {data.root}")
        finally:
            a.close()
            b.close()
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(f"{db}{suffix}")
            except FileNotFoundError:
                pass

    l1, l2 = FileLock(probe_dir / "probe.lock"), FileLock(probe_dir / "probe.lock")
    try:
        if not l1.try_acquire() or l2.try_acquire():
            raise StorageError(f"exclusive file locks do not work in {data.root}")
    finally:
        l1.release()
        l2.release()


# --------------------------------------------------------------------------
# Control database


class ControlDB:
    """Application IDs, deployment metadata and the active-version pointer."""

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, autocommit=True)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        with self._tx():
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS applications (
                    app_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    created_at REAL NOT NULL
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS deployments (
                    app_id TEXT NOT NULL REFERENCES applications(app_id),
                    version INTEGER NOT NULL,
                    source_digest TEXT NOT NULL,
                    manifest TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    PRIMARY KEY (app_id, version)
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS active_deployment (
                    app_id TEXT PRIMARY KEY REFERENCES applications(app_id),
                    version INTEGER NOT NULL,
                    switched_at REAL NOT NULL
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS secrets (
                    app_id TEXT NOT NULL REFERENCES applications(app_id),
                    name TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (app_id, name)
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS alarms (
                    app_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    namespace_id TEXT NOT NULL,
                    name BLOB NOT NULL,
                    at_ms INTEGER NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (app_id, key)
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS admin_tokens (
                    token_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    digest TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    last_used_at REAL
                )"""
            )
            row = self.conn.execute("SELECT value FROM meta WHERE key='layout_version'").fetchone()
            if row is None:
                self.conn.execute(
                    "INSERT INTO meta (key, value) VALUES ('layout_version', ?)", (str(LAYOUT_VERSION),)
                )
            elif int(row[0]) != LAYOUT_VERSION:
                raise StorageError(f"unsupported data directory layout version {row[0]}")

    def _tx(self):
        conn = self.conn

        class _Tx:
            def __enter__(self):
                conn.execute("BEGIN IMMEDIATE")

            def __exit__(self, exc_type, exc, tb):
                conn.execute("ROLLBACK" if exc_type else "COMMIT")
                return False

        return _Tx()

    def application_id(self, name: str) -> str:
        """Return the stable application ID for ``name``, allocating it once."""
        with self._tx():
            row = self.conn.execute("SELECT app_id FROM applications WHERE name=?", (name,)).fetchone()
            if row:
                return row[0]
            app_id = uuid.uuid4().hex
            self.conn.execute(
                "INSERT INTO applications (app_id, name, created_at) VALUES (?, ?, ?)",
                (app_id, name, time.time()),
            )
            return app_id

    def find_application(self, name: str) -> str | None:
        row = self.conn.execute("SELECT app_id FROM applications WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def applications(self) -> list[tuple[str, str]]:
        return [tuple(r) for r in self.conn.execute("SELECT app_id, name FROM applications ORDER BY created_at")]

    def create_deployment(self, app_id: str, source_digest: str, manifest: dict, kind: str) -> int:
        """Allocate the next version number for an application (status 'building')."""
        with self._tx():
            (latest,) = self.conn.execute(
                "SELECT coalesce(max(version), 0) FROM deployments WHERE app_id=?", (app_id,)
            ).fetchone()
            version = latest + 1
            self.conn.execute(
                "INSERT INTO deployments (app_id, version, source_digest, manifest, created_at, kind, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 'building')",
                (app_id, version, source_digest, json.dumps(manifest, sort_keys=True), time.time(), kind),
            )
            return version

    def set_status(self, app_id: str, version: int, status: str, error: str | None = None) -> None:
        with self._tx():
            self.conn.execute(
                "UPDATE deployments SET status=?, error=? WHERE app_id=? AND version=?",
                (status, error, app_id, version),
            )

    def switch_active(self, app_id: str, version: int) -> None:
        """Persist the active-version pointer (one transaction)."""
        with self._tx():
            self.conn.execute(
                "UPDATE deployments SET status='ready' WHERE app_id=? AND status='active'", (app_id,)
            )
            self.conn.execute(
                "UPDATE deployments SET status='active', error=NULL WHERE app_id=? AND version=?", (app_id, version)
            )
            self.conn.execute(
                "INSERT INTO active_deployment (app_id, version, switched_at) VALUES (?, ?, ?) "
                "ON CONFLICT (app_id) DO UPDATE SET version = excluded.version, switched_at = excluded.switched_at",
                (app_id, version, time.time()),
            )

    _ACTIVE_SQL = """SELECT a.app_id, ap.name, a.version, d.kind, d.source_digest, d.manifest
               FROM active_deployment a
               JOIN applications ap ON ap.app_id = a.app_id
               JOIN deployments d ON d.app_id = a.app_id AND d.version = a.version"""

    @staticmethod
    def _active_row(row) -> dict:
        return {
            "app_id": row[0],
            "name": row[1],
            "version": row[2],
            "kind": row[3],
            "source_digest": row[4],
            "manifest": json.loads(row[5]),
        }

    def active(self) -> dict | None:
        """The most recently switched active deployment (any application)."""
        row = self.conn.execute(self._ACTIVE_SQL + " ORDER BY a.switched_at DESC LIMIT 1").fetchone()
        return None if row is None else self._active_row(row)

    def active_all(self) -> list[dict]:
        """Every application's active deployment, oldest switch first."""
        return [self._active_row(r) for r in self.conn.execute(self._ACTIVE_SQL + " ORDER BY a.switched_at")]

    # ------------------------------------------------------------ secrets

    def put_secret(self, app_id: str, name: str, value: str) -> None:
        with self._tx():
            self.conn.execute(
                "INSERT INTO secrets (app_id, name, value, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (app_id, name) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (app_id, name, value, time.time()),
            )

    def delete_secret(self, app_id: str, name: str) -> bool:
        with self._tx():
            cur = self.conn.execute("DELETE FROM secrets WHERE app_id=? AND name=?", (app_id, name))
            return cur.rowcount > 0

    def secrets(self, app_id: str) -> dict[str, str]:
        rows = self.conn.execute("SELECT name, value FROM secrets WHERE app_id=? ORDER BY name", (app_id,))
        return {r[0]: r[1] for r in rows}

    # ------------------------------------------------------------ admin tokens

    def create_token(self, name: str, token_id: str, digest: str) -> None:
        with self._tx():
            if self.conn.execute("SELECT 1 FROM admin_tokens WHERE name=?", (name,)).fetchone():
                raise ValueError(f"a token named {name!r} already exists; revoke it first")
            self.conn.execute(
                "INSERT INTO admin_tokens (token_id, name, digest, created_at) VALUES (?, ?, ?, ?)",
                (token_id, name, digest, time.time()),
            )

    def token(self, token_id: str) -> tuple[str, str] | None:
        """Return ``(name, digest)`` for a token ID."""
        row = self.conn.execute("SELECT name, digest FROM admin_tokens WHERE token_id=?", (token_id,)).fetchone()
        return None if row is None else (row[0], row[1])

    def touch_token(self, token_id: str) -> None:
        self.conn.execute("UPDATE admin_tokens SET last_used_at=? WHERE token_id=?", (time.time(), token_id))

    def tokens(self) -> list[dict]:
        rows = self.conn.execute("SELECT name, created_at, last_used_at FROM admin_tokens ORDER BY created_at")
        return [{"name": r[0], "created_at": r[1], "last_used_at": r[2]} for r in rows]

    def revoke_token(self, name: str) -> bool:
        with self._tx():
            return self.conn.execute("DELETE FROM admin_tokens WHERE name=?", (name,)).rowcount > 0

    # ------------------------------------------------------------ alarms index

    def set_alarm(self, app_id: str, key: str, namespace_id: str, name: str, at_ms: int | None) -> None:
        """Record (or clear) an object's alarm. The object database is the source of truth."""
        with self._tx():
            if at_ms is None:
                self.conn.execute("DELETE FROM alarms WHERE app_id=? AND key=?", (app_id, key))
            else:
                self.conn.execute(
                    "INSERT INTO alarms (app_id, key, namespace_id, name, at_ms, attempts) VALUES (?, ?, ?, ?, ?, 0) "
                    "ON CONFLICT (app_id, key) DO UPDATE SET at_ms = excluded.at_ms, attempts = 0",
                    (app_id, key, namespace_id, name.encode("utf-8"), int(at_ms)),
                )

    def due_alarms(self, app_id: str, now_ms: int, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT key, namespace_id, name, at_ms, attempts FROM alarms WHERE app_id=? AND at_ms<=? "
            "ORDER BY at_ms LIMIT ?",
            (app_id, now_ms, limit),
        )
        return [
            {"key": r[0], "namespace_id": r[1], "name": bytes(r[2]).decode("utf-8"), "at_ms": r[3], "attempts": r[4]}
            for r in rows
        ]

    def reschedule_alarm(self, app_id: str, key: str, at_ms: int, attempts: int) -> None:
        with self._tx():
            self.conn.execute(
                "UPDATE alarms SET at_ms=?, attempts=? WHERE app_id=? AND key=?", (at_ms, attempts, app_id, key)
            )

    def deployments(self, app_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT version, kind, status, error, created_at FROM deployments WHERE app_id=? ORDER BY version",
            (app_id,),
        )
        return [
            {"version": r[0], "kind": r[1], "status": r[2], "error": r[3], "created_at": r[4]} for r in rows
        ]

    def close(self) -> None:
        self.conn.close()


def source_digest(project_dir: Path) -> str:
    """Digest the project's Python sources and manifest (dev deployments)."""
    project_dir = Path(project_dir)
    h = hashlib.sha256()
    skip = {".hoshiko", ".git", "__pycache__", ".venv", "venv", "node_modules"}
    files = []
    for dirpath, dirnames, filenames in os.walk(project_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in skip and not d.startswith("."))
        for fn in filenames:
            if fn.endswith((".py", ".toml", ".lock", ".sql")):
                files.append(Path(dirpath) / fn)
    for path in sorted(files):
        rel = path.relative_to(project_dir).as_posix().encode()
        data = path.read_bytes()
        h.update(struct.pack(">Q", len(rel)) + rel + struct.pack(">Q", len(data)) + data)
    return h.hexdigest()
