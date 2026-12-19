"""A small, bounded HTTP/1.1 server front end for the supervisor."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from email.utils import formatdate
from http import HTTPStatus

from ._limits import Limits

READ_TIMEOUT = 30.0

HOP_BY_HOP = _HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "content-length",
}


class HttpError(Exception):
    def __init__(self, status: int, message: str, *, close: bool = True):
        super().__init__(message)
        self.status = status
        self.message = message
        self.close = close


@dataclass
class ParsedRequest:
    method: str
    url: str
    headers: list[tuple[str, str]]
    body: bytes
    keep_alive: bool


async def read_request(reader: asyncio.StreamReader, limits: Limits, scheme: str, default_host: str) -> ParsedRequest | None:
    """Parse one request. Returns None on a clean EOF between requests."""
    budget = limits.max_header_bytes
    try:
        line = await reader.readuntil(b"\r\n")
    except asyncio.IncompleteReadError as exc:
        if not exc.partial.strip():
            return None
        raise HttpError(400, "incomplete request line") from None
    except asyncio.LimitOverrunError:
        raise HttpError(431, "request line too long") from None
    budget -= len(line)
    try:
        method, target, version = line.decode("latin-1").rstrip("\r\n").split(" ")
    except ValueError:
        raise HttpError(400, "malformed request line") from None
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        raise HttpError(505, "unsupported HTTP version")
    if not method.isascii() or not method.isalpha() or not method.isupper():
        raise HttpError(400, "malformed method")

    headers: list[tuple[str, str]] = []
    while True:
        try:
            raw = await reader.readuntil(b"\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            raise HttpError(400, "malformed headers") from None
        budget -= len(raw)
        if budget < 0:
            raise HttpError(431, "request headers too large")
        if raw == b"\r\n":
            break
        if raw[:1] in (b" ", b"\t"):
            raise HttpError(400, "obsolete header folding is not supported")
        name, sep, value = raw.decode("latin-1").partition(":")
        if not sep or not name or name != name.strip() or any(c in name for c in " \t"):
            raise HttpError(400, "malformed header")
        headers.append((name, value.strip()))
        if len(headers) > limits.max_header_count:
            raise HttpError(431, "too many request headers")

    def get(name: str) -> list[str]:
        return [v for k, v in headers if k.lower() == name]

    connection = ",".join(get("connection")).lower()
    if version == "HTTP/1.1":
        keep_alive = "close" not in connection
    else:
        keep_alive = "keep-alive" in connection

    te = ",".join(get("transfer-encoding")).lower().strip()
    cl = get("content-length")
    if te and cl:
        raise HttpError(400, "both Content-Length and Transfer-Encoding present")
    if te:
        if te != "chunked":
            raise HttpError(501, "unsupported transfer encoding")
        if get("expect") and get("expect")[0].lower() == "100-continue":
            pass  # chunked bodies are bounded while reading
        body = await _read_chunked(reader, limits.max_request_body)
    elif cl:
        if len(set(cl)) != 1 or not cl[0].isdigit():
            raise HttpError(400, "invalid Content-Length")
        length = int(cl[0])
        if length > limits.max_request_body:
            raise HttpError(413, "request body too large")
        expect = get("expect")
        if expect and expect[0].lower() == "100-continue":
            raise _Continue(method, target, headers, keep_alive, length)
        try:
            body = await reader.readexactly(length) if length else b""
        except asyncio.IncompleteReadError:
            raise HttpError(400, "incomplete body") from None
    else:
        body = b""

    if target.startswith(("http://", "https://")):
        url = target
    elif target.startswith("/") or target == "*":
        host = (get("host") or [default_host])[0] or default_host
        url = f"{scheme}://{host}{target}"
    else:
        raise HttpError(400, "malformed request target")
    return ParsedRequest(method, url, headers, body, keep_alive)


class _Continue(Exception):
    def __init__(self, method, target, headers, keep_alive, length):
        self.args_ = (method, target, headers, keep_alive, length)


async def read_request_with_continue(reader, writer, limits, scheme, default_host) -> ParsedRequest | None:
    try:
        return await asyncio.wait_for(read_request(reader, limits, scheme, default_host), READ_TIMEOUT)
    except asyncio.TimeoutError:
        raise HttpError(408, "request timed out") from None
    except _Continue as c:
        method, target, headers, keep_alive, length = c.args_
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        await writer.drain()
        try:
            body = await asyncio.wait_for(reader.readexactly(length), READ_TIMEOUT)
        except asyncio.TimeoutError:
            raise HttpError(408, "request timed out") from None
        except asyncio.IncompleteReadError:
            raise HttpError(400, "incomplete body") from None
        host = next((v for k, v in headers if k.lower() == "host"), default_host)
        url = target if target.startswith(("http://", "https://")) else f"{scheme}://{host}{target}"
        return ParsedRequest(method, url, headers, body, keep_alive)


async def _read_chunked(reader: asyncio.StreamReader, limit: int) -> bytes:
    chunks = []
    total = 0
    while True:
        try:
            line = await reader.readuntil(b"\r\n")
            size = int(line.split(b";", 1)[0].strip(), 16)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            raise HttpError(400, "malformed chunked body") from None
        if size == 0:
            # Discard trailers.
            while True:
                try:
                    trailer = await reader.readuntil(b"\r\n")
                except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                    raise HttpError(400, "malformed chunked trailer") from None
                if trailer == b"\r\n":
                    return b"".join(chunks)
        total += size
        if total > limit:
            raise HttpError(413, "request body too large")
        try:
            chunks.append(await reader.readexactly(size))
            if await reader.readexactly(2) != b"\r\n":
                raise HttpError(400, "malformed chunk")
        except asyncio.IncompleteReadError:
            raise HttpError(400, "incomplete chunked body") from None


def encode_response(status: int, headers: list[tuple[str, str]], body: bytes, *, keep_alive: bool, head: bool = False) -> bytes:
    try:
        reason = HTTPStatus(status).phrase
    except ValueError:
        reason = "Unknown"
    lines = [f"HTTP/1.1 {status} {reason}"]
    for k, v in headers:
        if k.lower() in _HOP_BY_HOP or k.lower() == "date":
            continue
        lines.append(f"{k}: {v}")
    lines.append(f"date: {formatdate(usegmt=True)}")
    lines.append(f"content-length: {len(body)}")
    if not keep_alive:
        lines.append("connection: close")
    head_bytes = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", errors="replace")
    return head_bytes if head else head_bytes + body


def encode_head(status: int, headers: list[tuple[str, str]], *, keep_alive: bool) -> bytes:
    """Status line and headers for a streamed (chunked) response or a 101 upgrade.

    Unlike :func:`encode_response` the caller's framing headers are kept: the
    supervisor adds ``transfer-encoding`` or ``upgrade`` itself.
    """
    try:
        reason = HTTPStatus(status).phrase
    except ValueError:
        reason = "Unknown"
    lines = [f"HTTP/1.1 {status} {reason}"]
    for k, v in headers:
        if k.lower() == "date":
            continue
        lines.append(f"{k}: {v}")
    lines.append(f"date: {formatdate(usegmt=True)}")
    if not keep_alive:
        lines.append("connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", errors="replace")


def simple_response(status: int, text: str, *, keep_alive: bool = False, extra: list[tuple[str, str]] | None = None) -> bytes:
    headers = [("content-type", "text/plain; charset=utf-8")] + (extra or [])
    return encode_response(status, headers, (text + "\n").encode(), keep_alive=keep_alive)
