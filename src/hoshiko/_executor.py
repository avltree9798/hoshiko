"""Object executor process.

Runs one invocation at a time. For each identity it holds an exclusive file
lock, one SQLite connection and (while cached) one Python instance.

Invocation protocol, per the delivery rules:
  1. acquire ownership (or reuse the cached instance)
  2. BEGIN IMMEDIATE
  3. run the handler; serialise and validate the response
  4. send a ``committing`` marker, then COMMIT
  5. send the response

The supervisor reads the marker to tell a confirmed rollback (no marker before
the executor died) from an unknown outcome (marker seen, no reply).
"""

from __future__ import annotations

import asyncio
import collections
import inspect
import logging
import os
import socket
import sqlite3
import sys
import time
import traceback
from datetime import datetime
from types import SimpleNamespace

from . import _protocol as proto
from ._child import (
    faults,
    ignore_interrupts,
    import_target,
    load_fds,
    prepare_source,
    read_config,
    setup_logging,
    watch_liveness,
)
from ._env import set_env
from ._limits import Limits
from ._log import event
from ._sdk import DurableObject, ObjectContext, ObjectId, Response, SqlError
from ._sql import Authorizer, SqlStorage
from ._storage import DataDir, FileLock, identity_digest

log: logging.Logger


class _Env:
    """Objects see the deployment's vars; bindings are HTTP-only in v1."""

    def __init__(self, variables: dict[str, str]):
        self.__dict__.update(variables)

    def __repr__(self) -> str:
        return f"<hoshiko object env {sorted(vars(self))}>"


class IdentityMismatch(RuntimeError):
    pass


def open_object_db(path: str, identity: tuple[str, str, str], limits: Limits, authorizer: Authorizer) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    # No statement cache: a cached statement skips the authorizer, so an application
    # could otherwise reuse Hoshiko's own COMMIT.
    conn = sqlite3.connect(path, autocommit=True, check_same_thread=False, cached_statements=0)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(limits.busy_timeout_ms)}")
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode.lower() != "wal":
            raise sqlite3.OperationalError(f"could not enable WAL (journal_mode={mode})")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        if conn.execute("PRAGMA synchronous").fetchone()[0] != 2:
            raise sqlite3.OperationalError("could not enable synchronous=FULL")
        verify_identity(conn, identity, create=True)
        conn.set_authorizer(authorizer)
        return conn
    except BaseException:
        conn.close()
        raise


