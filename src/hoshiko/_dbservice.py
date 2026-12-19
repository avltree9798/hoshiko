"""Shared SQLite database service.

One process serves every shared database binding. Each database has one
connection, one worker thread and a bounded queue, so SQLite writers are
serialised per database while different databases progress independently.
Every call runs in its own transaction that the service controls.
"""

from __future__ import annotations

import base64
import logging
import os
import queue
import shutil
import socket
import sqlite3
import threading
import time
import traceback
from pathlib import Path

from . import _migrations as migrations
from . import _protocol as proto
from ._child import faults, ignore_interrupts, load_fds, read_config, setup_logging, watch_liveness
from ._limits import Limits
from ._log import event
from ._sql import Authorizer
from ._storage import DataDir, database_digest

log: logging.Logger

_STOP = object()


class QueryFailure(Exception):
    """A statement failed inside the transaction (confirmed rollback)."""


class Overloaded(Exception):
    pass


# ---------------------------------------------------------------- values


def encode_value(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"$bytes": base64.b64encode(bytes(v)).decode("ascii")}
    return v


def decode_value(v):
    if isinstance(v, dict):
        if set(v) == {"$bytes"}:
            return base64.b64decode(v["$bytes"])
        raise TypeError("unsupported parameter value")
    if isinstance(v, bool):
        return int(v)
    if v is None or isinstance(v, (int, float, str)):
        return v
    raise TypeError(f"unsupported parameter type {type(v).__name__}")


def _row_size(row: dict) -> int:
    size = 0
    for k, v in row.items():
        size += len(k)
        if isinstance(v, (str, bytes)):
            size += len(v)
        else:
            size += 8
    return size


# ---------------------------------------------------------------- database


