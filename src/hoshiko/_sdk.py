"""Public SDK types: requests, responses, Durable Objects and delivery errors."""

from __future__ import annotations

import json as _json
from typing import Any, Iterable, Iterator, Mapping
from urllib.parse import parse_qsl, urlsplit

__all__ = [
    "Headers",
    "Request",
    "Response",
    "DurableObject",
    "ObjectContext",
    "ObjectId",
    "HoshikoError",
    "DeliveryError",
    "Rejected",
    "RolledBack",
    "QueryError",
    "ObjectRejected",
    "ObjectRolledBack",
    "OutcomeUnknown",
    "SqlError",
    "WebSocketResponse",
    "websocket",
    "Kura",
    "KuraContext",
]


# --------------------------------------------------------------------------
# Errors


class HoshikoError(Exception):
    """Base class for runtime errors raised by Hoshiko."""


class DeliveryError(HoshikoError):
    """A call to an object or shared database did not produce a committed result.

    ``outcome`` is one of ``"rejected"``, ``"rolled_back"`` or ``"unknown"``.
    """

    outcome = "error"
    http_status = 500

    def __init__(self, message: str, *, request_id: str | None = None):
        super().__init__(message)
        self.request_id = request_id


class Rejected(DeliveryError):
    """Rejected before dispatch: the handler or statement did not run."""

    outcome = "rejected"
    http_status = 503


class RolledBack(DeliveryError):
    """Confirmed rollback: the call made no committed change."""

    outcome = "rolled_back"
    http_status = 500


class QueryError(RolledBack):
    """A shared-database statement failed; its transaction was rolled back."""


class OutcomeUnknown(DeliveryError):
    """Dispatch occurred and whether the transaction committed is unknown.

    Hoshiko never replays such a call automatically.
    """

    outcome = "unknown"
    http_status = 500


# Names used in the specification's object-delivery table.
ObjectRejected = Rejected
ObjectRolledBack = RolledBack

_OUTCOME_ERRORS: dict[str, type[DeliveryError]] = {
    "rejected": Rejected,
    "rolled_back": RolledBack,
    "query_error": QueryError,
    "unknown": OutcomeUnknown,
}


def delivery_error(outcome: str, message: str, request_id: str | None = None) -> DeliveryError:
    return _OUTCOME_ERRORS.get(outcome, OutcomeUnknown)(message, request_id=request_id)


class SqlError(HoshikoError):
    """Raised for SQL that Hoshiko refuses to run or for an invalidated handle."""


# --------------------------------------------------------------------------
# Headers


def _check_header(name: str, value: str) -> tuple[str, str]:
    if not isinstance(name, str) or not isinstance(value, str):
        raise TypeError("header names and values must be str")
    if not name or any(c in name for c in " \t\r\n:") or not name.isascii():
        raise ValueError(f"invalid header name {name!r}")
    if "\r" in value or "\n" in value or "\0" in value:
        raise ValueError(f"invalid characters in header {name!r}")
    return name, value


class Headers:
    """An ordered, case-insensitive multimap. Repeated headers are preserved."""

    __slots__ = ("_items",)

    def __init__(self, items: "Headers | Mapping[str, str] | Iterable[tuple[str, str]] | None" = None):
        self._items: list[tuple[str, str]] = []
        if items is None:
            return
        if isinstance(items, Headers):
            self._items = list(items._items)
            return
        pairs = items.items() if isinstance(items, Mapping) else items
        for name, value in pairs:
            self._items.append(_check_header(name, value))

    def get(self, name: str, default: str | None = None) -> str | None:
        lname = name.lower()
        for k, v in self._items:
            if k.lower() == lname:
                return v
        return default

    def get_all(self, name: str) -> list[str]:
        lname = name.lower()
        return [v for k, v in self._items if k.lower() == lname]

    def add(self, name: str, value: str) -> None:
        self._items.append(_check_header(name, value))

    def set(self, name: str, value: str) -> None:
        self.remove(name)
        self.add(name, value)

    def remove(self, name: str) -> None:
        lname = name.lower()
        self._items = [(k, v) for k, v in self._items if k.lower() != lname]

    def items(self) -> list[tuple[str, str]]:
        return list(self._items)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self.get(name) is not None

    def __getitem__(self, name: str) -> str:
        value = self.get(name)
        if value is None:
            raise KeyError(name)
        return value

    def __iter__(self) -> Iterator[tuple[str, str]]:
        return iter(list(self._items))

    def __len__(self) -> int:
        return len(self._items)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Headers) and self._items == other._items

    def __repr__(self) -> str:
        return f"Headers({self._items!r})"


# --------------------------------------------------------------------------
# Request and response


def _as_body(body: bytes | bytearray | memoryview | str | None) -> bytes:
    if body is None:
        return b""
    if isinstance(body, str):
        return body.encode("utf-8")
    if isinstance(body, (bytes, bytearray, memoryview)):
        return bytes(body)
    raise TypeError(f"body must be bytes or str, not {type(body).__name__}")


