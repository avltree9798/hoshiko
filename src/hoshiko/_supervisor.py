"""The supervisor: sockets, routing, admission, deployments and child lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import secrets
import signal
import socket
import sqlite3
import sys
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

from . import _protocol as proto
from ._metrics import MetricsStore
from ._routing import default_host, default_url, validate_base_domain, validate_public_url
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
from ._console_host import CONSOLE_APP, SOCKET_VAR, Jobs, LogRing, host_site_paths
from ._cron import Cron, parse_cron
from ._http import HOP_BY_HOP, HttpError, encode_head, encode_response, read_request_with_continue, simple_response
from ._limits import Limits
from ._log import configure as configure_logging
from ._log import event
from ._log import subscribe as log_subscribe
from ._log import unsubscribe as log_unsubscribe
from ._manifest import Manifest, ManifestError, load_manifest
from ._migrations import Migration, MigrationError, split_statements
from ._procs import Child, ChildStartError, Liveness, runtime_path, spawn
from ._resources import ResourceError, ResourceStore
from ._scheduler import Call, Scheduler
from ._websocket import WebSocketSession, is_websocket_upgrade, websocket_accept_key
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

SECRET_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_SKIP_DIRS = {"__pycache__", "node_modules", "venv", "env", "build", "dist"}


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
        self.streams: dict[str, asyncio.Queue] = {}
        self.sockets: dict[str, WebSocketSession] = {}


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
        secrets: dict[str, str] | None = None,
    ):
        self.sup = sup
        self.secrets = dict(secrets or {})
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
        limits=self.sup.limits.to_dict()
        if self.manifest.name==CONSOLE_APP:
            # Bounded JSON/base64 management envelopes need room beyond the raw application body limit.
            limits.update(max_request_body=max(limits['max_request_body'],4*1024*1024),
                          max_response_body=max(limits['max_response_body'],4*1024*1024))
        return {
            "role": role,
            "data_dir": str(self.sup.data.root),
            "app_id": self.app_id,
            "version": self.version,
            "source_dir": str(self.source_dir),
            "manifest": self.manifest.to_dict(),
            "limits": limits,
            "secrets": self.secrets,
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
        self.scheduler = Scheduler(self.sup.limits, self.version, lambda: self._spawn("executor", "hoshiko._executor"),
                                   on_phase=self.on_object_phase)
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
        for stream in slot.streams.values():
            stream.put_nowait(("error", b""))
        slot.streams.clear()
        for session in list(slot.sockets.values()):
            session.worker_gone()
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
            if h.get("stream"):
                stream: asyncio.Queue = asyncio.Queue()
                slot.streams[h["id"]] = stream
                call_id = h["id"]

                def cancel() -> None:
                    slot.streams.pop(call_id, None)
                    with contextlib.suppress(ConnectionError, OSError):
                        slot.child.send({"t": "http_cancel", "id": call_id})

                h = dict(h, stream=stream, cancel=cancel)
            if fut is not None and not fut.done():
                fut.set_result((h, body))
        elif kind == "http_chunk":
            stream = slot.streams.get(h["id"])
            if stream is not None:
                stream.put_nowait(("chunk", body))
        elif kind == "http_end":
            stream = slot.streams.pop(h["id"], None)
            if stream is not None:
                stream.put_nowait(("end" if h.get("ok") else "error", b""))
        elif kind in ("ws_accept", "ws_reject", "ws_send", "ws_close"):
            session = slot.sockets.get(h["id"])
            if session is not None:
                session.on_worker_frame(h, body)
        elif kind == "object_call":
            self._track(self._traced_binding('kura',slot,h,lambda fields:self._object_call(slot,fields,body)))
        elif kind == "db_call":
            self._track(self._traced_binding('database',slot,h,lambda fields:self._db_call(slot,fields)))
        elif kind == "task_result":
            fut = slot.pending.pop(h["id"], None)
            if fut is not None and not fut.done():
                fut.set_result((h, body))
        elif kind == "res_call":
            self._track(self._traced_binding(h.get('kind','resource'),slot,h,lambda fields:self._res_call(slot,fields,body)))
        elif kind == "service_call":
            self._track(self._traced_binding('service',slot,h,lambda fields:self._service_call(slot,fields,body)))

    async def _traced_binding(self,kind,slot,header,work):
        rid=header.get('request_id')
        span=self.sup.observability.start(self.manifest.name,self.version,kind,str(header.get('op','fetch'))+' '+str(header.get('binding','')),parent=header.get('trace') or self.sup.observability.context(rid),request_id=rid)
        calls=getattr(self,'_trace_calls',None)
        if calls is None:self._trace_calls={};calls=self._trace_calls
        key=(slot.child.pid,header['id']);calls[key]=span
        try:await work(dict(header,trace=span))
        except BaseException:self.sup.observability.finish(span,'error');raise
        finally:
            calls.pop(key,None)
            if span['ended_at'] is None:self.sup.observability.finish(span,'ok')

    async def _reply(self, slot: WorkerSlot, call_id: str, meta: dict, body: bytes = b"") -> None:
        span=getattr(self,'_trace_calls',{}).get((slot.child.pid,call_id))
        if span:self.sup.observability.finish(span,(meta.get('response') or {}).get('status',meta.get('outcome','ok')))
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
        meta, rbody = await self.invoke_object(spec, name, h["request"], body, rid)
        await self._reply(slot, h["id"], dict(meta, request_id=rid), rbody)

    async def invoke_object(self, spec, name: str, request: dict, body: bytes, rid: str | None,
                            kind: str = "fetch") -> tuple[dict, bytes]:
        if self.scheduler is None:
            return {"outcome": "rejected", "error": "this deployment has no object executors"}, b""
        fut = asyncio.get_running_loop().create_future()
        call = Call(
            key=identity_digest(self.app_id, spec.namespace_id, name),
            binding=spec.binding,
            namespace_id=spec.namespace_id,
            name=name,
            request=request,
            body=body,
            request_id=rid,
            future=fut,
            kind=kind,
        )
        self.scheduler.admit(call)
        return await fut

    def on_object_phase(self, call: Call, h: dict) -> None:
        """Keep the alarm index in step before an object's transaction commits."""
        if "alarm" in h:
            self.sup.control.set_alarm(self.app_id, call.key, call.namespace_id, call.name, h["alarm"])

    async def _db_call(self, slot: WorkerSlot, h: dict) -> None:
        spec = self.manifest.databases.get(h["binding"])
        rid = h.get("request_id")
        if spec is None:
            await self._reply(slot, h["id"], {"outcome": "rejected", "error": "unknown database binding", "request_id": rid})
            return
        location=self.sup.resource_location(self,"database",spec.database_id)
        meta, body = await self.sup.dbservice.call(
            {
                "t": "query",
                "app_id": location["storage_app"],
                "database_id": location["storage_key"],
                "read_only": not self.sup.catalog.allowed(location["id"],"app:"+self.manifest.name,"write"),
                "op": h["op"],
                "statements": h["statements"],
            }
        )
        meta = {k: v for k, v in meta.items() if k in ("outcome", "error", "result")}
        meta["request_id"] = rid
        await self._reply(slot, h["id"], meta, body)

    async def _res_call(self, slot: WorkerSlot, h: dict, body: bytes) -> None:
        kind = h.get("kind")
        m = self.manifest
        targets = {"kv": m.kv_namespaces, "r2": m.r2_buckets, "queue": m.queue_producers,
                   "ratelimit": m.ratelimits}.get(kind, {})
        if kind == "workflow":
            binding=h.get("binding")
            if binding not in m.workflows:
                await self._reply(slot,h['id'],{'outcome':'error','error':'unknown workflow binding'})
                return
            try:
                args=dict(h.get('args') or {},version=self.version)
                meta,data=await self.sup.workflow_store.run(self.sup.workflow_store.namespace(self.app_id,binding,m.workflows[binding]),h['op'],args,body)
                if h['op']=='create':self.sup.observability.link('workflow',self.sup.workflow_store.namespace(self.app_id,binding,m.workflows[binding])+':'+str(args.get('id')),h.get('trace'))
                await self._reply(slot,h['id'],dict(meta,outcome='ok'),data)
            except (ValueError,TypeError) as exc:
                await self._reply(slot,h['id'],{'outcome':'error','error':str(exc)})
            return
        target = targets.get(h.get("binding"))
        if kind == "cache":
            from ._cache import CacheStorage
            name=h.get("binding")
            if isinstance(name,str) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}",name):
                target=f"{self.app_id}:{name}"
        rid = h.get("request_id")
        if target is None:
            await self._reply(slot, h["id"], {"outcome": "error", "error": f"unknown {kind} binding",
                                              "request_id": rid})
            return
        try:
            args = h.get("args") or {}
            if kind == "ratelimit":
                # Policy comes from the deployed manifest, never from the child process.
                args = {"key": args.get("key"), **target["simple"]}
                target = f"{self.app_id}:{target['namespace_id']}"
            if kind in ('kv','r2','queue'):
                operation='read' if h['op'] in ('get','list','head') else 'write'
                target=self.sup.resource_location(self,{'kv':'store','r2':'bucket','queue':'queue'}[kind],target,operation)['storage_key']
            meta, data = await self.sup.resources.run(kind, h["op"], target, args, body)
        except ResourceError as exc:
            await self._reply(slot, h["id"], {"outcome": "error", "error": str(exc), "request_id": rid})
            return
        except Exception as exc:  # noqa: BLE001
            event(log, f"{kind} operation failed", logging.ERROR, request_id=rid, error=repr(exc))
            await self._reply(slot, h["id"], {"outcome": "error", "error": f"internal error: {exc}",
                                              "request_id": rid})
            return
        if kind == "queue":
            if h['op']=='send':
                for message_id in meta.get('ids',[]):self.sup.observability.link('queue',message_id,h.get('trace'))
            self.sup.queue_wakeup.set()
        await self._reply(slot, h["id"], dict(meta, outcome="ok", request_id=rid), data)

    async def _service_call(self, slot: WorkerSlot, h: dict, body: bytes) -> None:
        rid = h.get("request_id")
        name = self.manifest.services.get(h.get("binding"))
        target = self.sup.apps.get(name) if name else None
        if name is None:
            error = "unknown service binding"
        elif target is None:
            error = f"service {name!r} has no active deployment on this host"
        elif name in self.sup.paused:
            error = f"service {name!r} is activating a new version; try again"
        else:
            error = None
        if error is not None:
            await self._reply(slot, h["id"], {"outcome": "error", "error": error, "request_id": rid})
            return
        meta, rbody = await self.sup.forward(target, rid, dict(h["request"],_trace=h.get("trace")), body, collect=True)
        if meta.get("outcome") in ("worker_exit", "unavailable", "stream_error"):
            await self._reply(slot, h["id"], {"outcome": "error", "error": f"service {name!r} is unavailable",
                                              "request_id": rid})
            return
        await self._reply(slot, h["id"], {"outcome": "ok", "response": meta["response"], "request_id": rid}, rbody)

    async def run_task(self,header:dict,body:bytes=b'',timeout:float|None=None)->dict:
        header=dict(header);rid=header.get('request_id') or uuid.uuid4().hex;header['request_id']=rid
        parents=[];parent=header.get('trace')
        if header.get('kind')=='queue':
            parents=[p for message in header.get('messages',[]) if (p:=self.sup.observability.parent('queue',message['id']))]
            parent=parents[0] if parents else parent
        if header.get('kind')=='workflow':
            namespace=self.sup.workflow_store.namespace(self.app_id,header['binding'],self.manifest.workflows[header['binding']])
            parent=self.sup.observability.parent('workflow',namespace+':'+header['run_id']) or parent
        span=self.sup.observability.start(self.manifest.name,self.version,header.get('kind','task'),header.get('binding') or header.get('queue') or header.get('cron') or 'background task',parent=parent,request_id=rid,links=parents[:100])
        header['trace']=span
        try:
            result=await self._run_task_untraced(header,body,timeout);self.sup.observability.finish(span,result.get('outcome','error'));return result
        except BaseException:self.sup.observability.finish(span,'error');raise

    async def _run_task_untraced(self, header: dict, body: bytes = b"", timeout: float | None = None) -> dict:
        """Run a scheduled or queue handler on an HTTP worker and return its ``task_result``."""
        slot = self.pick_worker()
        if slot is None:
            return {"outcome": "error", "error": "no HTTP worker is available"}
        call_id = f"t{next(self.ids)}"
        fut = asyncio.get_running_loop().create_future()
        slot.pending[call_id] = fut
        self.inflight += 1
        self.drained.clear()
        try:
            slot.child.send(dict(header, t="task", id=call_id), body)
            meta, _ = await asyncio.wait_for(fut, timeout)
        except ConnectionError:
            return {"outcome": "error", "error": "the HTTP worker is not available"}
        except asyncio.TimeoutError:
            return {"outcome": "error", "error": f"the handler did not finish within {timeout}s"}
        finally:
            slot.pending.pop(call_id, None)
            self.inflight -= 1
            if self.inflight == 0:
                self.drained.set()
        if meta.get("t") != "task_result":
            return {"outcome": "error", "error": "the HTTP worker exited while running the handler"}
        return meta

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
            slot.child.send({"t": "http", "id": call_id, "request_id": rid, "request": request_meta,"trace":request_meta.get("_trace")}, body)
        except ConnectionError:
            slot.pending.pop(call_id, None)
            return {"outcome": "unavailable"}, b""
        return await fut

    async def open_websocket(self, rid: str, request_meta: dict) -> WebSocketSession | None:
        slot = self.pick_worker()
        if slot is None:
            return None
        call_id = f"w{next(self.ids)}"
        session = WebSocketSession(call_id, slot.child.send, lambda: slot.sockets.pop(call_id, None))
        slot.sockets[call_id] = session
        try:
            slot.child.send({"t": "ws_connect", "id": call_id, "request_id": rid, "request": request_meta})
        except ConnectionError:
            slot.sockets.pop(call_id, None)
            return None
        await session.ready
        if not session.accepted:
            slot.sockets.pop(call_id, None)
        return session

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
        for w in self.workers:
            for session in list(w.sockets.values()):
                session.worker_gone(1001, "the application is restarting")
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
            "workflows": dict(self.manifest.workflows),
            "assets": dict(self.manifest.assets),
            "routes": list(self.manifest.routes),
            "default_route": None if self.manifest.routes else default_host(self.manifest.name, self.sup.opts.base_domain),
            "default_url": None if self.manifest.routes else default_url(
                self.manifest.name, self.sup.opts.base_domain, self.sup.opts.public_url, urlsplit(self.sup.url).port),
            "crons": list(self.manifest.crons),
            "queues": sorted(self.manifest.queue_consumers),
            "dead_letter_queues": sorted({s.dead_letter_queue for s in self.manifest.queue_consumers.values() if s.dead_letter_queue}),
            "secrets": sorted(self.secrets),
            "vars": sorted(self.manifest.vars),
            "bindings": {
                "databases": {b: s.database_id for b, s in self.manifest.databases.items()},
                "kura": {b: s.namespace_id for b, s in self.manifest.durable_objects.items()},
                "stores": dict(self.manifest.kv_namespaces),
                "buckets": dict(self.manifest.r2_buckets),
                "queues": dict(self.manifest.queue_producers),
                "links": dict(self.manifest.services),
                "ratelimits": dict(self.manifest.ratelimits),
            },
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
    dev_projects: list[Path] = field(default_factory=list)
    reload: bool = True
    python: str = sys.executable
    on_ready: Callable[[str], None] | None = None
    admin_host: str | None = None  # None: no admin server
    admin_port: int = 8788
    admin_ssl: object | None = None  # ssl.SSLContext
    admin_max_upload: int = 64 * 1024 * 1024
    on_admin_ready: Callable[[str], None] | None = None
    base_domain: str = "localhost"
    public_url: str | None = None

    def __post_init__(self):
        self.base_domain = validate_base_domain(self.base_domain)
        self.public_url = validate_public_url(self.public_url, self.base_domain)


