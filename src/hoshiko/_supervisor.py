"""The supervisor: sockets, routing, admission, deployments and child lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import signal
import socket
import sqlite3
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import _protocol as proto
from ._build import (
    LOCK_NAME,
    BuildError,
    build_environment,
    copy_source,
    load_all_migrations,
    target_name,
    validate,
)
from ._child import faults
from ._http import HttpError, encode_response, read_request_with_continue, simple_response
from ._limits import Limits
from ._log import configure as configure_logging
from ._log import event
from ._manifest import Manifest, ManifestError, load_manifest
from ._migrations import Migration, MigrationError
from ._procs import Child, ChildStartError, Liveness, runtime_path, spawn
from ._scheduler import Call, Scheduler
from ._storage import (
    ControlDB,
    DataDir,
    FileLock,
    StorageError,
    acquire_directory_lock,
    check_data_dir,
    check_sqlite,
    database_digest,
    identity_digest,
    source_digest,
    validate_object_name,
)

log = logging.getLogger("hoshiko.supervisor")


class ActivationError(RuntimeError):
    pass


class ManagementError(RuntimeError):
    pass


def _fault(name: str, version: int) -> None:
    if faults().get(name) == version:
        event(log, f"test fault {name}: exiting", logging.WARNING)
        os._exit(99)


# --------------------------------------------------------------------------
# HTTP worker pool


class WorkerSlot:
    def __init__(self, index: int, child: Child):
        self.index = index
        self.child = child
        self.pending: dict[str, asyncio.Future] = {}


# --------------------------------------------------------------------------
# Deployments


class Deployment:
    def __init__(
        self,
        sup: "Supervisor",
        *,
        app_id: str,
        version: int,
        kind: str,
        manifest: Manifest,
        source_dir: Path,
        python: str,
        migrations: dict[str, list[Migration]],
    ):
        self.sup = sup
        self.app_id = app_id
        self.version = version
        self.kind = kind
        self.manifest = manifest
        self.source_dir = source_dir
        self.python = python
        self.migrations = migrations
        self.workers: list[WorkerSlot] = []
        self.scheduler: Scheduler | None = None
        self.inflight = 0
        self.drained = asyncio.Event()
        self.drained.set()
        self.closing = False
        self.ids = itertools.count(1)
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ lifecycle

    def _config(self, role: str) -> dict:
        return {
            "role": role,
            "data_dir": str(self.sup.data.root),
            "app_id": self.app_id,
            "version": self.version,
            "source_dir": str(self.source_dir),
            "manifest": self.manifest.to_dict(),
            "limits": self.sup.limits.to_dict(),
        }

    def _child_env(self) -> dict:
        storage = self.sup.data.root / "storage" / self.app_id
        storage.mkdir(mode=0o700, parents=True, exist_ok=True)
        env = {
            "HOSHIKO_STORAGE_DIR": str(storage),
            "HOSHIKO_APP": self.manifest.name,
            "HOSHIKO_VERSION": str(self.version),
            "HOSHIKO_DEPLOYMENT_KIND": self.kind,
        }
        if self.kind == "dev" and os.environ.get("PYTHONPATH"):
            # `hoshiko dev` runs with the developer's interpreter, so source checkouts on
            # PYTHONPATH stay importable (after the runtime, which spawn() puts first).
            env["HOSHIKO_EXTRA_PYTHONPATH"] = os.environ["PYTHONPATH"]
        return env

    async def _spawn(self, role: str, module: str) -> Child:
        child, _ = await spawn(
            role,
            module,
            python=self.python,
            runtime=self.sup.runtime,
            liveness=self.sup.liveness,
            config=self._config(role),
            cwd=str(self.source_dir),
            extra_env=self._child_env(),
        )
        event(log, f"{role} started", pid=child.pid, version=self.version)
        return child

    async def start(self) -> None:
        try:
            for i in range(self.sup.limits.http_workers):
                self._add_worker(i, await self._spawn("http", "hoshiko._worker"))
            await self.start_executors()
        except BaseException:
            await self.stop()
            raise

    async def start_executors(self) -> None:
        self.scheduler = Scheduler(self.sup.limits, self.version, lambda: self._spawn("executor", "hoshiko._executor"))
        if self.manifest.durable_objects:
            for i in range(self.sup.limits.executors):
                self.scheduler.add_executor(i, await self._spawn("executor", "hoshiko._executor"))

    def _track(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    def _add_worker(self, index: int, child: Child) -> None:
        slot = WorkerSlot(index, child)
        if index < len(self.workers):
            self.workers[index] = slot
        else:
            self.workers.append(slot)
        self._track(self._pump_worker(slot))

    async def _pump_worker(self, slot: WorkerSlot) -> None:
        await slot.child.pump(lambda h, b: self._on_worker_frame(slot, h, b))
        for fut in slot.pending.values():
            if not fut.done():
                fut.set_result(({"t": "http_response", "outcome": "worker_exit"}, b""))
        slot.pending.clear()
        if self.closing:
            return
        event(log, "http worker exited; replacing it", logging.WARNING, pid=slot.child.pid,
              status=slot.child.proc.returncode, version=self.version)
        try:
            self._add_worker(slot.index, await self._spawn("http", "hoshiko._worker"))
        except Exception as exc:
            event(log, "failed to replace http worker", logging.ERROR, error=str(exc))

    def _on_worker_frame(self, slot: WorkerSlot, h: dict, body: bytes) -> None:
        kind = h["t"]
        if kind == "http_response":
            fut = slot.pending.pop(h["id"], None)
            if fut is not None and not fut.done():
                fut.set_result((h, body))
        elif kind == "object_call":
            self._track(self._object_call(slot, h, body))
        elif kind == "db_call":
            self._track(self._db_call(slot, h))

    async def _reply(self, slot: WorkerSlot, call_id: str, meta: dict, body: bytes = b"") -> None:
        if not slot.child.alive:
            return
        try:
            slot.child.send(dict(meta, t="call_result", id=call_id), body)
            await slot.child.writer.drain()
        except (ConnectionError, OSError):
            pass

    async def _object_call(self, slot: WorkerSlot, h: dict, body: bytes) -> None:
        spec = self.manifest.durable_objects.get(h["binding"])
        rid = h.get("request_id")
        if spec is None or self.scheduler is None:
            await self._reply(slot, h["id"], {"outcome": "rejected", "error": "unknown object binding", "request_id": rid})
            return
        try:
            name = validate_object_name(h["name"], self.sup.limits.max_object_name_bytes)
        except (TypeError, ValueError) as exc:
            await self._reply(slot, h["id"], {"outcome": "rejected", "error": str(exc), "request_id": rid})
            return
        fut = asyncio.get_running_loop().create_future()
        call = Call(
            key=identity_digest(self.app_id, spec.namespace_id, name),
            binding=spec.binding,
            namespace_id=spec.namespace_id,
            name=name,
            request=h["request"],
            body=body,
            request_id=rid,
            future=fut,
        )
        self.scheduler.admit(call)
        meta, rbody = await fut
        await self._reply(slot, h["id"], dict(meta, request_id=rid), rbody)

    async def _db_call(self, slot: WorkerSlot, h: dict) -> None:
        spec = self.manifest.databases.get(h["binding"])
        rid = h.get("request_id")
        if spec is None:
            await self._reply(slot, h["id"], {"outcome": "rejected", "error": "unknown database binding", "request_id": rid})
            return
        meta, body = await self.sup.dbservice.call(
            {
                "t": "query",
                "app_id": self.app_id,
                "database_id": spec.database_id,
                "op": h["op"],
                "statements": h["statements"],
            }
        )
        meta = {k: v for k, v in meta.items() if k in ("outcome", "error", "result")}
        meta["request_id"] = rid
        await self._reply(slot, h["id"], meta, body)

    # ------------------------------------------------------------ HTTP

    def pick_worker(self) -> WorkerSlot | None:
        alive = [w for w in self.workers if w.child.alive]
        if not alive:
            return None
        # Least loaded, rotating among ties so idle workers share traffic.
        self._rr = (getattr(self, "_rr", -1) + 1) % len(alive)
        rotated = alive[self._rr:] + alive[: self._rr]
        return min(rotated, key=lambda w: len(w.pending))

    async def handle_http(self, rid: str, request_meta: dict, body: bytes) -> tuple[dict, bytes]:
        slot = self.pick_worker()
        if slot is None:
            return {"outcome": "unavailable"}, b""
        call_id = f"h{next(self.ids)}"
        fut = asyncio.get_running_loop().create_future()
        slot.pending[call_id] = fut
        try:
            slot.child.send({"t": "http", "id": call_id, "request_id": rid, "request": request_meta}, body)
        except ConnectionError:
            slot.pending.pop(call_id, None)
            return {"outcome": "unavailable"}, b""
        return await fut

    def ready(self) -> bool:
        workers_ok = any(w.child.alive for w in self.workers)
        objects_ok = not self.manifest.durable_objects or (self.scheduler is not None and self.scheduler.usable())
        return workers_ok and objects_ok

    async def drain(self) -> None:
        while True:
            await self.drained.wait()
            if self.scheduler is not None:
                await self.scheduler.idle.wait()
            if self.inflight == 0 and (self.scheduler is None or self.scheduler.idle.is_set()):
                return

    async def stop_executors(self) -> None:
        if self.scheduler is not None:
            await self.scheduler.close()

    async def stop(self) -> None:
        self.closing = True
        await self.stop_executors()
        await asyncio.gather(*(w.child.shutdown() for w in self.workers), return_exceptions=True)
        await asyncio.gather(*(w.child.reaped.wait() for w in self.workers), return_exceptions=True)

    def describe(self) -> dict:
        return {
            "app_id": self.app_id,
            "name": self.manifest.name,
            "version": self.version,
            "kind": self.kind,
            "http_workers": [w.child.pid for w in self.workers if w.child.alive],
            "executors": [e.child.pid for e in (self.scheduler.executors if self.scheduler else []) if e.child.alive],
            "inflight_http": self.inflight,
        }


# --------------------------------------------------------------------------
# Shared database service


class DbService:
    def __init__(self, sup: "Supervisor"):
        self.sup = sup
        self.child: Child | None = None
        self.pending: dict[str, list] = {}
        self.ids = itertools.count(1)
        self.closing = False
        self.task: asyncio.Task | None = None
        self.inflight = 0

    async def start(self) -> None:
        self.child, _ = await spawn(
            "dbservice",
            "hoshiko._dbservice",
            python=sys.executable,
            runtime=self.sup.runtime,
            liveness=self.sup.liveness,
            config={"data_dir": str(self.sup.data.root), "limits": self.sup.limits.to_dict()},
        )
        event(log, "database service started", pid=self.child.pid)
        self.task = asyncio.create_task(self._pump(self.child))

    async def _pump(self, child: Child) -> None:
        await child.pump(self._on_frame)
        for call_id, (fut, committing) in list(self.pending.items()):
            if not fut.done():
                if committing:
                    fut.set_result(({"outcome": "unknown", "error": "database service exited after starting to commit; the outcome is unknown and will not be replayed"}, b""))
                else:
                    fut.set_result(({"outcome": "rolled_back", "error": "database service exited before commit"}, b""))
        self.pending.clear()
        if self.closing:
            return
        event(log, "database service exited; restarting", logging.WARNING, status=child.proc.returncode)
        try:
            await self.start()
        except Exception as exc:
            event(log, "failed to restart database service", logging.ERROR, error=str(exc))

    def _on_frame(self, h: dict, body: bytes) -> None:
        entry = self.pending.get(h["id"])
        if entry is None:
            return
        if h["t"] == "phase":
            entry[1] = True
        elif h["t"] == "result":
            self.pending.pop(h["id"], None)
            if not entry[0].done():
                entry[0].set_result((h, body))

    async def call(self, header: dict) -> tuple[dict, bytes]:
        if self.child is None or not self.child.alive:
            return {"outcome": "rejected", "error": "database service is not available"}, b""
        if header["t"] == "query" and self.inflight >= self.sup.limits.max_database_queue * 4:
            return {"outcome": "rejected", "error": "database service is overloaded"}, b""
        call_id = f"d{next(self.ids)}"
        fut = asyncio.get_running_loop().create_future()
        self.pending[call_id] = [fut, False]
        self.inflight += 1
        try:
            self.child.send(dict(header, id=call_id))
            await self.child.writer.drain()
        except (ConnectionError, OSError):
            self.pending.pop(call_id, None)
            self.inflight -= 1
            return {"outcome": "rejected", "error": "database service is not available"}, b""
        try:
            return await fut
        finally:
            self.inflight -= 1

    async def control(self, header: dict) -> dict:
        meta, _ = await self.call(header)
        if meta["outcome"] != "committed":
            raise ManagementError(meta.get("error") or meta["outcome"])
        return meta.get("result") or {}

    async def stop(self) -> None:
        self.closing = True
        if self.child is not None:
            await self.child.shutdown()
            await self.child.reaped.wait()


# --------------------------------------------------------------------------
# Supervisor


@dataclass
class ServeOptions:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8787
    limits: Limits = field(default_factory=Limits)
    dev_project: Path | None = None
    python: str = sys.executable
    on_ready: Callable[[str], None] | None = None


class Supervisor:
    def __init__(self, opts: ServeOptions):
        self.opts = opts
        self.limits = opts.limits
        self.limits.validate()
        self.data = DataDir(Path(opts.data_dir).resolve())
        self.active: Deployment | None = None
        self.paused = False
        self.admitted = 0
        self.deploy_lock = asyncio.Lock()
        self.stopping = asyncio.Event()
        self.server: asyncio.AbstractServer | None = None
        self.mgmt: asyncio.AbstractServer | None = None
        self.dir_lock: FileLock | None = None
        self.control: ControlDB | None = None
        self.dbservice = DbService(self)
        self.url = ""

    # ------------------------------------------------------------ start-up

    async def run(self) -> None:
        check_sqlite()
        self.data.ensure()
        self.dir_lock = acquire_directory_lock(self.data)
        try:
            await self._run_locked()
        finally:
            self.dir_lock.release()

    async def _run_locked(self) -> None:
        check_data_dir(self.data)
        self.control = ControlDB(self.data.control_db)
        self.runtime = runtime_path(self.data.root)
        self.liveness = Liveness()
        event(log, "supervisor starting", pid=os.getpid(), data_dir=str(self.data.root), target=target_name(),
              sqlite=sqlite3.sqlite_version, python=sys.version.split()[0])
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stopping.set)
        await self.dbservice.start()
        await self._start_management()
        try:
            if self.opts.dev_project is not None:
                await self.deploy_dev(self.opts.dev_project)
            else:
                await self.recover()
            await self._start_http()
            maintenance = asyncio.create_task(self._maintenance())
            await self.stopping.wait()
            maintenance.cancel()
        finally:
            await self.shutdown()

    async def _start_http(self) -> None:
        self.server = await asyncio.start_server(
            self._handle_client, self.opts.host, self.opts.port, backlog=4096, limit=self.limits.max_header_bytes
        )
        sock = self.server.sockets[0]
        host, port = sock.getsockname()[:2]
        self.url = f"http://{host}:{port}" if ":" not in host else f"http://[{host}]:{port}"
        event(log, "listening", url=self.url, ready=self.is_ready())
        if self.opts.on_ready:
            self.opts.on_ready(self.url)

    async def _maintenance(self) -> None:
        tick = 0
        while True:
            await asyncio.sleep(1)
            tick += 1
            dep = self.active
            if dep is None or dep.scheduler is None:
                continue
            dep.scheduler.evict_idle()
            if tick % 30 == 0:
                for e in dep.scheduler.executors:
                    if e.idle and e.cached:
                        with contextlib.suppress(ConnectionError):
                            e.child.send({"t": "checkpoint"})

    async def shutdown(self) -> None:
        event(log, "supervisor stopping")
        if self.server is not None:
            self.server.close()
        self.paused = True
        if self.active is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.active.drain(), self.limits.drain_deadline)
            await self.active.stop()
        await self.dbservice.stop()
        if self.mgmt is not None:
            self.mgmt.close()
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.data.management_socket)
        if self.control is not None:
            self.control.close()
        os.close(self.liveness.write_fd)

    # ------------------------------------------------------------ recovery

    def _load_deployment(self, info: dict) -> Deployment:
        ddir = self.data.deployment_dir(info["app_id"], info["version"])
        meta = json.loads((ddir / "deployment.json").read_text())
        manifest = Manifest.from_dict(meta["manifest"])
        source = Path(meta["source_dir"])
        python = meta["python"]
        migrations = {b: [Migration.from_wire(m) for m in ms] for b, ms in meta["migrations"].items()}
        return Deployment(self, app_id=info["app_id"], version=info["version"], kind=info["kind"],
                          manifest=manifest, source_dir=source, python=python, migrations=migrations)

    async def recover(self) -> None:
        info = self.control.active()
        if info is None:
            event(log, "no active deployment; waiting for `hoshiko deploy`")
            return
        if info["kind"] == "dev":
            raise StorageError(f"{self.data.root} holds a `hoshiko dev` deployment; use `hoshiko dev` with it")
        dep = self._load_deployment(info)
        event(log, "recovering active deployment", version=dep.version, app=dep.manifest.name)
        await dep.start()
        await self._apply_migrations(dep)
        self.active = dep

    # ------------------------------------------------------------ deployments

    def _write_meta(self, ddir: Path, manifest: Manifest, source: Path, python: str, migrations) -> None:
        ddir.mkdir(mode=0o700, parents=True, exist_ok=True)
        meta = {
            "manifest": manifest.to_dict(),
            "source_dir": str(source),
            "python": python,
            "target": target_name(),
            "migrations": {b: [m.to_wire() for m in ms] for b, ms in migrations.items()},
            "created_at": time.time(),
        }
        tmp = ddir / "deployment.json.tmp"
        tmp.write_text(json.dumps(meta, indent=2))
        os.replace(tmp, ddir / "deployment.json")

    def _app_id_for(self, manifest: Manifest) -> str:
        current = self.control.active()
        if current is not None and current["name"] != manifest.name:
            raise ManagementError(
                f"this data directory serves application {current['name']!r}; "
                f"cannot deploy {manifest.name!r} to it"
            )
        return self.control.application_id(manifest.name)

    async def deploy_dev(self, project: Path) -> None:
        project = project.resolve()
        manifest = load_manifest(project)
        app_id = self._app_id_for(manifest)
        migrations = load_all_migrations(project, manifest)
        version = self.control.create_deployment(app_id, source_digest(project), manifest.to_dict(), "dev")
        self._write_meta(self.data.deployment_dir(app_id, version), manifest, project, sys.executable, migrations)
        dep = Deployment(self, app_id=app_id, version=version, kind="dev", manifest=manifest,
                         source_dir=project, python=sys.executable, migrations=migrations)
        try:
            await self.activate(dep, lambda m: None)
        except BaseException as exc:
            self.control.set_status(app_id, version, "failed", str(exc))
            raise

    async def deploy(self, project: Path, opts: dict, progress: Callable[[str], None]) -> dict:
        async with self.deploy_lock:
            project = Path(project).resolve()
            manifest = load_manifest(project)
            app_id = self._app_id_for(manifest)
            migrations = load_all_migrations(project, manifest)
            version = self.control.create_deployment(app_id, source_digest(project), manifest.to_dict(), "build")
            ddir = self.data.deployment_dir(app_id, version)
            progress(f"building {manifest.name} version {version} for {target_name()}")
            try:
                ddir.mkdir(mode=0o700, parents=True)
                copy_source(project, ddir / "src")
                python = await build_environment(
                    opts.get("python") or self.opts.python,
                    ddir,
                    project / LOCK_NAME,
                    find_links=opts.get("find_links") or [],
                    no_index=bool(opts.get("no_index")),
                    index_url=opts.get("index_url"),
                    progress=progress,
                )
                progress("validating in the deployment interpreter")
                await validate(python, self.runtime, ddir / "src", manifest)
                progress("validating migrations against database ledgers")
                for binding, migs in migrations.items():
                    spec = manifest.databases[binding]
                    await self.dbservice.control({
                        "t": "migrate", "app_id": app_id, "database_id": spec.database_id,
                        "migrations": [m.to_wire() for m in migs], "dry_run": True,
                    })
                self._write_meta(ddir, manifest, ddir / "src", python, migrations)
                self.control.set_status(app_id, version, "ready")
            except BaseException as exc:
                self.control.set_status(app_id, version, "failed", str(exc))
                raise
            dep = Deployment(self, app_id=app_id, version=version, kind="build", manifest=manifest,
                             source_dir=ddir / "src", python=python, migrations=migrations)
            try:
                await self.activate(dep, progress)
            except BaseException as exc:
                self.control.set_status(app_id, version, "failed", str(exc))
                raise
            return {"version": version, "app_id": app_id}

    async def _apply_migrations(self, dep: Deployment) -> list[str]:
        applied = []
        for binding, migs in dep.migrations.items():
            spec = dep.manifest.databases[binding]
            result = await self.dbservice.control({
                "t": "migrate", "app_id": dep.app_id, "database_id": spec.database_id,
                "migrations": [m.to_wire() for m in migs], "dry_run": False,
            })
            for name in result.get("applied", []):
                event(log, "migration applied", database=spec.database_id, migration=name)
                applied.append(f"{spec.database_id}:{name}")
        return applied

    async def activate(self, cand: Deployment, progress: Callable[[str], None]) -> None:
        progress("starting worker and executor pools")
        await cand.start()
        old = self.active
        if old is not None:
            progress("pausing admissions and draining the previous deployment")
            self.paused = True
            try:
                await asyncio.wait_for(old.drain(), self.limits.drain_deadline)
            except asyncio.TimeoutError:
                self.paused = False
                event(log, "activation failed: drain deadline exceeded", logging.ERROR,
                      version=cand.version, previous=old.version)
                await cand.stop()
                raise ActivationError(
                    f"draining version {old.version} exceeded {self.limits.drain_deadline}s; "
                    f"version {old.version} continues serving"
                ) from None
            await old.stop_executors()
        try:
            progress("applying pending migrations")
            await self._apply_migrations(cand)
            _fault("crash_before_switch", cand.version)
            self.control.switch_active(cand.app_id, cand.version)
            _fault("crash_after_switch", cand.version)
        except BaseException as exc:
            event(log, "activation failed", logging.ERROR, version=cand.version, error=str(exc))
            if old is not None:
                await old.start_executors()
            self.paused = False
            await cand.stop()
            raise
        self.active = cand
        self.paused = False
        event(log, "deployment active", version=cand.version, app=cand.manifest.name)
        progress(f"version {cand.version} is active")
        if old is not None:
            asyncio.create_task(old.stop())

    # ------------------------------------------------------------ HTTP

    def is_ready(self) -> bool:
        return (
            self.active is not None
            and not self.paused
            and self.active.ready()
            and self.dbservice.child is not None
            and self.dbservice.child.alive
        )

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sockname = writer.get_extra_info("sockname")
        default_host = f"{sockname[0]}:{sockname[1]}" if sockname else "localhost"
        try:
            while True:
                try:
                    req = await read_request_with_continue(reader, writer, self.limits, "http", default_host)
                except HttpError as exc:
                    writer.write(simple_response(exc.status, exc.message))
                    await writer.drain()
                    break
                if req is None:
                    break
                data, keep_alive = await self._dispatch(req)
                writer.write(data)
                await writer.drain()
                if not keep_alive:
                    break
        except (ConnectionError, asyncio.IncompleteReadError, OSError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _dispatch(self, req) -> tuple[bytes, bool]:
        rid = uuid.uuid4().hex
        extra = [("hoshiko-request-id", rid)]
        dep = self.active
        if dep is None:
            return simple_response(503, "No active deployment", keep_alive=req.keep_alive,
                                   extra=extra + [("retry-after", "1")]), req.keep_alive
        if self.paused:
            return simple_response(503, "Deployment activation in progress", keep_alive=req.keep_alive,
                                   extra=extra + [("retry-after", "1")]), req.keep_alive
        if self.admitted >= self.limits.max_admitted_http:
            event(log, "http admission rejected", logging.WARNING, request_id=rid, admitted=self.admitted)
            return simple_response(503, "Server overloaded", keep_alive=req.keep_alive,
                                   extra=extra + [("retry-after", "1")]), req.keep_alive
        started = time.monotonic()
        self.admitted += 1
        dep.inflight += 1
        dep.drained.clear()
        try:
            meta, body = await dep.handle_http(
                rid, {"method": req.method, "url": req.url, "headers": req.headers}, req.body
            )
        finally:
            self.admitted -= 1
            dep.inflight -= 1
            if dep.inflight == 0:
                dep.drained.set()
        outcome = meta.get("outcome")
        if outcome in ("worker_exit", "unavailable"):
            status = 502 if outcome == "worker_exit" else 503
            event(log, "http request failed", logging.ERROR, request_id=rid, outcome=outcome, version=dep.version)
            return simple_response(status, "HTTP worker unavailable", keep_alive=req.keep_alive, extra=extra), req.keep_alive
        response = meta["response"]
        event(log, "http request", request_id=rid, version=dep.version, method=req.method,
              status=response["status"], duration_ms=round((time.monotonic() - started) * 1000, 3))
        headers = [tuple(h) for h in response["headers"]] + extra
        return encode_response(response["status"], headers, body, keep_alive=req.keep_alive,
                               head=req.method == "HEAD"), req.keep_alive

    # ------------------------------------------------------------ management

    async def _start_management(self) -> None:
        path = self.data.management_socket
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)  # safe: we hold the directory lock
        old_umask = os.umask(0o177)
        try:
            self.mgmt = await bind_unix_server(self._handle_mgmt, path)
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)

    async def _handle_mgmt(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if not _peer_is_operator(writer):
                proto.write_frame(writer, {"t": "reply", "ok": False, "error": "permission denied"})
                await writer.drain()
                return
            frame = await proto.read_frame(reader)
            if frame is None:
                return
            req, _ = frame

            def progress(msg: str) -> None:
                proto.write_frame(writer, {"t": "progress", "msg": msg})

            try:
                result = await self._mgmt_op(req, progress)
                proto.write_frame(writer, {"t": "reply", "ok": True, "result": result})
            except (ManagementError, ActivationError, BuildError, ManifestError, MigrationError,
                    ChildStartError, StorageError, ValueError, OSError, sqlite3.Error) as exc:
                proto.write_frame(writer, {"t": "reply", "ok": False, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                log.exception("management operation failed")
                proto.write_frame(writer, {"t": "reply", "ok": False, "error": f"internal error: {exc!r}"})
            await writer.drain()
        except (ConnectionError, proto.ProtocolError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _mgmt_op(self, req: dict, progress) -> dict:
        op = req.get("op")
        if op == "health":
            return {"live": True, "ready": self.is_ready()}
        if op == "status":
            return {
                "ready": self.is_ready(),
                "url": self.url,
                "target": target_name(),
                "active": self.active.describe() if self.active else None,
                "deployments": [
                    d for app_id, _ in self.control.applications() for d in self.control.deployments(app_id)
                ],
            }
        if op == "deploy":
            if self.opts.dev_project is not None:
                raise ManagementError("`hoshiko dev` serves the local project; use `hoshiko serve` for deployments")
            return await self.deploy(Path(req["project"]), req, progress)
        if op in ("backup_object", "restore_object"):
            return await self._object_maintenance(op, req)
        if op in ("backup_database", "restore_database"):
            return await self._database_maintenance(op, req)
        raise ManagementError(f"unknown operation {op!r}")

    def _require_active(self, app: str | None) -> Deployment:
        dep = self.active
        if dep is None:
            raise ManagementError("there is no active deployment")
        if app and app not in (dep.manifest.name, dep.app_id):
            raise ManagementError(f"application {app!r} is not served by this data directory")
        return dep

    async def _object_maintenance(self, op: str, req: dict) -> dict:
        dep = self._require_active(req.get("app"))
        ns = req["namespace"]
        spec = dep.manifest.durable_objects.get(ns)
        namespace_id = spec.namespace_id if spec else ns
        name = validate_object_name(req["name"], self.limits.max_object_name_bytes)
        key = identity_digest(dep.app_id, namespace_id, name)
        path = self.data.object_db(dep.app_id, key)
        identity = (dep.app_id, namespace_id, name)
        if op == "backup_object":
            if not path.exists():
                raise ManagementError("that object has no stored state")
            dest = Path(req["dest"])
            if dest.exists() and not req.get("overwrite"):
                raise ManagementError(f"{dest} exists; pass --force to overwrite it")
            await asyncio.to_thread(_backup_sqlite, path, dest)
            event(log, "object backed up", namespace=namespace_id, object=key[:16], dest=str(dest))
            return {"dest": str(dest), "namespace_id": namespace_id}

        src = Path(req["src"])
        await asyncio.to_thread(_validate_object_backup, src, identity)
        if path.exists() and not req.get("overwrite"):
            raise ManagementError("the object already has state; confirm with --yes to overwrite it")
        sched = dep.scheduler
        if sched is not None:
            await sched.pause_object(key)
        try:
            lock = FileLock(self.data.object_lock(key))
            if not await asyncio.to_thread(lock.acquire, self.limits.lock_wait):
                raise ManagementError("could not take exclusive ownership of the object; try again")
            try:
                await asyncio.to_thread(_replace_sqlite, src, path)
            finally:
                lock.release()
        finally:
            if sched is not None:
                sched.resume_object(key)
        event(log, "object restored", namespace=namespace_id, object=key[:16], src=str(src))
        return {"restored": True, "namespace_id": namespace_id}

    async def _database_maintenance(self, op: str, req: dict) -> dict:
        dep = self._require_active(req.get("app"))
        ref = req["database"]
        spec = dep.manifest.databases.get(ref)
        database_id = spec.database_id if spec else ref
        binding = spec.binding if spec else next(
            (b.binding for b in dep.manifest.databases.values() if b.database_id == ref), None
        )
        migs = dep.migrations.get(binding, []) if binding else []
        path = self.data.database_db(dep.app_id, database_digest(dep.app_id, database_id))
        if op == "backup_database":
            dest = Path(req["dest"]).resolve()
            if dest.exists() and not req.get("overwrite"):
                raise ManagementError(f"{dest} exists; pass --force to overwrite it")
            await self.dbservice.control({"t": "backup", "app_id": dep.app_id, "database_id": database_id,
                                          "dest": str(dest)})
            return {"dest": str(dest), "database_id": database_id}
        if path.exists() and not req.get("overwrite"):
            raise ManagementError("the database already has state; confirm with --yes to overwrite it")
        result = await self.dbservice.control({
            "t": "restore", "app_id": dep.app_id, "database_id": database_id,
            "src": str(Path(req["src"]).resolve()), "migrations": [m.to_wire() for m in migs],
        })
        return {"restored": True, "database_id": database_id, "migrations_applied": result.get("applied", [])}


# --------------------------------------------------------------------------
# Helpers


def _peer_is_operator(writer: asyncio.StreamWriter) -> bool:
    sock = writer.get_extra_info("socket")
    if sock is None:
        return False
    try:
        if hasattr(socket, "SO_PEERCRED"):
            import struct

            creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _, uid, _ = struct.unpack("3i", creds)
            return uid == os.geteuid()
    except OSError:
        return False
    # Elsewhere the 0700 run directory and 0600 socket restrict access.
    return True


async def bind_unix_server(handler, path: Path) -> asyncio.AbstractServer:
    """Bind a Unix socket, working around the ~104-byte path limit on macOS."""
    path = Path(path)
    if len(os.fsencode(path)) < 100:
        return await asyncio.start_unix_server(handler, path=str(path), limit=proto.MAX_HEADER)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    cwd = os.open(".", os.O_RDONLY)
    try:
        os.chdir(path.parent)
        sock.bind(path.name)
    finally:
        os.fchdir(cwd)
        os.close(cwd)
    sock.listen(64)
    return await asyncio.start_unix_server(handler, sock=sock, limit=proto.MAX_HEADER)


def _backup_sqlite(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + f".tmp-{os.getpid()}")
    source = sqlite3.connect(src)
    target = sqlite3.connect(tmp)
    try:
        source.backup(target)
        target.execute("PRAGMA journal_mode=DELETE")
    finally:
        target.close()
        source.close()
    _fsync_path(tmp)
    os.replace(tmp, dest)


def _validate_object_backup(src: Path, identity: tuple[str, str, str]) -> None:
    if not src.is_file():
        raise ManagementError(f"{src} does not exist")
    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ManagementError("backup failed its integrity check")
        row = conn.execute("SELECT app_id, namespace_id, name FROM _hoshiko_identity").fetchone()
    except sqlite3.Error as exc:
        raise ManagementError(f"{src} is not a Hoshiko object backup: {exc}") from None
    finally:
        conn.close()
    if row is None or (row[0], row[1], bytes(row[2]).decode("utf-8", "replace")) != identity:
        raise ManagementError("backup belongs to a different object identity")


def _replace_sqlite(src: Path, path: Path) -> None:
    """Replace an object database (and its journal state) with a backup copy."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".restore-{os.getpid()}")
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(tmp)
    try:
        source.backup(target)
        target.execute("PRAGMA journal_mode=WAL")
    finally:
        target.close()
        source.close()
    _fsync_path(tmp)
    for suffix in ("-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{path}{suffix}")
    os.replace(tmp, path)
    for suffix in ("-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{tmp}{suffix}")
    _fsync_path(path.parent)


def _fsync_path(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def run_supervisor(opts: ServeOptions) -> int:
    configure_logging(f"supervisor[{os.getpid()}]")
    sup = Supervisor(opts)
    try:
        asyncio.run(sup.run())
    except (StorageError, ManifestError, MigrationError, ChildStartError, ActivationError, BuildError,
            ManagementError) as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    return 0