class Request:
    """An HTTP request with a fully buffered, bounded body."""

    __slots__ = ("method", "url", "headers", "body")

    def __init__(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Headers | Mapping[str, str] | Iterable[tuple[str, str]] | None = None,
        body: bytes | str | None = None,
    ):
        if not isinstance(url, str) or not url:
            raise ValueError("request URL must be a non-empty string")
        if not isinstance(method, str) or not method.isascii() or not method.isalpha():
            raise ValueError(f"invalid request method {method!r}")
        self.url = url
        self.method = method.upper()
        self.headers = Headers(headers)
        self.body = _as_body(body)

    @property
    def path(self) -> str:
        return urlsplit(self.url).path or "/"

    @property
    def query(self) -> str:
        return urlsplit(self.url).query

    @property
    def query_params(self) -> list[tuple[str, str]]:
        return parse_qsl(self.query, keep_blank_values=True)

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding)

    def json(self) -> Any:
        return _json.loads(self.body)

    def __repr__(self) -> str:
        return f"<Request {self.method} {self.url} ({len(self.body)} bytes)>"


class Response:
    """An HTTP response: a buffered, bounded body, or a stream (:meth:`stream`)."""

    __slots__ = ("status", "headers", "body", "body_stream")

    def __init__(
        self,
        body: bytes | str | None = None,
        *,
        status: int = 200,
        headers: Headers | Mapping[str, str] | Iterable[tuple[str, str]] | None = None,
    ):
        if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status <= 599:
            raise ValueError(f"response status must be an int from 200 to 599, got {status!r}")
        self.status = status
        self.headers = Headers(headers)
        self.body = _as_body(body)
        self.body_stream = None

    @classmethod
    def stream(cls, chunks, *, status: int = 200, headers=None) -> "Response":
        """A response whose body is produced by an (async) iterable of ``bytes`` or ``str``.

        The client receives each chunk as it is produced (chunked transfer
        encoding), so this suits server-sent events and large downloads.
        """
        if not (hasattr(chunks, "__aiter__") or hasattr(chunks, "__iter__")) or isinstance(chunks, (bytes, str)):
            raise TypeError("Response.stream() takes an iterable or async iterable of bytes or str chunks")
        response = cls(b"", status=status, headers=headers)
        response.body_stream = chunks
        return response

    @classmethod
    def text(cls, text: str, *, status: int = 200, headers=None) -> "Response":
        h = Headers(headers)
        if "content-type" not in h:
            h.add("content-type", "text/plain; charset=utf-8")
        return cls(text, status=status, headers=h)

    @classmethod
    def json(cls, data: Any, *, status: int = 200, headers=None) -> "Response":
        h = Headers(headers)
        if "content-type" not in h:
            h.add("content-type", "application/json")
        body = _json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        return cls(body, status=status, headers=h)

    def text_body(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding)

    def json_body(self) -> Any:
        return _json.loads(self.body)

    def __repr__(self) -> str:
        if self.body_stream is not None:
            return f"<Response {self.status} (streamed)>"
        return f"<Response {self.status} ({len(self.body)} bytes)>"


class WebSocketResponse(Response):
    """Returned from ``fetch`` to accept a WebSocket upgrade; see :func:`websocket`."""

    __slots__ = ("handler", "protocol")

    def __init__(self, handler, *, protocol: str | None = None, headers=None):
        super().__init__(b"", status=200, headers=headers)
        self.status = 101
        self.handler = handler
        self.protocol = protocol


def websocket(handler, *, protocol: str | None = None, headers=None) -> WebSocketResponse:
    """Accept a WebSocket upgrade and hand the connection to ``async handler(ws)``.

    Use it from ``fetch`` when the request carries ``Upgrade: websocket``::

        async def fetch(request, env):
            if request.headers.get("upgrade", "").lower() == "websocket":
                return hoshiko.websocket(echo)
            return hoshiko.Response.text("use a WebSocket client")

        async def echo(ws):
            async for message in ws:
                await ws.send(message)
    """
    if not callable(handler):
        raise TypeError("websocket() needs an async handler(ws)")
    return WebSocketResponse(handler, protocol=protocol, headers=headers)


# --------------------------------------------------------------------------
# Durable Objects


class ObjectId:
    """The identity of an object within its application."""

    __slots__ = ("namespace_id", "name", "digest")

    def __init__(self, namespace_id: str, name: str, digest: str):
        self.namespace_id = namespace_id
        self.name = name
        self.digest = digest

    def __repr__(self) -> str:
        return f"ObjectId(namespace_id={self.namespace_id!r}, name={self.name!r})"


class ObjectContext:
    """Per-instance context. ``sql`` and ``storage`` are valid only during an invocation."""

    def __init__(self, object_id: ObjectId, sql_provider, storage: Any = None):
        self.id = object_id
        self._sql_provider = sql_provider
        self.storage = storage

    @property
    def sql(self):
        return self._sql_provider()


class Kura:
    """Base class for a kura (蔵, storehouse): a named, stateful object with its own SQLite database.

    Configure it under ``[kura.BINDING]`` in ``hoshi.toml`` and address one by name with
    ``env.BINDING.get_by_name(name)``. Only one request runs at a time for a given kura.
    Subclasses implement ``fetch(self, request) -> Response`` (``def`` or ``async def``).
    Hoshiko constructs a fresh instance after eviction, rollback or restart;
    only committed SQL state persists between instances.
    """

    def __init__(self, ctx: ObjectContext, env: Any):
        self.ctx = ctx
        self.env = env

    def fetch(self, request: Request) -> Response:  # pragma: no cover - default
        return Response.text("Not implemented", status=501)

    # Subclasses may also define ``alarm(self, info)`` (sync or async). It runs
    # when the time set with ``self.ctx.storage.set_alarm(...)`` arrives, in a
    # transaction like ``fetch``; a failure rolls back and retries with backoff.


# The Workers-style names remain available.
DurableObject = Kura
KuraContext = ObjectContext
