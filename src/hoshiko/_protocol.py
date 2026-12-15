"""Frames exchanged between the supervisor and its children over Unix sockets.

A frame is ``u32 header length | u32 body length | JSON header | raw body``.
The header carries control data; the body carries HTTP payload bytes.
"""

from __future__ import annotations

import asyncio
import json
import socket
import struct

_PREFIX = struct.Struct(">II")
MAX_HEADER = 4 * 1024 * 1024
# Bodies are bounded by the HTTP limits; this is a hard ceiling on top.
MAX_BODY = 64 * 1024 * 1024


class ProtocolError(Exception):
    pass


def encode(header: dict, body: bytes = b"") -> bytes:
    raw = json.dumps(header, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_HEADER or len(body) > MAX_BODY:
        raise ProtocolError("frame too large")
    return _PREFIX.pack(len(raw), len(body)) + raw + body


def _decode_header(raw: bytes) -> dict:
    header = json.loads(raw)
    if not isinstance(header, dict) or "t" not in header:
        raise ProtocolError("malformed frame header")
    return header


def _check_lengths(hlen: int, blen: int) -> None:
    if hlen > MAX_HEADER or blen > MAX_BODY:
        raise ProtocolError("frame exceeds limits")


# ---------------------------------------------------------------- asyncio


async def read_frame(reader: asyncio.StreamReader) -> tuple[dict, bytes] | None:
    """Read one frame. Returns None on a clean EOF at a frame boundary."""
    try:
        prefix = await reader.readexactly(_PREFIX.size)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise ProtocolError("truncated frame") from exc
    hlen, blen = _PREFIX.unpack(prefix)
    _check_lengths(hlen, blen)
    try:
        raw = await reader.readexactly(hlen)
        body = await reader.readexactly(blen) if blen else b""
    except asyncio.IncompleteReadError as exc:
        raise ProtocolError("truncated frame") from exc
    return _decode_header(raw), body


def write_frame(writer: asyncio.StreamWriter, header: dict, body: bytes = b"") -> None:
    writer.write(encode(header, body))


# ---------------------------------------------------------------- blocking


def _recv_exactly(sock: socket.socket, n: int) -> bytes | None:
    chunks = []
    remaining = n
    while remaining:
        chunk = sock.recv(min(remaining, 1 << 20))
        if not chunk:
            if remaining == n:
                return None
            raise ProtocolError("truncated frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def recv_frame(sock: socket.socket) -> tuple[dict, bytes] | None:
    prefix = _recv_exactly(sock, _PREFIX.size)
    if prefix is None:
        return None
    hlen, blen = _PREFIX.unpack(prefix)
    _check_lengths(hlen, blen)
    raw = _recv_exactly(sock, hlen)
    if raw is None:
        raise ProtocolError("truncated frame")
    body = b""
    if blen:
        body = _recv_exactly(sock, blen)
        if body is None:
            raise ProtocolError("truncated frame")
    return _decode_header(raw), body


def send_frame(sock: socket.socket, header: dict, body: bytes = b"") -> None:
    sock.sendall(encode(header, body))


# ---------------------------------------------------------------- payloads


def request_to_wire(request) -> dict:
    return {"method": request.method, "url": request.url, "headers": request.headers.items()}


def request_from_wire(meta: dict, body: bytes):
    from ._sdk import Request

    return Request(meta["url"], method=meta["method"], headers=[tuple(h) for h in meta["headers"]], body=body)


def response_to_wire(response) -> dict:
    return {"status": response.status, "headers": response.headers.items()}


def response_from_wire(meta: dict, body: bytes):
    from ._sdk import Response

    return Response(body, status=meta["status"], headers=[tuple(h) for h in meta["headers"]])