class Supervisor:
    def __init__(self, opts: ServeOptions):
        self.opts = opts
        self.limits = opts.limits
        self.limits.validate()
        self.data = DataDir(Path(opts.data_dir).resolve())
        self.apps: dict[str, Deployment] = {}  # application name -> active deployment
        self.paused: set[str] = set()  # applications activating a new version
        self.dev_apps: dict[Path, str] = {}  # `hoshiko dev` project -> application name
        self.admitted = 0
        self.deploy_lock = asyncio.Lock()
        self.stopping = asyncio.Event()
        self.queue_wakeup = asyncio.Event()
        self.server: asyncio.AbstractServer | None = None
        self.mgmt: asyncio.AbstractServer | None = None
        self.admin = None
        self.jobs = Jobs()
        self.console_problem: str | None = None
        self.console_ready = False
        self.console_setup: tuple[bytes, float] | None = None
        self.upload_tickets: dict[str, tuple[float, str | None, str | None, str | None]] = {}
        self.connections = 0
        self.log_ring = LogRing()
        self.dir_lock: FileLock | None = None
        self.control: ControlDB | None = None
        self.workflow_store = None
        self.workflow_tasks = set()
        self.metrics: MetricsStore | None = None
        self.resources: ResourceStore | None = None
        self.dbservice = DbService(self)
        self.url = ""
        self._bg: set[asyncio.Task] = set()

    def resource_location(self, dep, kind, target, operation="read"):
        return self.catalog.location(dep.manifest.name,dep.app_id,kind,target,operation)

    def database_location(self, app_id, manifest, target):
        r=self.catalog.resolve(manifest.name,'database',target,app_id)
        return r['storage_app'],r['storage_key']

    def validate_resources(self, manifest, app_id, principal=None):
        from ._deployment_policy import validate_deployment_ownership
        validate_deployment_ownership(self,manifest)
        self.catalog.validate(manifest,app_id,principal,self.apps[manifest.name].manifest if manifest.name in self.apps else None)
        if '*' in manifest.routes and (manifest.name not in self.apps or '*' not in self.apps[manifest.name].manifest.routes):
            self.access.require(principal,'*','admin')
        active=self.apps.get(manifest.name)
        for alias,target in manifest.services.items():
            if active and active.manifest.services.get(alias)==target: continue
            self.access.require(principal,target,'invoke')

    def adopt_resources(self, dep):
        self.catalog.adopt(dep.manifest,dep.app_id)
        for binding,spec in dep.manifest.workflows.items():
            self.workflow_store.namespace(dep.app_id,binding,spec)

    @property
    def dev(self) -> bool:
        return bool(self.opts.dev_projects)

    def _spawn_bg(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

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
        from ._access import AccessStore
        self.access = AccessStore(self.control.conn)
        from ._releases import ReleaseStore
        self.releases = ReleaseStore(self.control.conn)
        from ._catalog import ResourceCatalog
        self.catalog = ResourceCatalog(self.control.conn)
        from ._previews import preview_schema
        preview_schema(self.control.conn)
        self.resources = ResourceStore(self.data.root / "resources")
        from ._snapshots import Snapshots
        self.snapshots=Snapshots(self)
        from ._delivery import Delivery
        self.delivery=Delivery(self)
        from ._environments import Environments
        self.environments=Environments(self)
        self.catalog.discover(self.resources)
        self.catalog.discover_databases(self.control.conn.execute("SELECT app_id,manifest FROM deployments WHERE status IN ('active','ready') ORDER BY created_at"))
        self.metrics = MetricsStore(self.data.root / "metrics.sqlite3")
        from ._observability import Observability
        self.observability=Observability(self.data.root/'observability.sqlite3',lambda name:list(self.control.secrets(self.apps[name].app_id).values()) if name in self.apps else [])
        self.log_ring.start()
        self.observation_queue=log_subscribe(5000)
        self._spawn_bg(self.observability.consume(self.observation_queue))
        from ._workflows import WorkflowStore
        self.workflow_store = WorkflowStore(self.data.root / "workflows.sqlite3")
        self.runtime = runtime_path(self.data.root)
        self.liveness = Liveness()
        event(log, "supervisor starting", pid=os.getpid(), data_dir=str(self.data.root), target=target_name(),
              sqlite=sqlite3.sqlite_version, python=sys.version.split()[0])
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stopping.set)
        await self.dbservice.start()
        await self._start_management()
        loops: list[asyncio.Task] = []
        try:
            if self.dev:
                for project in self.opts.dev_projects:
                    await self.deploy_dev(project)
            else:
                await self.recover()
            await self._start_http()
            await self._start_admin()
            loops = [asyncio.create_task(self._forever(f)) for f in (self._maintenance, self._cron_loop,
                                                                      self._queue_loop, self._alarm_loop, self._workflow_loop)]
            if self.dev and self.opts.reload:
                loops.append(asyncio.create_task(self._forever(self._watch_dev)))
            await self.stopping.wait()
        finally:
            for t in loops + list(self._bg):
                t.cancel()
            await self.shutdown()

    async def _start_http(self) -> None:
        self.server = await asyncio.start_server(
            self._handle_client, self.opts.host, self.opts.port, backlog=4096, limit=self.limits.max_header_bytes
        )
        sock = self.server.sockets[0]
        host, port = sock.getsockname()[:2]
        self.url = f"http://{host}:{port}" if ":" not in host else f"http://[{host}]:{port}"
        event(log, "listening", url=self.url, ready=self.is_ready(), apps=sorted(self.apps))
        if self.opts.on_ready:
            self.opts.on_ready(self.url)

    async def _start_admin(self) -> None:
        if self.opts.admin_host is None:
            return
        from ._admin import AdminServer, _remove_tree

        await asyncio.to_thread(_remove_tree, self.data.root / "uploads")  # left by an interrupted upload
        self.admin = AdminServer(self, self.opts.admin_host, self.opts.admin_port, ssl_context=self.opts.admin_ssl,
                                 max_upload=self.opts.admin_max_upload)
        url = await self.admin.start()
        self.log_ring.start()
        self._spawn_bg(self.ensure_console())
        if self.opts.on_admin_ready:
            self.opts.on_admin_ready(url)

    async def ensure_console(self) -> None:
        """Deploy the bundled dashboard (a Kitsune hoshi) if it is missing or out of date."""
        from ._console_host import console_digest, console_source, kitsune_missing, log_console_problem, new_secret_key

        problem = kitsune_missing()
        if problem:
            self.console_problem = problem
            log_console_problem(problem)
            return
        digest = "console:" + await asyncio.to_thread(console_digest)
        current = next((i for i in self.control.active_all() if i["name"] == CONSOLE_APP), None)
        if current is not None and current["source_digest"] == digest and CONSOLE_APP in self.apps:
            self.console_ready = True
            return
        app_id = self.control.application_id(CONSOLE_APP)
        if "APP_KEY" not in self.control.secrets(app_id):
            self.control.put_secret(app_id, "APP_KEY", new_secret_key())
        try:
            await self.deploy(console_source(), {"_console": True, "_digest": digest, "no_index": True},
                              lambda msg: event(log, "dashboard: " + msg))
        except MANAGEMENT_ERRORS as exc:
            self.console_problem = f"the dashboard failed to start: {exc}"
            log_console_problem(self.console_problem)
        else:
            self.console_ready = True

    async def _forever(self, loop_fn) -> None:
        """Run a background loop, restarting it (after logging) if it fails."""
        while True:
            try:
                await loop_fn()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                event(log, f"background loop {loop_fn.__name__} failed; restarting", logging.ERROR,
                      traceback=traceback.format_exc())
                await asyncio.sleep(1)

    async def _workflow_loop(self):
        while True:
            await asyncio.sleep(.5)
            for dep in list(self.user_apps().values()):
                for binding in dep.manifest.workflows:
                    if len(self.workflow_tasks)>=4: break
                    ns=self.workflow_store.namespace(dep.app_id,binding,dep.manifest.workflows[binding])
                    run=await asyncio.to_thread(self.workflow_store.claim,ns,dep.version)
                    if run is None: continue
                    task=asyncio.create_task(self._run_workflow(dep,binding,ns,run))
                    self.workflow_tasks.add(task)
                    task.add_done_callback(self.workflow_tasks.discard)

    async def _run_workflow(self,dep,binding,namespace,run):
        result=await dep.run_task({'kind':'workflow','binding':binding,'run_id':run['id'],'params':run['params'],'lease':run['lease'],'attempt':run['attempt']},timeout=self.limits.invocation_deadline)
        if result.get('outcome')!='ok':
            with contextlib.suppress(ValueError):
                await self.workflow_store.run(namespace,'fail',{'id':run['id'],'lease':run['lease'],'error':result.get('error','Workflow worker failed')},b'')

    async def _maintenance(self) -> None:
        tick = 0
        while True:
            await asyncio.sleep(1)
            tick += 1
            if tick % 30 == 0:
                await self.snapshots.tick();self.observability.prune()
            if tick % 2 == 0:
                await self.metrics.flush()
            for dep in list(self.apps.values()):
                if dep.scheduler is None:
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
        if self.admin is not None:
            await self.admin.stop()
        self.paused.update(self.apps)
        deps = list(self.apps.values())
        if deps:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.gather(*(d.drain() for d in deps)), self.limits.drain_deadline)
            await asyncio.gather(*(d.stop() for d in deps), return_exceptions=True)
        await self.dbservice.stop()
        if self.mgmt is not None:
            self.mgmt.close()
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.data.management_socket)
        if self.workflow_tasks:
            for task in list(self.workflow_tasks): task.cancel()
            await asyncio.gather(*list(self.workflow_tasks), return_exceptions=True)
        if self.workflow_store is not None:
            self.workflow_store.close()
        if self.metrics is not None:
            try:
                await self.metrics.flush()
            finally:
                self.metrics.close()
        if hasattr(self,'observation_queue'):log_unsubscribe(self.observation_queue)
        if hasattr(self,'observability'):self.observability.close()
        if self.resources is not None:
            self.resources.close()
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
                          manifest=manifest, source_dir=source, python=python, migrations=migrations,
                          secrets=self._secrets_for(info["app_id"], manifest))

    async def recover(self) -> None:
        infos = self.control.active_all()
        if not infos:
            event(log, "no active deployment; waiting for `hoshiko deploy`")
            return
        for info in infos:
            if info["kind"] == "dev":
                raise StorageError(f"{self.data.root} holds a `hoshiko dev` deployment; use `hoshiko dev` with it")
        for info in infos:
            dep = self._load_deployment(info)
            self.validate_resources(dep.manifest,dep.app_id)
            self.adopt_resources(dep)
            event(log, "recovering active deployment", version=dep.version, app=dep.manifest.name)
            await dep.start()
            await self._apply_migrations(dep)
            self.apps[dep.manifest.name] = dep

    # ------------------------------------------------------------ secrets

    def _secrets_for(self, app_id: str, manifest: Manifest, project: Path | None = None) -> dict[str, str]:
        values = self.control.secrets(app_id)
        if manifest.name == CONSOLE_APP:
            values[SOCKET_VAR] = str(self.data.management_socket)
            if self.opts.admin_ssl is not None:  # sign-in cookies only ever travel over TLS
                values["SESSION_SECURE_COOKIE"] = "true"
        if project is not None:
            values.update(read_dev_vars(project / ".dev.vars"))
        taken = manifest.binding_names() | set(manifest.vars)
        for name in [n for n in values if n in taken]:
            event(log, "secret ignored: it has the name of a binding or variable", logging.WARNING, secret=name)
            del values[name]
        return values

    async def _reload_secrets(self, name: str) -> None:
        """Restart an application's pools so a changed secret takes effect."""
        dep = self.apps.get(name)
        if dep is None:
            return
        if dep.kind == "dev":
            project = next((p for p, n in self.dev_apps.items() if n == name), dep.source_dir)
            await self.deploy_dev(project, reload=True)
            return
        cand = self._load_deployment({"app_id": dep.app_id, "version": dep.version, "kind": dep.kind})
        await self.activate(cand, lambda m: None, same_version=True)

    # ------------------------------------------------------------ deployments

    def _write_meta(self, ddir: Path, manifest: Manifest, source: Path, python: str, migrations, artifact_parent=None) -> None:
        ddir.mkdir(mode=0o700, parents=True, exist_ok=True)
        meta = {
            "manifest": manifest.to_dict(),
            "source_dir": str(source),
            "python": python,
            "target": target_name(),
            "migrations": {b: [m.to_wire() for m in ms] for b, ms in migrations.items()},
            "created_at": time.time(),
        }
        if artifact_parent:meta['artifact_parent']=artifact_parent
        tmp = ddir / "deployment.json.tmp"
        tmp.write_text(json.dumps(meta, indent=2))
        os.replace(tmp, ddir / "deployment.json")

    async def deploy_dev(self, project: Path, *, reload: bool = False) -> None:
        project = Path(project).resolve()
        manifest = load_manifest(project)
        if not manifest.routes:
            try:
                default_host(manifest.name, self.opts.base_domain)
            except ValueError as exc:
                raise ManifestError(str(exc)) from None
        owner = next((p for p, n in self.dev_apps.items() if n == manifest.name), None)
        if owner is not None and owner != project:
            raise ManagementError(f"{owner} and {project} both define application {manifest.name!r}")
        app_id = self.control.application_id(manifest.name)
        self.validate_resources(manifest,app_id)
        self.catalog.adopt(manifest,app_id)
        migrations = load_all_migrations(project, manifest)
        version = self.control.create_deployment(app_id, source_digest(project), manifest.to_dict(), "dev")
        self._write_meta(self.data.deployment_dir(app_id, version), manifest, project, sys.executable, migrations)
        dep = Deployment(self, app_id=app_id, version=version, kind="dev", manifest=manifest,
                         source_dir=project, python=sys.executable, migrations=migrations,
                         secrets=self._secrets_for(app_id, manifest, project))
        try:
            await self.activate(dep, lambda m: None)
        except BaseException as exc:
            self.control.set_status(app_id, version, "failed", str(exc))
            raise
        previous = self.dev_apps.get(project)
        self.dev_apps[project] = manifest.name
        if reload and previous is not None and previous != manifest.name:
            # The project was renamed: retire the application it used to serve.
            old = self.apps.pop(previous, None)
            if old is not None:
                self._spawn_bg(self._retire(old))

    async def _retire(self, dep: Deployment) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(dep.drain(), self.limits.drain_deadline)
        await dep.stop()

    async def deploy(self, project: Path, opts: dict, progress: Callable[[str], None]) -> dict:
        async with self.deploy_lock:
            project = Path(project).resolve()
            manifest = load_manifest(project)
            if opts.get("_preview_generation"):
                parent,slug,generation=opts["_preview_generation"]
                row=self.control.conn.execute('SELECT generation FROM preview_environments WHERE parent=? AND name=? AND deleted=0',(parent,slug)).fetchone()
                if row is None or row[0]!=generation: raise ManagementError("preview was removed or replaced before deployment")
            if opts.get("_parent_version"):
                parent,version=opts["_parent_version"]
                if self._require_active(parent).version!=version: raise ManagementError("parent deployment changed; refresh and retry")
            if opts.get("_principal"):
                self.access.require(opts["_principal"],manifest.name,"settings" if opts.get("_settings_deploy") else "deploy")
            if "_expected_version" in opts:
                active = self._require_active(manifest.name)
                if active.version != opts["_expected_version"]:
                    raise ManagementError("This application changed while settings were open. Reload settings and try again.")
                if (set(manifest.vars) | manifest.binding_names()) & set(self.control.secrets(active.app_id)):
                    raise ManagementError("A variable or binding cannot share a name with a stored secret.")
            if not manifest.routes:
                try:
                    default_host(manifest.name, self.opts.base_domain)
                except ValueError as exc:
                    raise ManagementError(str(exc)) from None
            if manifest.name == CONSOLE_APP and not opts.get("_console"):
                raise ManagementError(f"{CONSOLE_APP!r} is reserved for Hoshiko's dashboard; rename your hoshi")
            app_id = self.control.application_id(manifest.name)
            self.validate_resources(manifest,app_id,opts.get("_principal"))
            self.catalog.prepare(manifest,app_id)
            migrations = load_all_migrations(project, manifest)
            digest = opts.get("_digest") or source_digest(project)
            version = self.control.create_deployment(app_id, digest, manifest.to_dict(), "build")
            ddir = self.data.deployment_dir(app_id, version)
            progress(f"building {manifest.name} version {version} for {target_name()}")
            try:
                ddir.mkdir(mode=0o700, parents=True)
                copy_source(project, ddir / "src")
                if opts.get('_reuse_python'):
                    python=opts['_reuse_python']
                    if not Path(python).is_file():raise BuildError('the source dependency environment is unavailable')
                    progress('reusing the verified artifact dependency environment')
                else:
                    python = await build_environment(
                        opts.get("python") or self.opts.python,
                        ddir,
                        project / LOCK_NAME,
                        find_links=opts.get("find_links") or [],
                        no_index=bool(opts.get("no_index")),
                        index_url=opts.get("index_url"),
                        progress=progress,
                        host_paths=host_site_paths() if manifest.name == CONSOLE_APP and opts.get("_console") else None,
                    )
                progress("validating in the deployment interpreter")
                await validate(python, self.runtime, ddir / "src", manifest)
                progress("validating migrations against database ledgers")
                for binding, migs in migrations.items():
                    spec = manifest.databases[binding]
                    await self.dbservice.control({
                        "t": "migrate", "app_id": self.database_location(app_id,manifest,spec.database_id)[0], "database_id": self.database_location(app_id,manifest,spec.database_id)[1],
                        "migrations": [m.to_wire() for m in migs], "dry_run": True,
                    })
                self._write_meta(ddir, manifest, ddir / "src", python, migrations,artifact_parent=opts.get("_artifact_parent"))
                self.control.set_status(app_id, version, "ready")
            except BaseException as exc:
                self.control.set_status(app_id, version, "failed", str(exc))
                raise
            if opts.get('_build_only'):
                self.control.set_status(app_id,version,'candidate')
                progress(f'version {version} built; active traffic was unchanged')
                return {"version":version,"app_id":app_id,"name":manifest.name,"candidate":True}
            dep = Deployment(self, app_id=app_id, version=version, kind="build", manifest=manifest,
                             source_dir=ddir / "src", python=python, migrations=migrations,
                             secrets=self._secrets_for(app_id, manifest))
            try:
                self.validate_resources(manifest,app_id,opts.get("_principal"))
                await self.activate(dep, progress)
            except BaseException as exc:
                self.control.set_status(app_id, version, "failed", str(exc))
                raise
            return {"version": version, "app_id": app_id, "name": manifest.name}

    async def _apply_migrations(self, dep: Deployment) -> list[str]:
        applied = []
        for binding, migs in dep.migrations.items():
            spec = dep.manifest.databases[binding]
            result = await self.dbservice.control({
                "t": "migrate", "app_id": self.database_location(dep.app_id,dep.manifest,spec.database_id)[0], "database_id": self.database_location(dep.app_id,dep.manifest,spec.database_id)[1],
                "migrations": [m.to_wire() for m in migs], "dry_run": False,
            })
            for name in result.get("applied", []):
                event(log, "migration applied", database=spec.database_id, migration=name)
                applied.append(f"{spec.database_id}:{name}")
        return applied

    async def activate(self, cand: Deployment, progress: Callable[[str], None], *, same_version: bool = False) -> None:
        name = cand.manifest.name
        self.validate_resources(cand.manifest,cand.app_id)
        progress("starting worker and executor pools")
        await cand.start()
        old = self.apps.get(name)
        if old is not None:
            progress("pausing admissions and draining the previous deployment")
            self.paused.add(name)
            try:
                await asyncio.wait_for(old.drain(), self.limits.drain_deadline)
            except asyncio.TimeoutError:
                self.paused.discard(name)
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
            if not same_version:
                _fault("crash_before_switch", cand.version)
                self.control.switch_active(cand.app_id, cand.version)
                _fault("crash_after_switch", cand.version)
        except BaseException as exc:
            event(log, "activation failed", logging.ERROR, version=cand.version, error=str(exc))
            if old is not None:
                await old.start_executors()
            self.paused.discard(name)
            await cand.stop()
            raise
        self.adopt_resources(cand)
        self.apps[name] = cand
        self.paused.discard(name)
        event(log, "deployment active", version=cand.version, app=name)
        progress(f"version {cand.version} is active")
        if old is not None:
            self._spawn_bg(old.stop())
        self.queue_wakeup.set()

    # ------------------------------------------------------------ hot reload

    async def _watch_dev(self) -> None:
        """Poll the dev projects and redeploy one when its files change."""
        snapshots = {p: await asyncio.to_thread(_snapshot, p, self.data.root) for p in list(self.dev_apps)}
        while True:
            await asyncio.sleep(0.5)
            for project in list(self.dev_apps):
                snap = await asyncio.to_thread(_snapshot, project, self.data.root)
                if snap == snapshots.get(project):
                    continue
                await asyncio.sleep(0.2)  # let an editor finish writing
                if await asyncio.to_thread(_snapshot, project, self.data.root) != snap:
                    continue
                snapshots[project] = snap
                event(log, "change detected; reloading", app=self.dev_apps.get(project), project=str(project))
                async with self.deploy_lock:
                    try:
                        await self.deploy_dev(project, reload=True)
                    except Exception as exc:  # noqa: BLE001
                        event(log, "reload failed; the previous version keeps serving", logging.ERROR,
                              project=str(project), error=str(exc))

    # ------------------------------------------------------------ cron triggers

    async def _cron_loop(self) -> None:
        parsed: dict[str, Cron] = {}
        while True:
            await asyncio.sleep(60 - time.time() % 60 + 0.01)
            minute = int(time.time() // 60) * 60
            when = datetime.fromtimestamp(minute, timezone.utc)
            for name, dep in list(self.apps.items()):
                if name in self.paused:
                    continue
                for expr in dep.manifest.crons:
                    cron = parsed.get(expr) or parsed.setdefault(expr, parse_cron(expr))
                    if cron.matches(when):
                        self._spawn_bg(self.fire_scheduled(dep, expr, minute * 1000))

    async def fire_scheduled(self, dep: Deployment, cron: str, scheduled_ms: int) -> dict:
        rid = uuid.uuid4().hex
        started = time.monotonic()
        result = await dep.run_task({"kind": "scheduled", "cron": cron, "scheduled_time": scheduled_ms,
                                     "request_id": rid})
        event(log, "scheduled", logging.INFO if result["outcome"] == "ok" else logging.ERROR, request_id=rid,
              app=dep.manifest.name, cron=cron, outcome=result["outcome"], **_error_field(result),
              duration_ms=round((time.monotonic() - started) * 1000, 3))
        return result

    # ------------------------------------------------------------ queue consumers

    async def _queue_loop(self) -> None:
        running: dict[tuple[str, str], asyncio.Task] = {}
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.queue_wakeup.wait(), 0.25)
            self.queue_wakeup.clear()
            for name, dep in list(self.apps.items()):
                if name in self.paused:
                    continue
                for consumer in dep.manifest.queue_consumers.values():
                    source=self.resource_location(dep,'queue',consumer.queue,'write')['storage_key']
                    key = source
                    if key in running and not running[key].done():
                        continue
                    count, oldest = await asyncio.to_thread(self.resources.queue_oldest_ready, source)
                    if count == 0:
                        continue
                    if count < consumer.max_batch_size and time.time() - oldest < consumer.max_batch_timeout:
                        continue
                    running[key] = self._spawn_bg(self._deliver_batch(dep, consumer))

    async def _deliver_batch(self, dep: Deployment, consumer) -> None:
        lease = max(60.0, 4 * self.limits.invocation_deadline)
        source=self.resource_location(dep,'queue',consumer.queue,'write')['storage_key']
        dead_target=self.resource_location(dep,'queue',consumer.dead_letter_queue,'write')['storage_key'] if consumer.dead_letter_queue else None
        msgs = await asyncio.to_thread(self.resources.queue_lease, source, consumer.max_batch_size, lease)
        if not msgs:
            return
        rid = uuid.uuid4().hex
        header = {
            "kind": "queue",
            "queue": consumer.queue,
            "request_id": rid,
            "messages": [{"id": m["id"], "size": len(m["body"]), "content_type": m["content_type"],
                          "timestamp": m["timestamp"], "attempts": m["attempts"]} for m in msgs],
        }
        started = time.monotonic()
        result = await dep.run_task(header, b"".join(m["body"] for m in msgs), timeout=lease)
        decisions = result.get("decisions")
        acked: list[str] = []
        retried: dict[str, float] = {}
        dead: dict[str, str | None] = {}
        for m in msgs:
            decision = decisions.get(m["id"]) if decisions is not None else -1.0
            if decision is None:
                acked.append(m["id"])
            elif m["attempts"] > consumer.max_retries:
                dead[m["id"]] = dead_target
            else:
                retried[m["id"]] = consumer.retry_delay if decision < 0 else float(decision)
        await asyncio.to_thread(self.resources.queue_settle, acked, retried, dead)
        event(log, "queue batch", logging.INFO if result["outcome"] == "ok" else logging.ERROR, request_id=rid,
              app=dep.manifest.name, queue=consumer.queue, messages=len(msgs), acked=len(acked),
              retried=len(retried), dead_lettered=len(dead), outcome=result["outcome"], **_error_field(result),
              duration_ms=round((time.monotonic() - started) * 1000, 3))
        self.queue_wakeup.set()

    # ------------------------------------------------------------ Durable Object alarms

    async def _alarm_loop(self) -> None:
        firing: dict[tuple[str, str], asyncio.Task] = {}
        while True:
            await asyncio.sleep(0.25)
            now_ms = int(time.time() * 1000)
            for name, dep in list(self.apps.items()):
                if name in self.paused or dep.scheduler is None:
                    continue
                for alarm in self.control.due_alarms(dep.app_id, now_ms):
                    key = (dep.app_id, alarm["key"])
                    if key in firing and not firing[key].done():
                        continue
                    firing[key] = self._spawn_bg(self._fire_alarm(dep, alarm))

    async def _fire_alarm(self, dep: Deployment, alarm: dict) -> None:
        spec = next((s for s in dep.manifest.durable_objects.values() if s.namespace_id == alarm["namespace_id"]),
                    None)
        if spec is None:
            # The namespace is no longer bound; keep the alarm for a later deployment.
            self.control.reschedule_alarm(dep.app_id, alarm["key"], int(time.time() * 1000) + 60_000,
                                          alarm["attempts"])
            return
        rid = uuid.uuid4().hex
        meta, _ = await dep.invoke_object(spec, alarm["name"], {"kind": "alarm", "retry_count": alarm["attempts"]},
                                          b"", rid, kind="alarm")
        if meta.get("skipped"):
            # The object moved or deleted its alarm since it was indexed.
            self.control.set_alarm(dep.app_id, alarm["key"], spec.namespace_id, alarm["name"], meta.get("alarm"))
            return
        if meta.get("outcome") == "committed":
            event(log, "alarm", request_id=rid, app=dep.manifest.name, namespace=spec.namespace_id,
                  object=alarm["key"][:16], outcome="ok")
            return
        attempts = alarm["attempts"] + 1
        event(log, "alarm failed", logging.ERROR, request_id=rid, app=dep.manifest.name,
              namespace=spec.namespace_id, object=alarm["key"][:16], outcome=meta.get("outcome"),
              error=meta.get("error"), attempts=attempts)
        if attempts >= 6:
            self.control.set_alarm(dep.app_id, alarm["key"], spec.namespace_id, alarm["name"], None)
            return
        backoff = min(2 ** attempts, 60) * 1000
        self.control.reschedule_alarm(dep.app_id, alarm["key"], int(time.time() * 1000) + backoff, attempts)

    # ------------------------------------------------------------ HTTP

    def user_apps(self) -> dict[str, Deployment]:
        """Active applications other than the dashboard."""
        return {n: d for n, d in self.apps.items() if n != CONSOLE_APP}

    def is_ready(self) -> bool:
        return (
            bool(self.user_apps())
            and not self.paused
            and all(d.ready() for d in self.apps.values())
            and self.dbservice.child is not None
            and self.dbservice.child.alive
        )

    def route(self, host: str | None) -> Deployment | None:
        """Pick the application for a request's host name (the dashboard is only on the admin port)."""
        apps = [d for d in self.apps.values() if d.manifest.name != CONSOLE_APP]
        if len(apps) <= 1 and (self.opts.dev_projects or self.opts.base_domain == "localhost"):
            return apps[0] if apps else None
        host = (host or "").lower().rstrip(".")
        for d in apps:
            if host in d.manifest.routes:
                return d
        best: tuple[int, Deployment] | None = None
        for d in apps:
            for r in d.manifest.routes:
                if r.startswith("*.") and host.endswith(r[1:]) and (best is None or len(r) > best[0]):
                    best = (len(r), d)
        if best is not None:
            return best[1]
        for d in apps:
            if not d.manifest.routes and host == default_host(d.manifest.name, self.opts.base_domain):
                return d
        return next((d for d in apps if "*" in d.manifest.routes), None)

    async def forward(self,dep:Deployment,rid:str,request_meta:dict,body:bytes,collect:bool=False)->tuple[dict,bytes]:
        name=request_meta.get('method','GET')+' '+urlsplit(request_meta.get('url','/')).path
        span=self.observability.start(dep.manifest.name,dep.version,'service',name,parent=request_meta.get('_trace') or self.observability.context(rid),request_id=rid)
        try:
            result=await self._forward_untraced(dep,rid,dict(request_meta,_trace=span),body,collect)
            self.observability.finish(span,(result[0].get('response') or {}).get('status',result[0].get('outcome','error')));return result
        except BaseException:self.observability.finish(span,'error');raise

    async def _forward_untraced(self, dep: Deployment, rid: str, request_meta: dict, body: bytes,
                      collect: bool = False) -> tuple[dict, bytes]:
        dep.inflight += 1
        dep.drained.clear()
        try:
            meta, data = await dep.handle_http(rid, request_meta, body)
            if collect and meta.get("stream"):
                chunks, size = [], 0
                while True:
                    kind, chunk = await meta["stream"].get()
                    if kind != "chunk":
                        break
                    size += len(chunk)
                    if size > self.limits.max_response_body:
                        meta["cancel"]()
                        kind = "error"
                        break
                    chunks.append(chunk)
                if kind != "end":
                    return {"outcome": "stream_error"}, b""
                meta = {k: v for k, v in meta.items() if k not in ("stream", "cancel")}
                data = b"".join(chunks)
            return meta, data
        finally:
            dep.inflight -= 1
            if dep.inflight == 0:
                dep.drained.set()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sockname = writer.get_extra_info("sockname")
        default_host = f"{sockname[0]}:{sockname[1]}" if sockname else "localhost"
        self.connections += 1
        try:
            if self.connections > MAX_HTTP_CONNECTIONS:
                with contextlib.suppress(Exception):
                    writer.write(simple_response(503, "Server is busy, try again shortly", extra=[("retry-after", "1")]))
                    await writer.drain()
                return
            while True:
                try:
                    req = await read_request_with_continue(reader, writer, self.limits, "http", default_host)
                except HttpError as exc:
                    writer.write(simple_response(exc.status, exc.message))
                    await writer.drain()
                    break
                if req is None:
                    break
                keep_alive = await self._dispatch(req, reader, writer)
                if not keep_alive:
                    break
        except (ConnectionError, asyncio.IncompleteReadError, OSError, asyncio.TimeoutError):
            pass
        finally:
            self.connections -= 1
            with contextlib.suppress(Exception):
                writer.close()

    async def _dispatch(self, req, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        """Serve one request; returns whether the connection stays open."""
        rid = uuid.uuid4().hex
        extra = [("hoshiko-request-id", rid),("hoshiko-trace-id",rid)]

        async def reply(status: int, text: str, more: list | None = None) -> bool:
            writer.write(simple_response(status, text, keep_alive=req.keep_alive, extra=extra + (more or [])))
            await writer.drain()
            return req.keep_alive

        dep = self.route(urlsplit(req.url).hostname)
        if dep is None:
            if not self.user_apps():
                return await reply(503, "No active deployment", [("retry-after", "1")])
            return await reply(404, "No application is routed for this host name")
        if dep.manifest.name in self.paused:
            self.metrics.record(dep.app_id, dep.version, 503, 0)
            return await reply(503, "Deployment activation in progress", [("retry-after", "1")])
        if self.admitted >= self.limits.max_admitted_http:
            self.metrics.record(dep.app_id, dep.version, 503, 0)
            event(log, "http admission rejected", logging.WARNING, request_id=rid, admitted=self.admitted)
            return await reply(503, "Server overloaded", [("retry-after", "1")])
        if is_websocket_upgrade(req):
            return await self._websocket(dep, req, rid, reader, writer)
        started = time.monotonic()
        metric_status = 502
        trace=self.observability.start(dep.manifest.name,dep.version,'http',req.method+' '+urlsplit(req.url).path,request_id=rid)
        self.admitted += 1
        dep.inflight += 1
        dep.drained.clear()
        try:
            meta, body = await dep.handle_http(
                rid, {"method": req.method, "url": req.url, "headers": req.headers,"_trace":trace}, req.body
            )
            outcome = meta.get("outcome")
            if outcome in ("worker_exit", "unavailable"):
                status = 502 if outcome == "worker_exit" else 503
                metric_status = status
                event(log, "http request failed", logging.ERROR, request_id=rid, outcome=outcome,
                      version=dep.version)
                return await reply(status, "HTTP worker unavailable")
            response = meta["response"]
            metric_status = response["status"]
            headers = [tuple(h) for h in response["headers"]] + extra
            head = req.method == "HEAD"
            if meta.get("stream"):
                keep_alive = await self._write_stream(dep, meta, response["status"], headers, req, writer)
            else:
                writer.write(encode_response(response["status"], headers, body, keep_alive=req.keep_alive,
                                             head=head))
                await writer.drain()
                keep_alive = req.keep_alive
            event(log, "http request", request_id=rid, version=dep.version, app=dep.manifest.name,
                  method=req.method, path=urlsplit(req.url).path, status=response["status"],
                  duration_ms=round((time.monotonic() - started) * 1000, 3))
            return keep_alive
        finally:
            self.observability.finish(trace,metric_status)
            self.metrics.record(dep.app_id, dep.version, metric_status, (time.monotonic() - started) * 1000)
            self.admitted -= 1
            dep.inflight -= 1
            if dep.inflight == 0:
                dep.drained.set()

    async def _write_stream(self, dep: Deployment, meta: dict, status: int, headers: list, req,
                            writer: asyncio.StreamWriter) -> bool:
        """Relay a streamed response with chunked transfer encoding."""
        stream: asyncio.Queue = meta["stream"]
        headers = [(k, v) for k, v in headers if k.lower() not in HOP_BY_HOP]
        head = req.method == "HEAD"
        if not head:
            headers.append(("transfer-encoding", "chunked"))
        writer.write(encode_head(status, headers, keep_alive=req.keep_alive))
        ok = True
        try:
            while True:
                kind, data = await stream.get()
                if kind == "chunk":
                    if data and not head:
                        writer.write(b"%x\r\n%s\r\n" % (len(data), data))
                        await writer.drain()
                    continue
                ok = kind == "end"
                break
        except (ConnectionError, OSError):
            meta["cancel"]()
            raise
        if not head:
            if not ok:
                # Abort without the terminating chunk so the client sees a truncated body.
                return False
            writer.write(b"0\r\n\r\n")
        await writer.drain()
        return req.keep_alive

    async def _websocket(self, dep: Deployment, req, rid: str, reader, writer) -> bool:
        """Accept a WebSocket upgrade if the application does, then relay frames both ways."""
        try:
            accept = websocket_accept_key(req)
        except ValueError as exc:
            writer.write(simple_response(400, str(exc), extra=[("hoshiko-request-id", rid)]))
            await writer.drain()
            return False
        session = await dep.open_websocket(rid, {"method": req.method, "url": req.url, "headers": req.headers})
        if session is None:
            writer.write(simple_response(503, "HTTP worker unavailable", extra=[("hoshiko-request-id", rid)]))
            await writer.drain()
            return False
        if not session.accepted:
            response = session.response or {"status": 403, "headers": []}
            headers = [tuple(h) for h in response["headers"]] + [("hoshiko-request-id", rid)]
            writer.write(encode_response(response["status"], headers, session.response_body, keep_alive=False))
            await writer.drain()
            return False
        headers = [("upgrade", "websocket"), ("connection", "Upgrade"), ("sec-websocket-accept", accept),
                   ("hoshiko-request-id", rid)]
        if session.subprotocol:
            headers.append(("sec-websocket-protocol", session.subprotocol))
        headers += [tuple(h) for h in session.extra_headers]
        writer.write(encode_head(101, headers, keep_alive=True))
        await writer.drain()
        event(log, "websocket opened", request_id=rid, app=dep.manifest.name, version=dep.version)
        await session.relay(reader, writer, self.limits.max_request_body)
        event(log, "websocket closed", request_id=rid, app=dep.manifest.name, code=session.close_code)
        return False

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
            req, body = frame
            if req.get("op") == "tail":
                await self._tail(req, reader, writer)
                return

            def progress(msg: str) -> None:
                proto.write_frame(writer, {"t": "progress", "msg": msg})

            try:
                result = await self._mgmt_op(req, progress, body)
                proto.write_frame(writer, {"t": "reply", "ok": True, "result": result})
            except MANAGEMENT_ERRORS as exc:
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

    async def _tail(self, req: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Stream log entries to `hoshiko tail` until it disconnects."""
        app = self._require_active(req["app"]).manifest.name if req.get("app") else None
        queue = log_subscribe()
        proto.write_frame(writer, {"t": "reply", "ok": True, "result": {"tailing": True}})
        await writer.drain()
        closed = asyncio.create_task(reader.read())
        try:
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({getter, closed}, return_when=asyncio.FIRST_COMPLETED)
                if closed in done:
                    getter.cancel()
                    return
                entry = getter.result()
                if app is not None and entry.get("app", app) != app:
                    continue
                proto.write_frame(writer, {"t": "log", "entry": entry})
                await writer.drain()
        finally:
            closed.cancel()
            log_unsubscribe(queue)

    async def _mgmt_op(self, req: dict, progress, body: bytes = b"") -> dict:
        op = req.get("op")
        principal=req.get("_principal")
        self.access.authorize(principal,op,req,self)
        if op=='developer_manage':
            from ._devtools_api import DeveloperAPI
            return await DeveloperAPI(self).call(req)
        if op=='release_manage':
            from ._release_api import ReleaseAPI
            return await ReleaseAPI(self).call(req)
        if op in ('catalog_manage','resource_explore'):
            from ._resource_api import ResourceAPI
            return await ResourceAPI(self).call(op,req)
        if op == "access_manage":
            if req.get("action","get")=="set": self.access.set(req.get("principal"),req.get("policy"))
            return {"policy":self.access.get(req.get("principal","user:unknown"))}
        if op in ("resource_manage", "queue_manage", "playground_request", "rpc_manage", "cache_manage", "preview_manage", "workflow_manage"):
            from ._platform import PlatformAPI
            return await PlatformAPI(self).call(op, req)
        if op and op.startswith(("workspace_", "job_")) or op in ("logs_since", "upload_ticket", "configuration_get", "configuration_deploy", "metrics_get"):
            return await self._console_op(op, req, body)
        if op == "health":
            return {"live": True, "ready": self.is_ready()}
        if op == "status":
            visible={name:d for name,d in self.user_apps().items() if self.access.allowed(principal,name,"read")}
            apps = [d.describe() for d in visible.values()]
            return {
                "ready": self.is_ready(),
                "url": self.url,
                "base_domain": self.opts.base_domain,
                "is_admin": self.access.allowed(principal,"*","admin"),
                "capabilities": {name:[c for c in ("read","deploy","settings","secrets","storage","queues","invoke","preview","workflow") if self.access.allowed(principal,name,c)] for name in visible},
                "target": target_name(),
                "active": apps[0] if len(apps) == 1 else None,
                "apps": apps,
                "deployments": [
                    dict(d, app=name) for app_id, name in self.control.applications()
                    if name in visible for d in self.control.deployments(app_id)
                ],
                "queues": {q:n for q,n in (await asyncio.to_thread(self.resources.queue_depths)).items() if any(q in d.manifest.queue_consumers or q in d.manifest.queue_producers.values() or any(spec.dead_letter_queue==q for spec in d.manifest.queue_consumers.values()) for d in visible.values())},
            }
        if op == "deploy":
            if self.dev:
                raise ManagementError("`hoshiko dev` serves the local project; use `hoshiko serve` for deployments")
            return await self.deploy(Path(req["project"]), req, progress)
        if op in ("backup_object", "restore_object"):
            return await self._object_maintenance(op, req)
        if op in ("backup_database", "restore_database"):
            return await self._database_maintenance(op, req)
        if op == "trigger_scheduled":
            dep = self._require_active(req.get("app"))
            cron = req.get("cron") or (dep.manifest.crons[0] if dep.manifest.crons else "* * * * *")
            parse_cron(cron)
            result = await self.fire_scheduled(dep, cron, int(time.time() * 1000))
            if result["outcome"] != "ok":
                raise ManagementError(result.get("error") or "the scheduled handler failed")
            return {"app": dep.manifest.name, "cron": cron}
        if op == "db_execute":
            return await self._db_execute(req)
        if op in ("secret_put", "secret_delete", "secret_list"):
            return await self._secret_op(op, req)
        if op == "rollback":
            return await self.rollback(req.get("app"), req.get("version"), progress,principal=principal)
        if op == "console_setup_issue":
            if self.admin is None:
                raise ManagementError("enable the admin server with `hoshiko serve --admin` first")
            if not self.console_ready:
                raise ManagementError(self.console_problem or "the dashboard is still starting; try again shortly")
            result = await self._db_execute({"app": CONSOLE_APP, "database": "DB",
                                             "sql": "SELECT id FROM users LIMIT 1"})
            if result["results"][0]["rows"]:
                raise ManagementError("the dashboard already has an account; use a team invite")
            code = secrets.token_urlsafe(32)
            self.console_setup = hashlib.sha256(code.encode()).digest(), time.monotonic() + 15 * 60
            return {"code": code}
        if op == "console_setup_check":
            pending = self.console_setup
            code = req.get("code")
            valid = (pending is not None and time.monotonic() < pending[1]
                     and isinstance(code, str) and len(code) <= 64 and code.isascii()
                     and secrets.compare_digest(pending[0], hashlib.sha256(code.encode()).digest()))
            return {"valid": valid}
        if op == "token_create":
            from ._admin import new_token

            name = req.get("name") or ""
            if not TOKEN_NAME.match(name):
                raise ManagementError("token names are 1-64 letters, digits, '.', '_' or '-'")
            member = principal if isinstance(principal, str) and principal.startswith("user:") else None
            if member is not None:
                if not name.startswith("u" + member.split(":", 1)[1] + "."):
                    raise ManagementError("permission denied: members can only create tokens named u<id>.*")
                if req.get("policy") is None:
                    raise ManagementError("a token policy is required")
                self.access.validate("token:" + name, req["policy"])
                if not _policy_within(req["policy"], self.access.get(member)):
                    raise ManagementError("permission denied: token capabilities exceed your access")
            elif req.get("policy") is not None:
                self.access.validate("token:"+name,req["policy"])
            token, token_id, digest = new_token()
            self.control.create_token(name, token_id, digest)
            if req.get("policy") is not None: self.access.set("token:"+name,req["policy"])
            event(log, "admin token created", name=name)
            return {"name": name, "token": token}
        if op == "token_list":
            tokens=self.control.tokens()
            if principal and principal.startswith("user:"):
                tokens=[t for t in tokens if t['name'].startswith('u'+principal.split(':')[1]+'.')]
            return {"tokens": [dict(t,policy=self.access.get('token:'+t['name'])) for t in tokens]}
        if op == "token_revoke":
            name = req.get("name") or ""
            if isinstance(principal, str) and principal.startswith("user:") and not name.startswith("u" + principal.split(":", 1)[1] + "."):
                raise ManagementError("permission denied: members can only revoke their own tokens")
            if not self.control.revoke_token(name):
                raise ManagementError(f"there is no token named {name!r}")
            self.access.remove("token:" + name)
            self.catalog.remove_principal("token:" + name)
            event(log, "admin token revoked", name=name)
            return {"revoked": name}
        raise ManagementError(f"unknown operation {op!r}")

    # ------------------------------------------------------------ dashboard operations

    def _workspace(self, app) -> "Workspace":
        from ._workspace import Workspace

        if not isinstance(app, str) or app not in self.user_apps():
            raise ManagementError(f"application {app!r} is not active")
        dep = self.apps[app]
        ws = Workspace(self.data.root / "workspaces" / dep.app_id)
        if not ws.exists:
            ws.reset(dep.source_dir, dep.version)
        return ws

    async def _console_op(self, op: str, req: dict, body: bytes) -> dict:
        from ._workspace import WorkspaceError

        app = req.get("app")
        if op == "metrics_get":
            dep = self._require_active(app)
            if dep.manifest.name == CONSOLE_APP:
                raise ManagementError("metrics are available for user applications")
            return await self.metrics.snapshot(dep.app_id, req.get("window", "24h"), req.get("version"))
        if op in ("configuration_get", "configuration_deploy"):
            from ._configuration import manifest_toml, validate_configuration
            from ._manifest import manifest_path
            from ._workspace import Workspace
            dep = self._require_active(app)
            if dep.manifest.name == CONSOLE_APP:
                raise ManagementError("the dashboard's own configuration is managed by Hoshiko")
            if op == "configuration_get":
                return {"version": dep.version, "configuration": dep.manifest.to_dict(),
                        "toml": manifest_toml(dep.manifest)}
            if self.dev:
                raise ManagementError("Settings deployment requires `hoshiko serve`; dev uses your local project.")
            if type(req.get("version")) is not int or req["version"] != dep.version:
                raise ManagementError("This application changed while settings were open. Reload settings and try again.")
            try:
                manifest = validate_configuration(req.get("configuration"), dep.manifest.name)
                self.validate_resources(manifest,dep.app_id,req.get("_principal"))
                if (set(manifest.vars) | manifest.binding_names()) & set(self.control.secrets(dep.app_id)):
                    raise ManifestError("A variable or binding cannot share a name with a stored secret. Remove or rename it first.")
                if not manifest.routes:
                    default_host(manifest.name, self.opts.base_domain)
            except (ManifestError, ValueError) as exc:
                raise ManagementError(str(exc)) from None
            work = self.data.root / "uploads" / ("settings-" + uuid.uuid4().hex)
            work.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            original = manifest_path(dep.source_dir).read_text()
            content = manifest_toml(manifest)

            async def deploy_configuration(progress):
                await asyncio.to_thread(copy_source, dep.source_dir, work)
                target = manifest_path(work)
                target.chmod(0o600)
                target.write_text(content, encoding="utf-8")
                return await self.deploy(work, {"_expected_version": req["version"],"_principal":req.get("_principal"),"_settings_deploy":True}, progress)

            def done(job):
                try:
                    # Keep pending code edits, while bringing an unchanged editor manifest forward.
                    ws = Workspace(self.data.root / "workspaces" / dep.app_id)
                    if job.ok and ws.exists and ws.base_version == dep.version:
                        path = manifest_path(ws.src)
                        if path.read_text() == original:
                            ws.write(path.name, content)
                            ws.set_base(job.result["version"])
                finally:
                    from ._admin import _remove_tree
                    _remove_tree(work)

            job = self.jobs.start("configuration", deploy_configuration, done)
            job.app=app
            event(log, "settings deploy job started", app=app, job=job.id, by=req.get("by"))
            return {"job": job.id}
        try:
            if op == "workspace_info":
                ws = await asyncio.to_thread(self._workspace, app)
                return {"app": app, "base_version": ws.base_version, "active_version": self.apps[app].version,
                        "files": await asyncio.to_thread(ws.files)}
            if op == "workspace_read":
                ws = await asyncio.to_thread(self._workspace, app)
                return {"path": req.get("path"), "content": await asyncio.to_thread(ws.read, req.get("path"))}
            if op == "workspace_write":
                ws = await asyncio.to_thread(self._workspace, app)
                await asyncio.to_thread(ws.write, req.get("path"), req.get("content"))
                return {"saved": req.get("path")}
            if op == "workspace_delete":
                ws = await asyncio.to_thread(self._workspace, app)
                await asyncio.to_thread(ws.delete, req.get("path"))
                return {"deleted": req.get("path")}
            if op == "workspace_reset":
                ws = await asyncio.to_thread(self._workspace, app)
                dep = self.apps[app]
                await asyncio.to_thread(ws.reset, dep.source_dir, dep.version)
                return {"base_version": dep.version}
        except WorkspaceError as exc:
            raise ManagementError(str(exc)) from None
        if op == "upload_ticket":
            ticket = secrets.token_urlsafe(32)
            now = time.monotonic()
            self.upload_tickets = {t: v for t, v in self.upload_tickets.items() if v[0] > now}
            self.upload_tickets[ticket] = (now + 300, req.get("by"), req.get("index_url") or None, req.get("_principal"))
            return {"url": f"/upload/{ticket}"}
        if op == "logs_since":
            return self.log_ring.since(int(req.get("after") or 0), req.get("app") or None, strict_app=not self.access.allowed(req.get("_principal"),"*","admin"))
        if op == "job_poll":
            job = self.jobs.get(req.get("id") or "")
            if job is None:
                raise ManagementError("no such job (jobs are kept for an hour)")
            return job.view(int(req.get("after") or 0))
        if op == "job_deploy":
            if self.dev:
                raise ManagementError("`hoshiko dev` serves the local project; use `hoshiko serve` for deployments")
            opts = {"index_url": req.get("index_url") or None, "_principal":req.get("_principal")}
            if req.get("source") == "workspace":
                ws = await asyncio.to_thread(self._workspace, app)

                def done(job):
                    if job.ok and job.result["name"] == app:
                        ws.set_base(job.result["version"])

                job = self.jobs.start("deploy", lambda progress: self.deploy(ws.src, opts, progress), done)
            else:
                from ._admin import AdminError, _remove_tree, extract_project

                work = self.data.root / "uploads" / uuid.uuid4().hex
                try:
                    project = await asyncio.to_thread(extract_project, body, work)
                except AdminError as exc:
                    await asyncio.to_thread(_remove_tree, work)
                    raise ManagementError(exc.message) from None
                job = self.jobs.start("deploy", lambda progress: self.deploy(project, opts, progress),
                                      lambda job: _remove_tree(work))
            job.app=app
            event(log, "deploy job started", job=job.id, source=req.get("source") or "upload",
                  by=req.get("by"))
            return {"job": job.id}
        raise ManagementError(f"unknown operation {op!r}")

    async def rollback(self, app: str | None, version, progress, *, principal=None) -> dict:
        """Re-activate an earlier built version of an application."""
        if self.dev:
            raise ManagementError("`hoshiko dev` has no versions to roll back to")
        async with self.deploy_lock:
            current = self._require_active(app)
            if current.manifest.name == CONSOLE_APP:
                raise ManagementError("the dashboard is versioned with Hoshiko; roll back the Hoshiko installation")
            history = {d["version"]: d for d in self.control.deployments(current.app_id)}
            if version is None:
                earlier = [v for v, d in history.items()
                           if v < current.version and d["kind"] == "build" and d["status"] == "ready"]
                if not earlier:
                    raise ManagementError(f"{current.manifest.name} has no earlier version to roll back to")
                version = max(earlier)
            if isinstance(version, bool) or not isinstance(version, int):
                raise ManagementError("version must be a number")
            info = history.get(version)
            if info is None:
                raise ManagementError(f"{current.manifest.name} has no version {version}")
            if version == current.version:
                raise ManagementError(f"version {version} is already active")
            if info["kind"] != "build" or info["status"] != "ready":
                raise ManagementError(f"version {version} is {info['status']} and cannot be activated")
            if not (self.data.deployment_dir(current.app_id, version) / "deployment.json").exists():
                raise ManagementError(f"the files of version {version} are gone")
            progress(f"rolling {current.manifest.name} back from version {current.version} to {version}")
            cand = self._load_deployment({"app_id": current.app_id, "version": version, "kind": "build"})
            self.validate_resources(cand.manifest,cand.app_id,principal)
            await self.activate(cand, progress)
            return {"app": current.manifest.name, "version": version, "previous": current.version}

    def _require_active(self, app: str | None) -> Deployment:
        if app:
            for dep in self.apps.values():
                if app in (dep.manifest.name, dep.app_id):
                    return dep
            raise ManagementError(f"application {app!r} is not active in this data directory")
        apps = self.user_apps()
        if not apps:
            raise ManagementError("there is no active deployment")
        if len(apps) > 1:
            raise ManagementError(f"several applications are active ({', '.join(sorted(apps))}); pass --app")
        return next(iter(apps.values()))

    async def _db_execute(self, req: dict) -> dict:
        dep = self._require_active(req.get("app"))
        ref = req["database"]
        spec = dep.manifest.databases.get(ref) or next(
            (s for s in dep.manifest.databases.values() if s.database_id == ref), None)
        if spec is None:
            raise ManagementError(f"{dep.manifest.name} has no database binding or ID {ref!r}")
        try:
            parts = split_statements(req["sql"])
        except MigrationError as exc:
            raise ManagementError(str(exc)) from None
        if not parts:
            raise ManagementError("no SQL statements to run")
        location=self.resource_location(dep,'database',spec.database_id)
        meta, _ = await self.dbservice.call({
            "t": "query", "app_id": location['storage_app'], "database_id": location['storage_key'], "op": "batch",
            "read_only":not self.catalog.allowed(location['id'],'app:'+dep.manifest.name,'write'),
            "statements": [{"sql": p, "params": []} for p in parts],
        })
        if meta.get("outcome") != "committed":
            raise ManagementError(meta.get("error") or meta.get("outcome"))
        event(log, "d1 execute", app=dep.manifest.name, database=spec.database_id, statements=len(parts))
        return {"database_id": spec.database_id, "results": meta["result"]["results"]}

    async def _secret_op(self, op: str, req: dict) -> dict:
        name = req.get("app")
        if name is not None and (not isinstance(name, str) or not APP_NAME.fullmatch(name)):
            raise ManagementError("application names are lowercase letters, digits and hyphens")
        if not name:
            dep = self._require_active(None)
            app_name, app_id = dep.manifest.name, dep.app_id
        elif name in self.apps:
            dep = self.apps[name]
            app_name, app_id = name, dep.app_id
        else:
            dep, app_name = None, name
            if op == "secret_list":
                app_id = self.control.find_application(app_name)
                if app_id is None:
                    return {"app": app_name, "secrets": []}
            else:
                app_id = self.control.application_id(app_name)
        if op == "secret_list":
            return {"app": app_name, "secrets": sorted(self.control.secrets(app_id))}
        secret = req.get("name") or ""
        if not SECRET_NAME.match(secret):
            raise ManagementError("secret names are letters, digits and underscores, not starting with a digit")
        async with self.deploy_lock:
            dep = self.apps.get(app_name)
            if op == "secret_put" and dep is not None and (secret in dep.manifest.binding_names() or secret in dep.manifest.vars):
                raise ManagementError(f"{secret!r} is already a binding or variable of {app_name}")
            if op == "secret_put":
                value = req.get("value")
                if not isinstance(value, str) or len(value.encode()) > 5 * 1024:
                    raise ManagementError("secret values are text of at most 5 KiB")
                self.control.put_secret(app_id, secret, value)
                changed = True
            else:
                changed = self.control.delete_secret(app_id, secret)
                if not changed:
                    raise ManagementError(f"{app_name} has no secret {secret!r}")
            event(log, f"secret {'stored' if op == 'secret_put' else 'deleted'}", app=app_name, secret=secret)
            if changed and dep is not None:
                progress_note = "restarting the application so the change takes effect"
                event(log, progress_note, app=app_name)
                await self._reload_secrets(app_name)
        return {"app": app_name, "name": secret, "reloaded": dep is not None}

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
        location=self.resource_location(dep,"database",database_id,"read" if op=="backup_database" else "write")
        storage_app=location["storage_app"];database_id=location["storage_key"]
        path = self.data.database_db(storage_app, database_digest(storage_app, database_id))
        if op == "backup_database":
            dest = Path(req["dest"]).resolve()
            if dest.exists() and not req.get("overwrite"):
                raise ManagementError(f"{dest} exists; pass --force to overwrite it")
            await self.dbservice.control({"t": "backup", "app_id": storage_app, "database_id": database_id,
                                          "dest": str(dest)})
            return {"dest": str(dest), "database_id": database_id}
        if path.exists() and not req.get("overwrite"):
            raise ManagementError("the database already has state; confirm with --yes to overwrite it")
        result = await self.dbservice.control({
            "t": "restore", "app_id": storage_app, "database_id": database_id,
            "src": str(Path(req["src"]).resolve()), "migrations": [m.to_wire() for m in migs],
        })
        return {"restored": True, "database_id": database_id, "migrations_applied": result.get("applied", [])}


# --------------------------------------------------------------------------
# Helpers

TOKEN_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
APP_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
MAX_HTTP_CONNECTIONS = 1024


def _policy_within(policy: dict, own: dict) -> bool:
    for app, capabilities in policy.items():
        allowed = set(own.get("*", [])) | set(own.get(app, []))
        if "*" not in allowed and not set(capabilities) <= allowed:
            return False
    return True
MANAGEMENT_ERRORS = (ManagementError, ActivationError, BuildError, ManifestError, MigrationError,
                     ChildStartError, StorageError, ValueError, OSError, sqlite3.Error)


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


def _error_field(result: dict) -> dict:
    return {"error": result["error"]} if result.get("error") else {}


def read_dev_vars(path: Path) -> dict[str, str]:
    """Parse a ``.dev.vars`` file: ``NAME=value`` lines, ``#`` comments, optional quotes."""
    values: dict[str, str] = {}
    try:
        text = path.read_text()
    except FileNotFoundError:
        return values
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not sep or not SECRET_NAME.match(name):
            raise ManifestError(f"{path}:{number}: expected NAME=value")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            quote, value = value[0], value[1:-1]
            if quote == '"':
                value = value.replace("\\n", "\n").replace('\\"', '"')
        values[name] = value
    return values


def _snapshot(project: Path, data_root: Path) -> dict[str, tuple[int, int]]:
    """File modification times under a dev project, for hot reload."""
    snap: dict[str, tuple[int, int]] = {}
    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS
                   and Path(root, d).resolve() != data_root]
        for name in files:
            if name.endswith((".pyc", ".pyo", ".swp", "~")) or name.startswith(".#"):
                continue
            path = os.path.join(root, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            snap[path] = (st.st_mtime_ns, st.st_size)
    return snap


def run_supervisor(opts: ServeOptions) -> int:
    configure_logging(f"supervisor[{os.getpid()}]", tail=True)
    sup = Supervisor(opts)
    try:
        asyncio.run(sup.run())
    except (StorageError, ManifestError, MigrationError, ChildStartError, ActivationError, BuildError,
            ManagementError) as exc:
        print(f"hoshiko: {exc}", file=sys.stderr)
        return 1
    return 0
