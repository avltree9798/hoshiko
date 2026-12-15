"""Run an ASGI 3 application as a Hoshiko entry point (lifespan + HTTP)."""

from __future__ import annotations

import asyncio
import logging
import traceback
from typing import Any
from urllib.parse import unquote, urlsplit

from ._log import event
from ._sdk import Request, Response
from ._websocket import WebSocketDisconnect

log = logging.getLogger("hoshiko.http")

_ASGI = {"version": "3.0", "spec_version": "2.3"}


class AsgiError(RuntimeError):
    pass


class AsgiAdapter:
    def __init__(self, app: Any, env: Any, max_response_body: int, startup_timeout: float = 120.0):
        if not callable(app):
            raise TypeError("an ASGI entry point must be callable as app(scope, receive, send)")
        self.app = app
        self.env = env
        self.max_response_body = max_response_body
        self.startup_timeout = startup_timeout
        self.state: dict = {}
        self._lifespan_in: asyncio.Queue | None = None
        self._lifespan_out: asyncio.Queue | None = None
        self._lifespan_task: asyncio.Task | None = None
        self._lifespan_supported = False

    # ------------------------------------------------------------ lifespan

    async def startup(self) -> None:
        self._lifespan_in, self._lifespan_out = asyncio.Queue(), asyncio.Queue()
        scope = {"type": "lifespan", "asgi": _ASGI, "state": self.state}

        async def receive():
            return await self._lifespan_in.get()

        async def send(message):
            await self._lifespan_out.put(message)

        async def run():
            try:
                await self.app(scope, receive, send)
            except Exception as exc:  # noqa: BLE001 - lifespan is optional for ASGI apps
                await self._lifespan_out.put({"type": "_hoshiko.unsupported", "error": repr(exc)})

        self._lifespan_task = asyncio.create_task(run())
        await self._lifespan_in.put({"type": "lifespan.startup"})
        message = await asyncio.wait_for(self._lifespan_out.get(), self.startup_timeout)
        kind = message["type"]
        if kind == "lifespan.startup.complete":
            self._lifespan_supported = True
        elif kind == "lifespan.startup.failed":
            raise AsgiError(f"ASGI lifespan start-up failed: {message.get('message', '')}")
        else:
            event(log, "ASGI app does not support lifespan; continuing", logging.INFO, detail=message.get("error"))

    async def shutdown(self) -> None:
        if not self._lifespan_supported or self._lifespan_task is None:
            return
        await self._lifespan_in.put({"type": "lifespan.shutdown"})
        try:
            await asyncio.wait_for(self._lifespan_out.get(), 30)
        except asyncio.TimeoutError:
            event(log, "ASGI lifespan shutdown timed out", logging.WARNING)

    # ------------------------------------------------------------ HTTP

    def _scope(self, kind: str, request: Request, env: Any, request_id: str | None) -> dict:
        parts = urlsplit(request.url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        scheme = parts.scheme or "http"
        if kind == "websocket":
            scheme = "wss" if scheme == "https" else "ws"
        return {
            "type": kind,
            "asgi": _ASGI,
            "http_version": "1.1",
            "method": request.method,
            "scheme": scheme,
            "path": unquote(parts.path or "/"),
            "raw_path": (parts.path or "/").encode("latin-1", "replace"),
            "query_string": parts.query.encode("latin-1", "replace"),
            "root_path": "",
            "headers": [(k.lower().encode("latin-1"), v.encode("latin-1", "replace")) for k, v in request.headers.items()],
            "client": None,
            "server": (parts.hostname or "localhost", port),
            "state": dict(self.state),
            "extensions": {"hoshiko": {"env": env, "request_id": request_id}},
        }

    async def __call__(self, request: Request, env: Any, request_id: str | None = None) -> Response:
        """Run one HTTP request. A body sent with ``more_body`` becomes a streamed response."""
        scope = self._scope("http", request, env, request_id)
        finished = asyncio.Event()
        delivered = False
        outbox: asyncio.Queue = asyncio.Queue(maxsize=16)

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": request.body, "more_body": False}
            await finished.wait()
            return {"type": "http.disconnect"}

        started = False

        async def send(message):
            nonlocal started
            kind = message["type"]
            if finished.is_set():
                raise AsgiError("the client disconnected")
            if kind == "http.response.start":
                if started:
                    raise AsgiError("http.response.start sent twice")
                started = True
                await outbox.put(("start", message))
            elif kind == "http.response.body":
                if not started:
                    raise AsgiError("http.response.body sent before http.response.start")
                await outbox.put(("body", message))
            # Other messages (trailers, pathsend, ...) are not supported and ignored.

        async def run():
            try:
                await self.app(scope, receive, send)
            except BaseException as exc:  # noqa: BLE001
                await outbox.put(("done", exc))
                return
            await outbox.put(("done", None))

        task = asyncio.create_task(run())
        status: int | None = None
        headers: list[tuple[str, str]] = []
        chunks: list[bytes] = []
        size = 0
        try:
            while True:
                kind, item = await outbox.get()
                if kind == "start":
                    status = int(item["status"])
                    headers.extend(
                        (k.decode("latin-1"), v.decode("latin-1")) for k, v in item.get("headers", [])
                    )
                elif kind == "body":
                    body = item.get("body", b"")
                    size += len(body)
                    if not item.get("more_body", False):
                        if size > self.max_response_body:
                            raise AsgiError(f"response body exceeds {self.max_response_body} bytes")
                        chunks.append(body)
                        finished.set()
                        await task
                        return Response(b"".join(chunks), status=status, headers=headers)
                    chunks.append(body)
                    return Response.stream(self._rest(chunks, outbox, task, finished), status=status,
                                           headers=headers)
                else:
                    if item is not None:
                        raise item
                    if status is None:
                        raise AsgiError("ASGI app returned without starting a response")
                    return Response(b"".join(chunks), status=status, headers=headers)
        except BaseException:
            finished.set()
            if not task.done():
                task.cancel()
            raise

    @staticmethod
    async def _rest(first: list[bytes], outbox: asyncio.Queue, task: asyncio.Task, finished: asyncio.Event):
        try:
            for chunk in first:
                if chunk:
                    yield chunk
            while True:
                kind, item = await outbox.get()
                if kind == "body":
                    if item.get("body"):
                        yield item["body"]
                    if not item.get("more_body", False):
                        return
                elif kind == "done":
                    if item is not None:
                        raise item
                    return
        finally:
            finished.set()
            if not task.done():
                task.cancel()

    # ------------------------------------------------------------ WebSockets

    async def websocket(self, request: Request, env: Any, request_id: str | None, ws, send_frame) -> None:
        """Run the app for a ``websocket`` scope, bridging it to Hoshiko's WebSocket frames."""
        scope = self._scope("websocket", request, env, request_id)
        protocols = request.headers.get("sec-websocket-protocol")
        scope["subprotocols"] = [p.strip() for p in protocols.split(",")] if protocols else []
        scope["extensions"]["websocket.http.response"] = {}
        state = {"connected": False, "accepted": False, "closed": False}

        async def receive():
            if not state["connected"]:
                state["connected"] = True
                return {"type": "websocket.connect"}
            try:
                data = await ws.receive()
            except WebSocketDisconnect as exc:
                return {"type": "websocket.disconnect", "code": exc.code, "reason": exc.reason}
            if isinstance(data, str):
                return {"type": "websocket.receive", "text": data}
            return {"type": "websocket.receive", "bytes": data}

        async def send(message):
            kind = message["type"]
            if kind == "websocket.accept":
                if state["accepted"]:
                    raise AsgiError("websocket.accept sent twice")
                state["accepted"] = True
                headers = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in message.get("headers") or []]
                await send_frame({"t": "ws_accept", "protocol": message.get("subprotocol"), "headers": headers}, b"")
            elif kind == "websocket.send":
                if not state["accepted"]:
                    raise AsgiError("websocket.send before websocket.accept")
                if message.get("text") is not None:
                    await ws.send(message["text"])
                else:
                    await ws.send(message.get("bytes") or b"")
            elif kind == "websocket.close":
                if not state["accepted"]:
                    state["closed"] = True
                    await send_frame({"t": "ws_reject", "response": {"status": 403, "headers": [
                        ["content-type", "text/plain; charset=utf-8"]]}}, b"Forbidden\n")
                else:
                    await ws.close(int(message.get("code") or 1000), message.get("reason") or "")
            elif kind == "websocket.http.response.start":
                state["closed"] = True
                state["reject"] = {"status": int(message["status"]), "headers": [
                    [k.decode("latin-1"), v.decode("latin-1")] for k, v in message.get("headers", [])]}
            elif kind == "websocket.http.response.body":
                await send_frame({"t": "ws_reject", "response": state.get("reject")}, message.get("body", b""))

        try:
            await self.app(scope, receive, send)
        except Exception:
            event(log, "ASGI websocket handler failed", logging.ERROR, request_id=request_id,
                  traceback=traceback.format_exc())
            if state["accepted"]:
                await ws.close(1011, "internal error")
        if not state["accepted"] and not state["closed"]:
            await send_frame({"t": "ws_reject", "response": {"status": 500, "headers": []}}, b"")
        elif state["accepted"] and not ws.closed:
            await ws.close(1000)
