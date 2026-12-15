"""WebSockets: the RFC 6455 frame codec, the supervisor's relay and the app-facing socket."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import struct
from typing import Any, Callable

_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocketError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class WebSocketDisconnect(Exception):
    """Raised by :meth:`WebSocket.receive` once the peer has closed the connection."""

    def __init__(self, code: int = 1005, reason: str = ""):
        super().__init__(f"websocket closed ({code}{': ' + reason if reason else ''})")
        self.code = code
        self.reason = reason


# --------------------------------------------------------------------------
# Handshake


def _header(req, name: str) -> str:
    return ", ".join(v for k, v in req.headers if k.lower() == name)


def is_websocket_upgrade(req) -> bool:
    upgrade = _header(req, "upgrade").lower()
    connection = _header(req, "connection").lower()
    return "websocket" in upgrade and "upgrade" in connection


def websocket_accept_key(req) -> str:
    if req.method != "GET":
        raise ValueError("WebSocket upgrades must use GET")
    if _header(req, "sec-websocket-version").strip() != "13":
        raise ValueError("unsupported WebSocket version (only 13 is supported)")
    key = _header(req, "sec-websocket-key").strip()
    try:
        if len(base64.b64decode(key, validate=True)) != 16:
            raise ValueError
    except (ValueError, base64.binascii.Error):
        raise ValueError("invalid Sec-WebSocket-Key") from None
    return base64.b64encode(hashlib.sha1(key.encode() + _GUID).digest()).decode()


# --------------------------------------------------------------------------
# Frames


def encode_frame(opcode: int, payload: bytes, *, mask: bool = False) -> bytes:
    head = bytearray([0x80 | opcode])
    n = len(payload)
    bit = 0x80 if mask else 0
    if n < 126:
        head.append(bit | n)
    elif n < 1 << 16:
        head.append(bit | 126)
        head += struct.pack("!H", n)
    else:
        head.append(bit | 127)
        head += struct.pack("!Q", n)
    if mask:
        import os

        key = os.urandom(4)
        head += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(head) + payload


def close_payload(code: int, reason: str = "") -> bytes:
    if code in (1005, 1006):
        return b""
    return struct.pack("!H", code) + reason.encode("utf-8")[:123]


def parse_close(payload: bytes) -> tuple[int, str]:
    if len(payload) < 2:
        return 1005, ""
    (code,) = struct.unpack("!H", payload[:2])
    return code, payload[2:].decode("utf-8", "replace")


async def read_frame(reader: asyncio.StreamReader, max_size: int, *, require_mask: bool = True) -> tuple[bool, int, bytes]:
    b1, b2 = await reader.readexactly(2)
    fin, rsv, opcode = bool(b1 & 0x80), b1 & 0x70, b1 & 0x0F
    if rsv:
        raise WebSocketError(1002, "reserved bits set")
    masked, n = bool(b2 & 0x80), b2 & 0x7F
    if require_mask and not masked:
        raise WebSocketError(1002, "client frames must be masked")
    if n == 126:
        (n,) = struct.unpack("!H", await reader.readexactly(2))
    elif n == 127:
        (n,) = struct.unpack("!Q", await reader.readexactly(8))
    if opcode >= 0x8 and (n > 125 or not fin):
        raise WebSocketError(1002, "invalid control frame")
    if n > max_size:
        raise WebSocketError(1009, "message too big")
    key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(n)
    if masked:
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload


async def read_message(reader, writer, max_size: int, *, require_mask: bool = True) -> tuple[int, bytes]:
    """Read one complete data or close message, answering pings along the way."""
    parts: list[bytes] = []
    first = None
    size = 0
    while True:
        fin, opcode, payload = await read_frame(reader, max_size, require_mask=require_mask)
        if opcode == OP_PING:
            writer.write(encode_frame(OP_PONG, payload, mask=not require_mask))
            continue
        if opcode == OP_PONG:
            continue
        if opcode == OP_CLOSE:
            return OP_CLOSE, payload
        if opcode == OP_CONT:
            if first is None:
                raise WebSocketError(1002, "unexpected continuation frame")
        elif opcode in (OP_TEXT, OP_BINARY):
            if first is not None:
                raise WebSocketError(1002, "expected a continuation frame")
            first = opcode
        else:
            raise WebSocketError(1002, f"unknown opcode {opcode}")
        size += len(payload)
        if size > max_size:
            raise WebSocketError(1009, "message too big")
        parts.append(payload)
        if fin:
            data = b"".join(parts)
            if first == OP_TEXT:
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    raise WebSocketError(1007, "text message is not valid UTF-8") from None
            return first, data


# --------------------------------------------------------------------------
# Supervisor side: one client connection relayed to a worker


class WebSocketSession:
    """A WebSocket held by the supervisor and handled by one HTTP worker."""

    def __init__(self, call_id: str, send: Callable[[dict, bytes], None], on_done: Callable[[], None]):
        self.id = call_id
        self._send = send
        self._on_done = on_done
        self.ready: asyncio.Future = asyncio.get_running_loop().create_future()
        self.accepted = False
        self.response: dict | None = None
        self.response_body = b""
        self.subprotocol: str | None = None
        self.extra_headers: list = []
        self.outbox: asyncio.Queue = asyncio.Queue()
        self.close_code: int | None = None

    # Frames from the worker.

    def on_worker_frame(self, h: dict, body: bytes) -> None:
        kind = h["t"]
        if kind == "ws_accept":
            self.accepted = True
            self.subprotocol = h.get("protocol")
            self.extra_headers = h.get("headers") or []
            if not self.ready.done():
                self.ready.set_result(True)
        elif kind == "ws_reject":
            self.response = h.get("response")
            self.response_body = body
            if not self.ready.done():
                self.ready.set_result(False)
        elif kind == "ws_send":
            self.outbox.put_nowait(("send", OP_TEXT if h.get("text") else OP_BINARY, body))
        elif kind == "ws_close":
            self.outbox.put_nowait(("close", int(h.get("code") or 1000), h.get("reason") or ""))

    def worker_gone(self, code: int = 1011, reason: str = "the application exited") -> None:
        if not self.ready.done():
            self.ready.set_result(False)
        self.outbox.put_nowait(("close", code, reason))

    def _to_worker(self, header: dict, body: bytes = b"") -> None:
        with contextlib.suppress(ConnectionError, OSError):
            self._send(dict(header, id=self.id), body)

    async def relay(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, max_size: int) -> None:
        async def from_client():
            while True:
                opcode, data = await read_message(reader, writer, max_size)
                if opcode == OP_CLOSE:
                    return parse_close(data)
                self._to_worker({"t": "ws_msg", "text": opcode == OP_TEXT}, data)

        async def to_client():
            while True:
                item = await self.outbox.get()
                if item[0] == "send":
                    writer.write(encode_frame(item[1], item[2]))
                    await writer.drain()
                else:
                    return item[1], item[2]

        client = asyncio.create_task(from_client())
        server = asyncio.create_task(to_client())
        try:
            done, _ = await asyncio.wait({client, server}, return_when=asyncio.FIRST_COMPLETED)
            if client in done:
                try:
                    code, reason = client.result()
                except WebSocketError as exc:
                    code, reason = exc.code, str(exc)
                    with contextlib.suppress(ConnectionError, OSError):
                        writer.write(encode_frame(OP_CLOSE, close_payload(code, reason)))
                except (asyncio.IncompleteReadError, ConnectionError, OSError):
                    code, reason = 1006, ""
                else:
                    with contextlib.suppress(ConnectionError, OSError):
                        writer.write(encode_frame(OP_CLOSE, close_payload(1000 if code == 1005 else code)))
                self.close_code = code
                self._to_worker({"t": "ws_closed", "code": code, "reason": reason})
            else:
                code, reason = server.result()
                self.close_code = code
                with contextlib.suppress(ConnectionError, OSError):
                    writer.write(encode_frame(OP_CLOSE, close_payload(code, reason)))
                    await writer.drain()
                # Give the client a moment to answer the close handshake.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(client, 2.0)
                self._to_worker({"t": "ws_closed", "code": code, "reason": reason})
            with contextlib.suppress(ConnectionError, OSError):
                await writer.drain()
        finally:
            client.cancel()
            server.cancel()
            self._on_done()


# --------------------------------------------------------------------------
# Application side (HTTP worker)


class WebSocket:
    """The server end of an accepted WebSocket, as seen by application code.

    ``await ws.receive()`` returns ``str`` for text and ``bytes`` for binary
    messages and raises :class:`WebSocketDisconnect` once the client is gone.
    ``async for message in ws`` stops at the disconnect instead.
    """

    def __init__(self, request: Any, send: Callable[[dict, bytes], Any]):
        self.request = request
        self._send = send
        self._inbox: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.close_code: int | None = None
        self.close_reason = ""

    def _deliver(self, text: bool, data: bytes) -> None:
        self._inbox.put_nowait(data.decode("utf-8") if text else data)

    def _disconnected(self, code: int, reason: str) -> None:
        if self.close_code is None:
            self.close_code, self.close_reason = code, reason
        self.closed = True
        self._inbox.put_nowait(WebSocketDisconnect(code, reason))

    async def receive(self) -> str | bytes:
        item = await self._inbox.get()
        if isinstance(item, WebSocketDisconnect):
            self._inbox.put_nowait(item)
            raise item
        return item

    async def receive_text(self) -> str:
        item = await self.receive()
        return item if isinstance(item, str) else item.decode("utf-8")

    async def receive_json(self) -> Any:
        import json

        return json.loads(await self.receive_text())

    async def send(self, data: str | bytes) -> None:
        if self.closed:
            raise WebSocketDisconnect(self.close_code or 1006, self.close_reason)
        if isinstance(data, str):
            await self._send({"t": "ws_send", "text": True}, data.encode("utf-8"))
        elif isinstance(data, (bytes, bytearray, memoryview)):
            await self._send({"t": "ws_send", "text": False}, bytes(data))
        else:
            raise TypeError("send() takes str or bytes")

    async def send_json(self, value: Any) -> None:
        import json

        await self.send(json.dumps(value, separators=(",", ":")))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        self.close_code, self.close_reason = code, reason
        await self._send({"t": "ws_close", "code": code, "reason": reason}, b"")

    def __aiter__(self):
        return self

    async def __anext__(self) -> str | bytes:
        try:
            return await self.receive()
        except WebSocketDisconnect:
            raise StopAsyncIteration from None

    def __repr__(self) -> str:
        return f"<WebSocket {'closed' if self.closed else 'open'}>"