class Database:
    def __init__(self, service: "Service", app_id: str, database_id: str):
        self.service = service
        self.app_id = app_id
        self.database_id = database_id
        self.limits = service.limits
        self.digest = database_digest(app_id, database_id)
        self.path = service.data.database_db(app_id, self.digest)
        self.queue: queue.Queue = queue.Queue(maxsize=self.limits.max_database_queue)
        self.conn: sqlite3.Connection | None = None
        self.auth = Authorizer()
        self.thread = threading.Thread(target=self._run, name=f"db-{database_id}", daemon=True)
        self.thread.start()

    # ------------------------------------------------------------ connection

    def _open(self) -> sqlite3.Connection:
        if self.conn is not None:
            return self.conn
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # No statement cache: a cached statement skips the authorizer, so an application
        # could otherwise reuse Hoshiko's own COMMIT.
        conn = sqlite3.connect(self.path, autocommit=True, check_same_thread=False, cached_statements=0)
        try:
            conn.execute(f"PRAGMA busy_timeout={int(self.limits.busy_timeout_ms)}")
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise sqlite3.OperationalError("could not enable WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            if conn.execute("PRAGMA synchronous").fetchone()[0] != 2:
                raise sqlite3.OperationalError("could not enable synchronous=FULL")
            self._verify_identity(conn, create=True)
            conn.set_authorizer(self.auth)
        except BaseException:
            conn.close()
            raise
        self.conn = conn
        return conn

    def _verify_identity(self, conn: sqlite3.Connection, *, create: bool) -> None:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS _hoshiko_database (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    app_id TEXT NOT NULL,
                    database_id TEXT NOT NULL
                )"""
            )
            row = conn.execute("SELECT app_id, database_id FROM _hoshiko_database").fetchone()
            if row is None:
                if not create:
                    raise ValueError("file is not a Hoshiko database (no identity record)")
                conn.execute(
                    "INSERT INTO _hoshiko_database (singleton, app_id, database_id) VALUES (1, ?, ?)",
                    (self.app_id, self.database_id),
                )
            elif tuple(row) != (self.app_id, self.database_id):
                raise ValueError(f"file belongs to database {row[1]!r}, not {self.database_id!r}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def _close(self) -> None:
        if self.conn is not None:
            conn, self.conn = self.conn, None
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            conn.close()

    # ------------------------------------------------------------ queue

    def submit(self, job) -> None:
        try:
            self.queue.put_nowait(job)
        except queue.Full:
            raise Overloaded(f"database {self.database_id!r} queue is full") from None

    def submit_control(self, job) -> None:
        # Control jobs (migrate, backup, restore) wait for room rather than fail.
        self.queue.put(job, timeout=self.limits.queue_deadline)

    def _run(self) -> None:
        while True:
            job = self.queue.get()
            if job is _STOP:
                self._close()
                return
            header, deadline = job
            try:
                self.service.handle(self, header, deadline)
            except Exception:
                event(log, "database job crashed", logging.ERROR, traceback=traceback.format_exc())
                self.service.reply(header["id"], "unknown", "internal database service error")

    # ------------------------------------------------------------ queries

    def _guard_deadline(self, conn: sqlite3.Connection, deadline: float) -> None:
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 1000)

    def execute_call(self, header: dict) -> tuple[str, dict | None, str | None]:
        """Run one D1-style call in a transaction. Returns (outcome, result, error)."""
        statements = header["statements"]
        op = header["op"]
        if op == "exec":
            if len(statements) != 1 or len(statements[0]["sql"]) > self.limits.max_sql_length:
                return "rejected", None, "exec() takes one SQL script within the SQL length limit"
            try:
                parts = migrations.split_statements(statements[0]["sql"])
            except migrations.MigrationError as exc:
                return "query_error", None, str(exc)
            statements = [{"sql": p, "params": []} for p in parts]
        if not statements:
            return "rejected", None, "no statements"
        for st in statements:
            if len(st["sql"]) > self.limits.max_sql_length:
                return "rejected", None, f"SQL exceeds {self.limits.max_sql_length} characters"
            if len(st["params"]) > self.limits.max_sql_params:
                return "rejected", None, f"too many parameters (maximum {self.limits.max_sql_params})"
        try:
            conn = self._open()
            conn.execute("BEGIN IMMEDIATE")
        except (sqlite3.Error, ValueError) as exc:
            self._close()
            return "rejected", None, f"database unavailable: {exc}"
        deadline = time.monotonic() + self.limits.statement_deadline
        self._guard_deadline(conn, deadline)
        results = []
        budget_rows = self.limits.max_result_rows
        budget_bytes = self.limits.max_result_bytes
        try:
            for st in statements:
                params = [decode_value(v) for v in st["params"]]
                self.auth.read_only = bool(header.get("read_only"))
                self.auth.app_mode = True
                self.auth.last_denial = None
                try:
                    cur = conn.execute(st["sql"], params)
                    cols = [d[0] for d in cur.description] if cur.description else []
                    rows = []
                    for raw in cur:
                        row = {c: encode_value(v) for c, v in zip(cols, raw)}
                        budget_rows -= 1
                        budget_bytes -= _row_size(row)
                        if budget_rows < 0 or budget_bytes < 0:
                            raise QueryFailure(
                                f"result exceeds the configured limit of {self.limits.max_result_rows} rows "
                                f"or {self.limits.max_result_bytes} bytes"
                            )
                        rows.append(row)
                        if op == "first":
                            break
                    results.append({"columns": cols, "rows": rows, "changes": max(cur.rowcount, 0),
                                    "last_row_id": cur.lastrowid})
                except sqlite3.Error as exc:
                    raise QueryFailure(self.auth.last_denial or str(exc)) from exc
                finally:
                    self.auth.app_mode = False
                    self.auth.read_only = False
        except (QueryFailure, TypeError, ValueError, OverflowError) as exc:
            conn.set_progress_handler(None, 0)
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                self._close()
            return "query_error", None, str(exc)
        conn.set_progress_handler(None, 0)

        self.service.send({"t": "phase", "id": header["id"], "phase": "committing"})
        if any("/*hoshiko-test:kill-after-commit*/" in st["sql"] for st in statements) and faults().get(
            "db_kill_after_commit"
        ):
            conn.execute("COMMIT")
            os.kill(os.getpid(), 9)
        try:
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            event(log, "commit failed", logging.ERROR, database=self.database_id, error=str(exc))
            outcome = "unknown"
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                    outcome = "rolled_back"
            except sqlite3.Error:
                pass
            self._close()
            return outcome, None, f"commit failed: {exc}"
        if op == "exec":
            return "committed", {"count": len(results)}, None
        return "committed", {"results": results}, None

    def dump(self) -> bytes:
        conn = self._open()
        data = conn.serialize()
        if len(data) > proto.MAX_BODY:
            raise ValueError(f"database is {len(data)} bytes; dump() is limited to {proto.MAX_BODY}")
        return data

    # ------------------------------------------------------------ migrations

    def migrate(self, todo_wire: list[dict], dry_run: bool) -> list[str]:
        files = [migrations.Migration.from_wire(m) for m in todo_wire]
        conn = self._open()
        conn.execute("BEGIN IMMEDIATE")
        try:
            todo = migrations.pending(migrations.read_ledger(conn), files, label=f"database {self.database_id!r}")
            if not dry_run:
                migrations.apply(conn, todo, self.auth)
            conn.execute("ROLLBACK" if dry_run else "COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return [m.name for m in todo]

    # ------------------------------------------------------------ backup and restore

    def fingerprint(self):
        import hashlib
        conn=self._open()
        if conn.execute('PRAGMA page_count').fetchone()[0]*conn.execute('PRAGMA page_size').fetchone()[0]>256*1024*1024:raise ValueError('database exceeds 256 MiB snapshot limit')
        digest=hashlib.sha256();size=0
        for line in conn.iterdump():
            raw=line.encode();size+=len(raw)
            if size>512*1024*1024:raise ValueError('database logical snapshot exceeds 512 MiB')
            digest.update(raw);digest.update(b'\n')
        return digest.hexdigest()

    def backup(self, dest: str) -> None:
        conn = self._open()
        tmp = f"{dest}.tmp-{os.getpid()}"
        target = sqlite3.connect(tmp)
        try:
            conn.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
        finally:
            target.close()
        _fsync(tmp)
        os.replace(tmp, dest)
        _fsync_dir(os.path.dirname(dest) or ".")

    def restore(self, src: str, migration_wire: list[dict]) -> list[str]:
        files = [migrations.Migration.from_wire(m) for m in migration_wire]
        # Validate the replacement before touching live state.
        check = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("backup failed its integrity check")
            row = check.execute("SELECT app_id, database_id FROM _hoshiko_database").fetchone()
            if row is None or tuple(row) != (self.app_id, self.database_id):
                raise ValueError("backup belongs to a different database")
            migrations.pending(migrations.read_ledger(check), files, label="backup")
        except sqlite3.Error as exc:
            raise ValueError(f"backup is not a valid Hoshiko database: {exc}") from exc
        finally:
            check.close()
        # A restore copy may target a new, unbound resource whose directory is absent.
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        # Drain is implicit (this runs on the database's own queue). Close and replace.
        self._close()
        tmp = f"{self.path}.restore-{os.getpid()}"
        shutil.copyfile(src, tmp)
        _fsync(tmp)
        for suffix in ("-wal", "-shm"):
            try:
                os.unlink(f"{self.path}{suffix}")
            except FileNotFoundError:
                pass
        os.replace(tmp, self.path)
        _fsync_dir(str(self.path.parent))
        return self.migrate(migration_wire, dry_run=False)


def _fsync(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


# ---------------------------------------------------------------- service


class Service:
    def __init__(self, config: dict, sock: socket.socket):
        self.sock = sock
        self.limits = Limits.from_dict(config["limits"])
        self.data = DataDir(Path(config["data_dir"]))
        self.dbs: dict[tuple[str, str], Database] = {}
        self.send_lock = threading.Lock()

    def send(self, header: dict, body: bytes = b"") -> None:
        frame = proto.encode(header, body)
        with self.send_lock:
            self.sock.sendall(frame)

    def reply(self, call_id: str, outcome: str, error: str | None = None, result: dict | None = None,
              body: bytes = b"") -> None:
        self.send({"t": "result", "id": call_id, "outcome": outcome, "error": error, "result": result}, body)

    def database(self, app_id: str, database_id: str) -> Database:
        key = (app_id, database_id)
        db = self.dbs.get(key)
        if db is None:
            db = self.dbs[key] = Database(self, app_id, database_id)
        return db

    def run(self) -> None:
        while True:
            frame = proto.recv_frame(self.sock)
            if frame is None:
                break
            header, _ = frame
            kind = header["t"]
            if kind == "shutdown":
                break
            db = self.database(header["app_id"], header["database_id"])
            deadline = time.monotonic() + self.limits.queue_deadline
            try:
                if kind == "query":
                    db.submit((header, deadline))
                else:
                    db.submit_control((header, None))
            except (Overloaded, queue.Full) as exc:
                event(log, "database queue rejected call", logging.WARNING, database=db.database_id)
                self.reply(header["id"], "rejected", str(exc) or "database queue is full")
        for db in self.dbs.values():
            db.queue.put(_STOP)
        for db in self.dbs.values():
            db.thread.join(timeout=10)

    def handle(self, db: Database, header: dict, deadline: float | None) -> None:
        kind = header["t"]
        call_id = header["id"]
        if kind == "query":
            if deadline is not None and time.monotonic() > deadline:
                self.reply(call_id, "rejected", "database queue deadline exceeded")
                return
            if header["op"] == "dump":
                try:
                    data = db.dump()
                except (sqlite3.Error, ValueError) as exc:
                    self.reply(call_id, "rejected", f"dump failed: {exc}")
                    return
                self.reply(call_id, "committed", None, {}, data)
                return
            outcome, result, error = db.execute_call(header)
            self.reply(call_id, outcome, error, result)
            return
        try:
            if kind == 'schema_state':
                import hashlib,json
                conn=db._open()
                schema=conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE '_hoshiko_%' ORDER BY type,name").fetchall()
                state={'schema_digest':hashlib.sha256(json.dumps(schema).encode()).hexdigest(),'ledger':migrations.read_ledger(conn)}
                self.reply(call_id,'committed',result={'state':state})
            elif kind == "migrate":
                applied = db.migrate(header["migrations"], header.get("dry_run", False))
                self.reply(call_id, "committed", result={"applied": applied})
            elif kind == "backup":
                if header.get('bounded'):db.fingerprint()
                db.backup(header["dest"])
                self.reply(call_id, "committed", result={'fingerprint':db.fingerprint()} if header.get('bounded') else {})
            elif kind == "restore":
                if header.get('expected_fingerprint') is not None and db.fingerprint()!=header['expected_fingerprint']:raise ValueError('resource changed after the restore plan; prepare a new plan')
                applied = db.restore(header["src"], header["migrations"])
                self.reply(call_id, "committed", result={"applied": applied})
            elif kind == "close":
                db._close()
                self.reply(call_id, "committed", result={})
            else:
                self.reply(call_id, "rejected", f"unknown request {kind!r}")
        except (migrations.MigrationError, ValueError, sqlite3.Error, OSError) as exc:
            event(log, f"database {kind} failed", logging.ERROR, database=db.database_id, error=str(exc))
            self.reply(call_id, "rolled_back", str(exc))


def main() -> None:
    global log
    fds = load_fds()
    sock = socket.socket(fileno=fds["sock_fd"])
    config = read_config(sock)
    log = setup_logging("dbservice")
    ignore_interrupts()
    watch_liveness(fds["liveness_fd"], log)
    service = Service(config, sock)
    proto.send_frame(sock, {"t": "ready", "ok": True, "pid": os.getpid()})
    try:
        service.run()
    except (proto.ProtocolError, OSError) as exc:
        event(log, "database service channel closed", logging.WARNING, error=str(exc))


if __name__ == "__main__":
    main()
