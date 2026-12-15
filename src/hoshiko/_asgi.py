"""Run an ASGI 3 application as a Hoshiko entry point (lifespan + HTTP)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import unquote, urlsplit

from ._log import event
from ._sdk import Request, Response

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

    async def __call__(self, request: Request, env: Any, request_id: str | None = None) -> Response:
        parts = urlsplit(request.url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        scope = {
            "type": "http",
            "asgi": _ASGI,
            "http_version": "1.1",
            "method": request.method,
            "scheme": parts.scheme or "http",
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
        done = asyncio.Event()
        delivered = False

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": request.body, "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        status: int | None = None
        headers: list[tuple[str, str]] = []
        chunks: list[bytes] = []
        size = 0

        async def send(message):
            nonlocal status, size
            kind = message["type"]
            if kind == "http.response.start":
                if status is not None:
                    raise AsgiError("http.response.start sent twice")
                status = int(message["status"])
                headers.extend(
                    (k.decode("latin-1"), v.decode("latin-1")) for k, v in message.get("headers", [])
                )
            elif kind == "http.response.body":
                if status is None:
                    raise AsgiError("http.response.body sent before http.response.start")
                body = message.get("body", b"")
                size += len(body)
                if size > self.max_response_body:
                    raise AsgiError(f"response body exceeds {self.max_response_body} bytes")
                chunks.append(body)
                if not message.get("more_body", False):
                    done.set()
            # Other messages (trailers, pathsend, ...) are not supported in v1 and ignored.

        try:
            await self.app(scope, receive, send)
        finally:
            done.set()
        if status is None:
            raise AsgiError("ASGI app returned without starting a response")
        return Response(b"".join(chunks), status=status, headers=headers)