def verify_identity(conn: sqlite3.Connection, identity: tuple[str, str, str], *, create: bool) -> None:
    app_id, namespace_id, name = identity
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS _hoshiko_identity (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                app_id TEXT NOT NULL,
                namespace_id TEXT NOT NULL,
                name BLOB NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS _hoshiko_alarm (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                at_ms INTEGER NOT NULL
            )"""
        )
        row = conn.execute("SELECT app_id, namespace_id, name FROM _hoshiko_identity").fetchone()
        encoded = name.encode("utf-8")
        if row is None:
            if not create:
                raise IdentityMismatch("database has no Hoshiko identity record")
            conn.execute(
                "INSERT INTO _hoshiko_identity (singleton, app_id, namespace_id, name) VALUES (1, ?, ?, ?)",
                (app_id, namespace_id, encoded),
            )
        elif (row[0], row[1], bytes(row[2])) != (app_id, namespace_id, encoded):
            raise IdentityMismatch(
                f"database belongs to a different object (namespace {row[1]!r}); refusing to open"
            )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


class ObjectStorage:
    """``ctx.storage``: the object's alarm. Reads and writes join the invocation's transaction."""

    def __init__(self, slot: "Slot"):
        self._slot = slot

    def _conn(self) -> sqlite3.Connection:
        if self._slot.sql is None or self._slot.conn is None:
            raise SqlError("ctx.storage is only available while the object is handling an invocation")
        return self._slot.conn

    def get_alarm(self) -> int | None:
        """The scheduled alarm time in milliseconds since the epoch, or ``None``."""
        row = self._conn().execute("SELECT at_ms FROM _hoshiko_alarm").fetchone()
        return None if row is None else row[0]

    def set_alarm(self, when: "datetime | int | float") -> None:
        """Schedule ``alarm()`` at ``when``: a datetime, or milliseconds since the epoch."""
        if isinstance(when, datetime):
            if when.tzinfo is None:
                raise ValueError("set_alarm() needs a timezone-aware datetime")
            at_ms = int(when.timestamp() * 1000)
        elif isinstance(when, (int, float)) and not isinstance(when, bool):
            at_ms = int(when)
        else:
            raise TypeError("set_alarm() takes a datetime or milliseconds since the epoch")
        conn = self._conn()
        conn.execute("INSERT INTO _hoshiko_alarm (singleton, at_ms) VALUES (1, ?) "
                     "ON CONFLICT (singleton) DO UPDATE SET at_ms = excluded.at_ms", (at_ms,))
        self._slot.alarm_touched = True

    def delete_alarm(self) -> None:
        self._conn().execute("DELETE FROM _hoshiko_alarm")
        self._slot.alarm_touched = True


class Slot:
    """Ownership state for one identity inside this executor."""

    __slots__ = ("digest", "identity", "binding", "lock", "conn", "instance", "sql", "auth", "commits",
                 "alarm_touched", "storage")

    def __init__(self, digest: str, identity: tuple[str, str, str], binding: str, lock: FileLock):
        self.digest = digest
        self.identity = identity
        self.binding = binding
        self.lock = lock
        self.conn: sqlite3.Connection | None = None
        self.instance: DurableObject | None = None
        self.sql: SqlStorage | None = None
        self.auth = Authorizer()
        self.commits = 0
        self.alarm_touched = False
        self.storage = ObjectStorage(self)

    def current_sql(self) -> SqlStorage:
        if self.sql is None:
            raise SqlError("ctx.sql is only available while the object is handling an invocation")
        return self.sql

    def discard(self) -> None:
        """Drop the instance and close the connection (keeps the lock)."""
        self.instance = None
        if self.sql is not None:
            self.sql.invalidate()
            self.sql = None
        if self.conn is not None:
            conn, self.conn = self.conn, None
            try:
                conn.close()  # closing without COMMIT rolls back any open transaction
            except Exception:
                log.exception("error closing object connection")

    def close(self) -> None:
        self.discard()
        self.lock.release()


class Executor:
    def __init__(self, config: dict, sock: socket.socket):
        self.cfg = config
        self.sock = sock
        self.limits = Limits.from_dict(config["limits"])
        self.data = DataDir(__import__("pathlib").Path(config["data_dir"]))
        self.app_id = config["app_id"]
        self.version = config["version"]
        self.slots: dict[str, Slot] = {}
        self.classes: dict[str, type] = {}
        self.env = _Env({**config["manifest"].get("vars", {}), **config.get("secrets", {})})
        self.deferred: collections.deque = collections.deque()
        set_env(self.env)
        self.loop = asyncio.new_event_loop()
        self.faults = faults()

    # ------------------------------------------------------------ start-up

    def load_classes(self) -> None:
        for binding, spec in self.cfg["manifest"]["durable_objects"].items():
            cls = import_target(spec["class"])
            if not (isinstance(cls, type) and issubclass(cls, DurableObject)):
                raise TypeError(f"{spec['class']} is not a hoshiko.Kura subclass")
            self.classes[binding] = cls

    # ------------------------------------------------------------ main loop

    def run(self) -> None:
        while True:
            frame = self.deferred.popleft() if self.deferred else proto.recv_frame(self.sock)
            if frame is None:
                break
            header, body = frame
            kind = header["t"]
            if kind == "invoke":
                self.invoke(header, body)
            elif kind == "evict":
                self.evict(header["key"])
            elif kind == "checkpoint":
                self.checkpoint_all()
            elif kind == "shutdown":
                break
            else:
                raise proto.ProtocolError(f"unexpected frame {kind!r}")
        self.close_all()

    def send(self, header: dict, body: bytes = b"") -> None:
        proto.send_frame(self.sock, header, body)

    def evict(self, key: str) -> None:
        slot = self.slots.pop(key, None)
        if slot is not None:
            self._checkpoint(slot)
            slot.close()
        self.send({"t": "evicted", "key": key})

    def close_all(self) -> None:
        for key in list(self.slots):
            slot = self.slots.pop(key)
            self._checkpoint(slot)
            slot.close()

    def checkpoint_all(self) -> None:
        for slot in self.slots.values():
            self._checkpoint(slot)

    def _checkpoint(self, slot: Slot) -> None:
        if slot.conn is None:
            return
        try:
            slot.conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error as exc:
            event(log, "checkpoint failed", logging.ERROR, object=slot.digest[:16], error=str(exc))

    # ------------------------------------------------------------ invocation

    def reply(self, call_id: str, outcome: str, error: str | None = None) -> None:
        self.send({"t": "result", "id": call_id, "outcome": outcome, "error": error})

    def invoke(self, h: dict, body: bytes) -> None:
        call_id = h["id"]
        binding = h["binding"]
        namespace_id = h["namespace_id"]
        name = h["name"]
        identity = (self.app_id, namespace_id, name)
        digest = identity_digest(*identity)
        if digest != h["key"]:
            self.reply(call_id, "rejected", "identity digest mismatch")
            return
        cls = self.classes.get(binding)
        if cls is None:
            self.reply(call_id, "rejected", f"unknown binding {binding!r}")
            return

        # 1. Ownership: the per-object lock comes before the connection or instance.
        slot = self.slots.get(digest)
        if slot is None:
            lock = FileLock(self.data.object_lock(digest))
            started = time.monotonic()
            if not lock.try_acquire():
                event(log, "object lock contention", logging.WARNING, object=digest[:16])
                if not lock.acquire(self.limits.lock_wait):
                    self.reply(call_id, "rejected", "object is still owned by another process; try again")
                    return
                event(log, "object lock acquired after wait", object=digest[:16],
                      wait_ms=round((time.monotonic() - started) * 1000, 3))
            slot = Slot(digest, identity, binding, lock)
            self.slots[digest] = slot
        if slot.conn is None:
            try:
                slot.conn = open_object_db(
                    str(self.data.object_db(self.app_id, digest)), identity, self.limits, slot.auth
                )
            except Exception as exc:
                event(log, "failed to open object database", logging.ERROR, object=digest[:16], error=str(exc))
                slot.discard()
                self.reply(call_id, "rejected", f"could not open object storage: {exc}")
                return

        conn = slot.conn
        kind = h.get("kind", "fetch")
        request = proto.request_from_wire(h["request"], body) if kind == "fetch" else None
        slot.alarm_touched = False

        # 2. Begin the transaction before the handler runs.
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            slot.discard()
            self.reply(call_id, "rejected", f"could not begin transaction: {exc}")
            return

        if kind == "alarm":
            row = conn.execute("SELECT at_ms FROM _hoshiko_alarm").fetchone()
            if row is None or row[0] > time.time() * 1000:
                # Not due (moved or deleted since it was indexed): nothing to run.
                conn.execute("ROLLBACK")
                self.send({"t": "result", "id": call_id, "outcome": "committed", "skipped": True,
                           "alarm": None if row is None else row[0]})
                return
            conn.execute("DELETE FROM _hoshiko_alarm")
            slot.alarm_touched = True

        slot.sql = SqlStorage(
            conn, slot.auth, max_sql_length=self.limits.max_sql_length, max_params=self.limits.max_sql_params
        )
        # 3. Run the handler and fully serialise the response.
        try:
            if slot.instance is None:
                ctx = ObjectContext(ObjectId(namespace_id, name, digest), slot.current_sql, slot.storage)
                slot.instance = cls(ctx, self.env)
            if kind == "alarm":
                handler = getattr(slot.instance, "alarm", None)
                if handler is None:
                    raise TypeError(f"{cls.__name__} set an alarm but defines no alarm() method")
                retry = int(h["request"].get("retry_count", 0))
                info = SimpleNamespace(retry_count=retry, is_retry=retry > 0)
                try:
                    takes_info = len(inspect.signature(handler).parameters) >= 1
                except (TypeError, ValueError):
                    takes_info = True
                result = handler(info) if takes_info else handler()
                if inspect.isawaitable(result):
                    self.loop.run_until_complete(result)
                response = Response(status=204)
            elif request.method == "HOSHIKORPC":
                from ._rpc import invoke_rpc
                response = Response.json(invoke_rpc(slot.instance,request,self.loop))
            else:
                response = slot.instance.fetch(request)
            if inspect.isawaitable(response):
                # ``async def fetch`` runs to completion on this executor's own
                # loop; the object still handles one invocation at a time.
                response = self.loop.run_until_complete(response)
            if not isinstance(response, Response):
                raise TypeError(f"Kura.fetch must return a hoshiko.Response, not {type(response).__name__}")
            if len(response.body) > self.limits.max_response_body:
                raise ValueError(
                    f"response body is {len(response.body)} bytes; the limit is {self.limits.max_response_body}"
                )
            frame = proto.encode(
                {"t": "result", "id": call_id, "outcome": "committed", "response": proto.response_to_wire(response)},
                response.body,
            )
        except BaseException as exc:  # noqa: BLE001 - any failure rolls back
            if isinstance(exc, (SystemExit, KeyboardInterrupt)):
                event(log, "handler attempted to exit the executor", logging.WARNING)
            tb = "".join(traceback.format_exception(exc))
            event(log, "handler failed; rolling back", logging.WARNING, object=digest[:16], error=repr(exc), traceback=tb)
            # Closing the connection without COMMIT rolls the transaction back.
            slot.discard()
            self.reply(call_id, "rolled_back", f"{type(exc).__name__}: {exc}")
            return
        finally:
            if slot.sql is not None:
                slot.sql.invalidate()
                slot.sql = None

        if not conn.in_transaction:
            # Cannot happen through the authorizer, but never acknowledge blindly.
            slot.discard()
            self.reply(call_id, "unknown", "transaction ended unexpectedly inside the handler")
            return

        # 4. Commit after announcing it. A changed alarm is indexed by the supervisor first.
        phase = {"t": "phase", "id": call_id, "phase": "committing"}
        if slot.alarm_touched:
            row = conn.execute("SELECT at_ms FROM _hoshiko_alarm").fetchone()
            phase["alarm"] = None if row is None else row[0]
        self.send(phase)
        if "alarm" in phase:
            ack = self._wait_phase_ack(call_id)
            if not ack.get("ok"):
                slot.discard()
                self.reply(call_id, "rolled_back", ack.get("error") or "the alarm could not be recorded")
                return
        try:
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            event(log, "commit failed", logging.ERROR, object=digest[:16], error=str(exc))
            outcome = "unknown"
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                    outcome = "rolled_back"
            except sqlite3.Error:
                outcome = "unknown"
            slot.discard()
            self.reply(call_id, outcome, f"commit failed: {exc}")
            return

        slot.commits += 1
        if request is not None and any(marker in request.url for marker in self.faults.get("kill_after_commit_urls", [])):
            os.kill(os.getpid(), 9)
            time.sleep(10)
        # 5. Reply.
        self.sock.sendall(frame)
        if slot.commits % 1000 == 0:
            self._checkpoint(slot)


    def _wait_phase_ack(self, call_id: str) -> dict:
        while True:
            frame = proto.recv_frame(self.sock)
            if frame is None:
                raise proto.ProtocolError("supervisor closed the channel during commit")
            if frame[0].get("t") == "phase_ack" and frame[0].get("id") == call_id:
                return frame[0]
            self.deferred.append(frame)


def main() -> None:
    global log
    fds = load_fds()
    sock = socket.socket(fileno=fds["sock_fd"])
    config = read_config(sock)
    log = setup_logging("executor")
    ignore_interrupts()
    watch_liveness(fds["liveness_fd"], log)
    prepare_source(config["source_dir"])
    executor = Executor(config, sock)
    try:
        executor.load_classes()
    except BaseException as exc:  # noqa: BLE001
        proto.send_frame(sock, {"t": "ready", "ok": False, "error": "".join(traceback.format_exception(exc))})
        sys.exit(1)
    proto.send_frame(sock, {"t": "ready", "ok": True, "pid": os.getpid()})
    try:
        executor.run()
    except (proto.ProtocolError, OSError) as exc:
        event(log, "executor channel closed", logging.WARNING, error=str(exc))
        executor.close_all()
        sys.exit(1)


if __name__ == "__main__":
    main()
