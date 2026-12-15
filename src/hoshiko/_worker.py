"""HTTP worker process: runs the async entry point with warm imports."""

from __future__ import annotations

import asyncio
import inspect
import itertools
import logging
import os
import socket
import sys
import traceback

from . import _protocol as proto
from ._asgi import AsgiAdapter
from ._bindings import Database, Env, ObjectNamespace
from ._env import set_env
from ._child import ignore_interrupts, import_target, load_config, prepare_source, setup_logging, watch_liveness
from ._limits import Limits
from ._log import event
from ._sdk import DeliveryError, Request, Response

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
        manifest = config["manifest"]
        bindings = {}
        for binding, spec in manifest["durable_objects"].items():
            bindings[binding] = ObjectNamespace(binding, spec["namespace_id"], self, self.limits.max_object_name_bytes)
        for binding, spec in manifest.get("databases", {}).items():
            bindings[binding] = Database(binding, spec["database_id"], self)
        bindings.update(manifest.get("vars", {}))
        self.env = Env(bindings)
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
                f"set interface = \"asgi\" in worker.toml for an ASGI application"
            )
        self.entry = entry
        # Import object classes too, so import errors surface before activation.
        for spec in self.cfg["manifest"]["durable_objects"].values():
            import_target(spec["class"])

    # ------------------------------------------------------------ transport

    def _request_id(self) -> str | None:
        task = asyncio.current_task()
        return getattr(task, "hoshiko_request_id", None)

    async def _call(self, header: dict, body: bytes = b"") -> tuple[dict, bytes]:
        call_id = f"c{next(self.ids)}"
        header["id"] = call_id
        header["request_id"] = self._request_id()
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

    # ------------------------------------------------------------ requests

    async def handle_http(self, h: dict, body: bytes) -> None:
        task = asyncio.current_task()
        task.hoshiko_request_id = h["request_id"]
        try:
            request = proto.request_from_wire(h["request"], body)
            if self.asgi is not None:
                response = await self.asgi(request, self.env, h["request_id"])
            else:
                response = await self.entry(request, self.env)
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
        proto.write_frame(
            self.writer,
            {"t": "http_response", "id": h["id"], "outcome": outcome, "response": proto.response_to_wire(response)},
            response.body,
        )
        await self.writer.drain()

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
                t = asyncio.create_task(self.handle_http(header, body))
                self.tasks.add(t)
                t.add_done_callback(self.tasks.discard)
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
    config = load_config()
    log = setup_logging("http")
    ignore_interrupts()
    watch_liveness(config["liveness_fd"], log)
    sock = socket.socket(fileno=config["sock_fd"])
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
