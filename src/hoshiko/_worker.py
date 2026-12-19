"""HTTP worker process: runs the async entry point with warm imports."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import itertools
import logging
import os
import socket
import sys
import traceback

from . import _protocol as proto
from ._asgi import AsgiAdapter
from ._bindings import Database, Env, KVNamespace, ObjectNamespace, Queue, R2Bucket, RateLimiter, Service, decode_message
from ._events import ExecutionContext, MessageBatch, ScheduledEvent, call_handler
from ._env import set_env
from ._child import ignore_interrupts, import_target, load_fds, prepare_source, read_config, setup_logging, watch_liveness
from ._limits import Limits
from ._log import event
from ._sdk import DeliveryError, Request, Response, WebSocketResponse
from ._websocket import WebSocket

STREAM_CHUNK = 256 * 1024

log: logging.Logger


class Worker:
    def __init__(self, config: dict):
        self.cfg = config
        self.limits = Limits.from_dict(config["limits"])
        self.writer: asyncio.StreamWriter | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.ids = itertools.count(1)
        self.current_request_id: dict[int, str] = {}
        self.tasks: set[asyncio.Task] = set()
        self.http_tasks: dict[str, asyncio.Task] = {}
        self.sockets: dict[str, WebSocket] = {}
        manifest = config["manifest"]
        bindings = {}
        for binding, spec in manifest["durable_objects"].items():
            bindings[binding] = ObjectNamespace(binding, spec["namespace_id"], self, self.limits.max_object_name_bytes)
        for binding, spec in manifest.get("databases", {}).items():
            bindings[binding] = Database(binding, spec["database_id"], self)
        for spec in manifest.get("kv_namespaces", []):
            bindings[spec["binding"]] = KVNamespace(spec["binding"], self)
        for spec in manifest.get("r2_buckets", []):
            bindings[spec["binding"]] = R2Bucket(spec["binding"], self)
        for spec in manifest.get("queues", {}).get("producers", []):
            bindings[spec["binding"]] = Queue(spec["binding"], self)
        for spec in manifest.get("services", []):
            bindings[spec["binding"]] = Service(spec["binding"], spec["service"], self)
        for spec in manifest.get("ratelimits", []):
            bindings[spec["binding"]] = RateLimiter(spec["binding"], self)
        from ._workflows import WorkflowBinding
        for binding in manifest.get("workflows",{}): bindings[binding]=WorkflowBinding(binding,self)
        from ._cache import CacheStorage
        from ._assets import AssetBinding
        bindings["caches"] = CacheStorage(self)
        self.assets = AssetBinding(config["source_dir"],manifest["assets"],self.limits.max_response_body) if manifest.get("assets") else None
        self.assets_first = not manifest.get("assets",{}).get("worker_first",False)
        if self.assets and manifest["assets"].get("binding"):
            bindings[manifest["assets"]["binding"]] = self.assets
        bindings.update(manifest.get("vars", {}))
        bindings.update(config.get("secrets", {}))
        self.env = Env(bindings)
        self.ctx = ExecutionContext(self.tasks)
        self.scheduled_handler = None
        self.queue_handlers: dict = {}
        set_env(self.env)
        self.entry = None
        self.asgi: AsgiAdapter | None = None

    def load(self) -> None:
        manifest = self.cfg["manifest"]
        entry = import_target(manifest["entrypoint"])
        if manifest.get("interface", "fetch") == "asgi":
            self.asgi = AsgiAdapter(entry, self.env, self.limits.max_response_body)
        elif not inspect.iscoroutinefunction(entry):
            raise TypeError(
                f"{manifest['entrypoint']} must be an async function fetch(request, env); "
                f"set interface = \"asgi\" in hoshi.toml for an ASGI application"
            )
        self.entry = entry
        module = entrypoint_module = manifest["entrypoint"].split(":", 1)[0]
        triggers = manifest.get("triggers", {})
        if triggers.get("crons"):
            self.scheduled_handler = self._handler(triggers.get("handler"), entrypoint_module, "scheduled",
                                                   "[triggers] crons")
        for consumer in manifest.get("queues", {}).get("consumers", []):
            self.queue_handlers[consumer["queue"]] = self._handler(
                consumer.get("handler"), module, "queue", f"the consumer of queue {consumer['queue']!r}")
        from ._workflows import Workflow
        for spec in manifest.get("workflows",{}).values():
            cls=import_target(spec['class'])
            if not isinstance(cls,type) or not issubclass(cls,Workflow): raise TypeError('workflow classes must extend hoshiko.Workflow')
        # Import object classes too, so import errors surface before activation.
        for spec in self.cfg["manifest"]["durable_objects"].values():
            import_target(spec["class"])

    @staticmethod
    def _handler(target: str | None, module: str, default: str, what: str):
        if target:
            return import_target(target)
        fn = getattr(sys.modules[module], default, None)
        if fn is None or not callable(fn):
            raise TypeError(f"{what} needs a {default}() handler in {module} (or set the handler in hoshi.toml)")
        return fn

    # ------------------------------------------------------------ transport

    def _request_id(self) -> str | None:
        task = asyncio.current_task()
        return getattr(task, "hoshiko_request_id", None)

    async def _call(self, header: dict, body: bytes = b"") -> tuple[dict, bytes]:
        call_id = f"c{next(self.ids)}"
        header["id"] = call_id
        from ._trace_context import TRACE,REQUEST
        header["request_id"] = self._request_id() or REQUEST.get()
        header["trace"] = TRACE.get()
        fut = asyncio.get_running_loop().create_future()
        self.pending[call_id] = fut
        try:
            proto.write_frame(self.writer, header, body)
            await self.writer.drain()
            return await fut
        finally:
            self.pending.pop(call_id, None)

    async def call_object(self, binding: str, name: str, request: Request) -> tuple[dict, bytes]:
        if len(request.body) > self.limits.max_request_body:
            return {"outcome": "rejected", "error": "request body exceeds the configured limit"}, b""
        return await self._call(
            {"t": "object_call", "binding": binding, "name": name, "request": proto.request_to_wire(request)},
            request.body,
        )

    async def call_database(self, binding: str, op: str, statements: list[dict]) -> tuple[dict, bytes]:
        return await self._call({"t": "db_call", "binding": binding, "op": op, "statements": statements})

    async def call_resource(self, kind: str, binding: str, op: str, args: dict, body: bytes) -> tuple[dict, bytes]:
        return await self._call({"t": "res_call", "kind": kind, "binding": binding, "op": op, "args": args}, body)

    async def call_service(self, binding: str, request: Request) -> tuple[dict, bytes]:
        if len(request.body) > self.limits.max_request_body:
            return {"outcome": "error", "error": "request body exceeds the configured limit"}, b""
        return await self._call({"t": "service_call", "binding": binding, "request": proto.request_to_wire(request)},
                                request.body)

    # ------------------------------------------------------------ scheduled and queue events

    async def handle_task(self, h: dict, body: bytes) -> None:
        task = asyncio.current_task()
        task.hoshiko_request_id = h.get("request_id")
        from ._trace_context import TRACE,APP,REQUEST,VERSION
        TRACE.set(h.get("trace"));APP.set(self.cfg["manifest"]["name"]);REQUEST.set(h.get("request_id"));VERSION.set(self.cfg.get("version"))
        result: dict = {"t": "task_result", "id": h["id"], "outcome": "ok"}
        try:
            if h["kind"] == "scheduled":
                if self.scheduled_handler is None:
                    raise TypeError("this deployment has no scheduled() handler")
                await call_handler(self.scheduled_handler, ScheduledEvent(h["cron"], h["scheduled_time"]),
                                   self.env, self.ctx)
            elif h["kind"] == "workflow":
                from ._workflows import execute_workflow
                await execute_workflow(self,h)
            elif h["kind"] == "queue":
                handler = self.queue_handlers.get(h["queue"])
                if handler is None:
                    raise TypeError(f"no consumer for queue {h['queue']!r}")
                messages, offset = [], 0
                for m in h["messages"]:
                    messages.append(dict(m, body=body[offset:offset + m["size"]]))
                    offset += m["size"]
                batch = MessageBatch(h["queue"], messages, decode_message)
                try:
                    await call_handler(handler, batch, self.env, self.ctx)
                except Exception:
                    # Messages not explicitly acknowledged are retried.
                    for m in batch.messages:
                        batch._decide(m.id, -1.0)
                    raise
                finally:
                    result["decisions"] = {m.id: batch.decisions.get(m.id) for m in batch.messages}
            else:
                raise TypeError(f"unknown task {h['kind']!r}")
        except Exception as exc:  # noqa: BLE001
            event(log, f"{h['kind']} handler failed", logging.ERROR, request_id=h.get("request_id"),
                  traceback=traceback.format_exc())
            result.update(outcome="error", error=f"{type(exc).__name__}: {exc}")
        proto.write_frame(self.writer, result)
        await self.writer.drain()

    # ------------------------------------------------------------ requests

    async def _respond(self, h: dict, request: Request) -> Response:
        if self.assets and self.assets_first and request.method in ("GET","HEAD"):
            asset=await self.assets.fetch(request)
            if asset.status!=404: return asset
        if self.asgi is not None:
            response=await self.asgi(request, self.env, h["request_id"])
        else:
            response=await self.entry(request, self.env)
        if self.assets and not self.assets_first and response.status==404:
            return await self.assets.fetch(request)
        return response

    async def _send(self, header: dict, body: bytes = b"") -> None:
        proto.write_frame(self.writer, header, body)
        await self.writer.drain()

    async def handle_http(self, h: dict, body: bytes) -> None:
        task = asyncio.current_task()
        task.hoshiko_request_id = h["request_id"]
        from ._trace_context import TRACE,APP,REQUEST,VERSION
        TRACE.set(h.get("trace"));APP.set(self.cfg["manifest"]["name"]);REQUEST.set(h.get("request_id"));VERSION.set(self.cfg.get("version"))
        try:
            request = proto.request_from_wire(h["request"], body)
            response = await self._respond(h, request)
            if isinstance(response, WebSocketResponse):
                raise TypeError("hoshiko.websocket() can only answer a WebSocket upgrade request")
            if not isinstance(response, Response):
                raise TypeError(f"entry point must return a hoshiko.Response, not {type(response).__name__}")
            if len(response.body) > self.limits.max_response_body:
                raise ValueError("response body exceeds the configured limit")
            outcome = "ok"
        except DeliveryError as exc:
            event(log, "unhandled delivery error", logging.WARNING, request_id=h["request_id"],
                  outcome=exc.outcome, error=str(exc))
            response = Response.text(f"{type(exc).__name__}: {exc}\n", status=exc.http_status,
                                     headers={"hoshiko-outcome": exc.outcome})
            if exc.http_status == 503:
                response.headers.add("retry-after", "1")
            outcome = exc.outcome
        except Exception:
            event(log, "unhandled exception in entry point", logging.ERROR, request_id=h["request_id"],
                  traceback=traceback.format_exc())
            response = Response.text("Internal Server Error\n", status=500)
            outcome = "error"
        if response.body_stream is not None:
            await self._stream(h, response)
            return
        proto.write_frame(
            self.writer,
            {"t": "http_response", "id": h["id"], "outcome": outcome, "response": proto.response_to_wire(response)},
            response.body,
        )
        await self.writer.drain()

    async def _stream(self, h: dict, response: Response) -> None:
        await self._send({"t": "http_response", "id": h["id"], "outcome": "ok", "stream": True,
                          "response": proto.response_to_wire(response)})
        ok = False
        try:
            chunks = response.body_stream
            if hasattr(chunks, "__aiter__"):
                async for chunk in chunks:
                    await self._chunk(h["id"], chunk)
            else:
                for chunk in chunks:
                    await self._chunk(h["id"], chunk)
            ok = True
        except asyncio.CancelledError:
            return  # the client went away
        except Exception:
            event(log, "streamed response failed", logging.ERROR, request_id=h["request_id"],
                  traceback=traceback.format_exc())
        finally:
            close = getattr(response.body_stream, "aclose", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    await close()
        await self._send({"t": "http_end", "id": h["id"], "ok": ok})

    async def _chunk(self, call_id: str, chunk) -> None:
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        elif not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError(f"streamed chunks must be bytes or str, not {type(chunk).__name__}")
        chunk = bytes(chunk)
        for i in range(0, len(chunk), STREAM_CHUNK):
            await self._send({"t": "http_chunk", "id": call_id}, chunk[i:i + STREAM_CHUNK])

    # ------------------------------------------------------------ WebSockets

    async def handle_ws(self, h: dict) -> None:
        task = asyncio.current_task()
        task.hoshiko_request_id = h["request_id"]
        from ._trace_context import TRACE,APP,REQUEST,VERSION
        TRACE.set(h.get("trace"));APP.set(self.cfg["manifest"]["name"]);REQUEST.set(h.get("request_id"));VERSION.set(self.cfg.get("version"))
        call_id = h["id"]
        request = proto.request_from_wire(h["request"], b"")

        async def send(header: dict, body: bytes) -> None:
            await self._send(dict(header, id=call_id), body)

        ws = WebSocket(request, send)
        self.sockets[call_id] = ws
        try:
            if self.asgi is not None:
                await self.asgi.websocket(request, self.env, h["request_id"], ws, send)
                return
            try:
                response = await self._respond(h, request)
                if not isinstance(response, Response):
                    raise TypeError(f"entry point must return a hoshiko.Response, not {type(response).__name__}")
            except Exception:
                event(log, "unhandled exception in entry point", logging.ERROR, request_id=h["request_id"],
                      traceback=traceback.format_exc())
                response = Response.text("Internal Server Error\n", status=500)
            if not isinstance(response, WebSocketResponse):
                await send({"t": "ws_reject", "response": proto.response_to_wire(response)}, response.body)
                return
            await send({"t": "ws_accept", "protocol": response.protocol,
                        "headers": list(response.headers.items())}, b"")
            try:
                await response.handler(ws)
            except Exception:
                event(log, "websocket handler failed", logging.ERROR, request_id=h["request_id"],
                      traceback=traceback.format_exc())
                with contextlib.suppress(Exception):
                    await ws.close(1011, "internal error")
            if not ws.closed:
                await ws.close(1000)
        finally:
            self.sockets.pop(call_id, None)

    def on_ws_frame(self, h: dict, body: bytes) -> None:
        ws = self.sockets.get(h["id"])
        if ws is None:
            return
        if h["t"] == "ws_msg":
            ws._deliver(bool(h.get("text")), body)
        else:
            ws._disconnected(int(h.get("code") or 1005), h.get("reason") or "")

    def _start(self, coro, call_id: str | None = None) -> None:
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        if call_id is not None:
            self.http_tasks[call_id] = t
            t.add_done_callback(lambda _: self.http_tasks.pop(call_id, None))

    async def run(self, sock: socket.socket) -> None:
        reader, self.writer = await asyncio.open_connection(sock=sock, limit=proto.MAX_HEADER)
        if self.asgi is not None:
            # Start-up runs before the worker reports ready, so a failing app
            # fails activation and the previous deployment keeps serving.
            try:
                await self.asgi.startup()
            except BaseException as exc:  # noqa: BLE001
                proto.write_frame(self.writer, {"t": "ready", "ok": False,
                                                "error": "".join(traceback.format_exception(exc))})
                await self.writer.drain()
                return
        proto.write_frame(self.writer, {"t": "ready", "ok": True, "pid": os.getpid()})
        await self.writer.drain()
        while True:
            frame = await proto.read_frame(reader)
            if frame is None:
                break
            header, body = frame
            kind = header["t"]
            if kind == "http":
                self._start(self.handle_http(header, body), header["id"])
            elif kind == "task":
                self._start(self.handle_task(header, body))
            elif kind == "ws_connect":
                self._start(self.handle_ws(header))
            elif kind in ("ws_msg", "ws_closed"):
                self.on_ws_frame(header, body)
            elif kind == "http_cancel":
                t = self.http_tasks.get(header["id"])
                if t is not None:
                    t.cancel()
            elif kind == "call_result":
                fut = self.pending.get(header["id"])
                if fut is not None and not fut.done():
                    fut.set_result((header, body))
            elif kind == "shutdown":
                break
        for t in list(self.tasks):
            t.cancel()
        if self.asgi is not None:
            try:
                await self.asgi.shutdown()
            except Exception:  # noqa: BLE001
                log.exception("ASGI lifespan shutdown failed")


def main() -> None:
    global log
    fds = load_fds()
    sock = socket.socket(fileno=fds["sock_fd"])
    config = read_config(sock)
    log = setup_logging("http")
    ignore_interrupts()
    watch_liveness(fds["liveness_fd"], log)
    prepare_source(config["source_dir"])
    worker = Worker(config)
    try:
        worker.load()
    except BaseException as exc:  # noqa: BLE001
        proto.send_frame(sock, {"t": "ready", "ok": False, "error": "".join(traceback.format_exception(exc))})
        sys.exit(1)
    try:
        asyncio.run(worker.run(sock))
    except (proto.ProtocolError, OSError) as exc:
        event(log, "worker channel closed", logging.WARNING, error=str(exc))
        sys.exit(1)


if __name__ == "__main__":
    main()
