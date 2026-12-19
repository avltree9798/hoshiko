"""Bindings available to HTTP workers through ``env``."""

from __future__ import annotations

from typing import Any, Protocol

from ._sdk import Request, Response, delivery_error
from ._storage import validate_object_name


class Transport(Protocol):
    async def call_object(self, binding: str, name: str, request: Request) -> tuple[dict, bytes]: ...

    async def call_database(self, binding: str, op: str, statements: list[dict]) -> tuple[dict, bytes]: ...


class Env:
    """The ``env`` argument passed to the worker entry point."""

    def __init__(self, bindings: dict[str, Any]):
        for name, value in bindings.items():
            object.__setattr__(self, name, value)

    def __setattr__(self, name, value):
        raise AttributeError("env is read-only")

    def __repr__(self) -> str:
        return f"<hoshiko env {sorted(vars(self))}>"


# ---------------------------------------------------------------- objects


class ObjectNamespace:
    """``env.<binding>`` for a Durable Object namespace."""

    def __init__(self, binding: str, namespace_id: str, transport: Transport, max_name_bytes: int):
        self._binding = binding
        self._namespace_id = namespace_id
        self._transport = transport
        self._max_name_bytes = max_name_bytes

    def get_by_name(self, name: str) -> "ObjectHandle":
        """Return a handle. Performs no I/O and creates no database."""
        validate_object_name(name, self._max_name_bytes)
        return ObjectHandle(self, name)

    def __repr__(self) -> str:
        return f"<ObjectNamespace {self._binding} ({self._namespace_id})>"


class ObjectHandle:
    __slots__ = ("_ns", "name")

    def __init__(self, ns: ObjectNamespace, name: str):
        self._ns = ns
        self.name = name

    async def fetch(self, request: Request) -> Response:
        """Invoke the object. Returns only after the object's transaction commits.

        Raises ``Rejected``, ``RolledBack`` or ``OutcomeUnknown`` otherwise.
        """
        if not isinstance(request, Request):
            raise TypeError("handle.fetch expects a hoshiko.Request")
        meta, body = await self._ns._transport.call_object(self._ns._binding, self.name, request)
        if meta["outcome"] != "committed":
            raise delivery_error(meta["outcome"], meta.get("error") or meta["outcome"], meta.get("request_id"))
        r = meta["response"]
        return Response(body, status=r["status"], headers=[tuple(h) for h in r["headers"]])

    async def call(self, method: str, *args, **kwargs):
        from ._rpc import rpc_request
        response=await self.fetch(rpc_request(method,args,kwargs))
        return response.json_body()

    def __getattr__(self, method):
        if method.startswith("_"): raise AttributeError(method)
        async def invoke(*args, **kwargs):
            return await self.call(method,*args,**kwargs)
        return invoke

    def __repr__(self) -> str:
        return f"<ObjectHandle {self._ns._binding}:{self.name!r}>"


# ---------------------------------------------------------------- databases
#
# The shared database binding follows the Cloudflare D1 Workers API, so code
# and libraries written for D1 (Pyloquent's D1 driver, for example) run here
# unchanged: prepare/bind/first/all/raw/run, batch, exec and dump.


def _encode_param(v):
    from ._dbservice import encode_value

    if isinstance(v, bool):
        return int(v)
    if v is None or isinstance(v, (int, float, str, bytes, bytearray, memoryview)):
        return encode_value(v)
    raise TypeError(f"unsupported SQL parameter type {type(v).__name__}")


def _decode_row(row: dict) -> dict:
    from ._dbservice import decode_value

    return {k: decode_value(v) for k, v in row.items()}


class _AttrDict(dict):
    """A dict that also allows attribute access, like a converted D1 JS object."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class D1Result(_AttrDict):
    """Result of one statement, shaped like D1's ``D1Result``.

    ``result.results`` (row mappings), ``result.success`` and ``result.meta``
    (``changes``, ``last_row_id``, ``duration``, ``rows_read``,
    ``rows_written``, ``changed_db``). Also a mapping: ``result["meta"]``.
    """

    @classmethod
    def from_wire(cls, raw: dict, duration_ms: float) -> "D1Result":
        rows = [_decode_row(r) for r in raw["rows"]]
        changes = raw["changes"]
        return cls(
            columns=raw.get("columns", []),
            results=rows,
            success=True,
            meta=_AttrDict(
                changes=changes,
                last_row_id=raw["last_row_id"],
                duration=duration_ms,
                rows_read=len(rows),
                rows_written=changes,
                changed_db=changes > 0,
                served_by="hoshiko",
            ),
        )

    @property
    def changes(self) -> int:
        return self["meta"]["changes"]

    @property
    def last_row_id(self):
        return self["meta"]["last_row_id"]

    @property
    def rows(self) -> list[dict]:
        return self["results"]


class Database:
    """``env.<binding>`` for a shared SQLite database (D1-compatible)."""

    def __init__(self, binding: str, database_id: str, transport: Transport):
        self._binding = binding
        self._database_id = database_id
        self._transport = transport

    @property
    def binding(self) -> str:
        return self._binding

    @property
    def database_id(self) -> str:
        return self._database_id

    def prepare(self, sql: str) -> "PreparedStatement":
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("prepare() needs a non-empty SQL string")
        return PreparedStatement(self, sql, ())

    async def _call(self, op: str, statements: list[dict]) -> tuple[dict, bytes]:
        import time

        started = time.perf_counter()
        meta, body = await self._transport.call_database(self._binding, op, statements)
        if meta["outcome"] != "committed":
            raise delivery_error(meta["outcome"], meta.get("error") or meta["outcome"], meta.get("request_id"))
        meta["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return meta, body

    async def _statements(self, op: str, statements: list["PreparedStatement"]) -> list[D1Result]:
        payload = [{"sql": s.sql, "params": [_encode_param(v) for v in s.params]} for s in statements]
        meta, _ = await self._call(op, payload)
        return [D1Result.from_wire(r, meta["duration_ms"]) for r in meta["result"]["results"]]

    async def batch(self, statements: list["PreparedStatement"]) -> list[D1Result]:
        """Run statements in order in one transaction; any failure rolls back all."""
        statements = list(statements)
        for s in statements:
            if not isinstance(s, PreparedStatement) or s.db is not self:
                raise ValueError("batch() statements must be prepared on this database")
        if not statements:
            return []
        return await self._statements("batch", statements)

    async def exec(self, sql: str) -> _AttrDict:
        """Run one or more unparameterised statements in one transaction.

        Returns ``{"count": statements, "duration": ms}`` like D1's ``exec``.
        """
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("exec() needs SQL")
        meta, _ = await self._call("exec", [{"sql": sql, "params": []}])
        return _AttrDict(count=meta["result"]["count"], duration=meta["duration_ms"])

    async def dump(self) -> bytes:
        """Return a consistent copy of the database file as bytes."""
        _, body = await self._call("dump", [])
        return body

    def __repr__(self) -> str:
        return f"<Database {self._binding} ({self._database_id})>"


class PreparedStatement:
    __slots__ = ("db", "sql", "params")

    def __init__(self, db: Database, sql: str, params: tuple):
        self.db = db
        self.sql = sql
        self.params = params

    def bind(self, *values) -> "PreparedStatement":
        for v in values:
            _encode_param(v)
        return PreparedStatement(self.db, self.sql, tuple(values))

    async def first(self, column: str | None = None):
        """The first row as a mapping (or one column of it), or ``None``."""
        (r,) = await self.db._statements("first", [self])
        if not r.results:
            return None
        row = r.results[0]
        if column is None:
            return row
        if column not in row:
            raise KeyError(f"column {column!r} is not in the result")
        return row[column]

    async def all(self) -> D1Result:
        """All rows (bounded by the result limits) in a ``D1Result``."""
        (r,) = await self.db._statements("all", [self])
        return r

    async def run(self) -> D1Result:
        """Execute the statement; ``result.meta.changes`` is the affected-row count."""
        (r,) = await self.db._statements("run", [self])
        return r

    async def raw(self, column_names: bool = False) -> list[list]:
        """Rows as lists of values (with a header row when ``column_names``)."""
        (r,) = await self.db._statements("all", [self])
        columns = r.get("columns") or (list(r.results[0].keys()) if r.results else [])
        out = [[row.get(c) for c in columns] for row in r.results]
        if column_names:
            out.insert(0, list(columns))
        return out

    def __repr__(self) -> str:
        return f"<PreparedStatement {self.sql!r}>"


# ---------------------------------------------------------------- KV, R2, queues, services
#
# These follow the Workers API shapes (KV get/put/delete/list, R2 put/get/head/delete/list,
# Queue send/send_batch, service fetch), with Python naming.

import json as _json
from datetime import datetime as _datetime, timezone as _timezone


class BindingError(RuntimeError):
    """A KV, bucket, queue or service operation failed."""


async def _resource(transport, kind: str, binding: str, op: str, args: dict | None = None, body: bytes = b""):
    meta, data = await transport.call_resource(kind, binding, op, args or {}, body)
    if meta.get("outcome") != "ok":
        raise BindingError(meta.get("error") or meta.get("outcome") or "operation failed")
    return meta, data


def _to_bytes(value) -> tuple[bytes, str]:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value), "bytes"
    if isinstance(value, str):
        return value.encode("utf-8"), "text"
    raise TypeError("value must be str or bytes")


class RateLimiter:
    """Atomic, per-application rate limits shared by every HTTP worker on this server."""

    def __init__(self, binding: str, transport):
        self.binding = binding
        self.transport = transport

    async def limit(self, *, key: str) -> _AttrDict:
        meta, _ = await _resource(self.transport, "ratelimit", self.binding, "limit", {"key": key})
        return _AttrDict(success=meta["success"])


class KVNamespace:
    """``env.<binding>`` for a KV namespace."""

    def __init__(self, binding: str, transport: Transport):
        self._binding = binding
        self._t = transport

    @staticmethod
    def _decode(data: bytes, type: str):
        if type == "text":
            return data.decode("utf-8")
        if type == "json":
            return _json.loads(data)
        if type in ("bytes", "arrayBuffer", "stream"):
            return data
        raise ValueError("type must be 'text', 'json' or 'bytes'")

    async def get(self, key: str, type: str = "text"):
        """Return the value, or ``None`` if the key does not exist."""
        meta, data = await _resource(self._t, "kv", self._binding, "get", {"key": key})
        return self._decode(data, type) if meta["found"] else None

    async def get_with_metadata(self, key: str, type: str = "text") -> dict:
        meta, data = await _resource(self._t, "kv", self._binding, "get", {"key": key})
        if not meta["found"]:
            return {"value": None, "metadata": None}
        return {"value": self._decode(data, type), "metadata": meta.get("metadata")}

    async def put(self, key: str, value, *, expiration: float | None = None, expiration_ttl: float | None = None,
                  metadata=None) -> None:
        data, _ = _to_bytes(value)
        await _resource(self._t, "kv", self._binding, "put",
                        {"key": key, "expiration": expiration, "expiration_ttl": expiration_ttl, "metadata": metadata},
                        data)

    async def delete(self, key: str) -> None:
        await _resource(self._t, "kv", self._binding, "delete", {"key": key})

    async def list(self, *, prefix: str = "", limit: int = 1000, cursor: str | None = None) -> dict:
        meta, _ = await _resource(self._t, "kv", self._binding, "list",
                                  {"prefix": prefix, "limit": limit, "cursor": cursor})
        return meta["result"]

    def __repr__(self) -> str:
        return f"<KVNamespace {self._binding}>"


class R2Object:
    """Metadata of a stored object."""

    def __init__(self, info: dict):
        self.key: str = info["key"]
        self.size: int = info["size"]
        self.etag: str = info["etag"]
        self.http_etag = f'"{info["etag"]}"'
        self.version: str = info["version"]
        self.uploaded = _datetime.fromtimestamp(info["uploaded"], _timezone.utc)
        self.http_metadata: dict = info["http_metadata"]
        self.custom_metadata: dict = info["custom_metadata"]

    def write_http_metadata(self, headers) -> None:
        """Copy content-type and friends onto response headers."""
        names = {"content_type": "content-type", "content_language": "content-language",
                 "content_disposition": "content-disposition", "content_encoding": "content-encoding",
                 "cache_control": "cache-control"}
        for key, value in self.http_metadata.items():
            headers.set(names.get(key, key.replace("_", "-")), value)

    def __repr__(self) -> str:
        return f"<R2Object {self.key!r} {self.size} bytes>"


class R2ObjectBody(R2Object):
    def __init__(self, info: dict, body: bytes):
        super().__init__(info)
        self.body = body

    def bytes(self) -> bytes:
        return self.body

    def text(self) -> str:
        return self.body.decode("utf-8")

    def json(self):
        return _json.loads(self.body)


class R2Bucket:
    """``env.<binding>`` for an R2-style bucket."""

    def __init__(self, binding: str, transport: Transport):
        self._binding = binding
        self._t = transport

    async def put(self, key: str, value, *, http_metadata: dict | None = None,
                  custom_metadata: dict | None = None) -> R2Object:
        data, _ = _to_bytes(value)
        meta, _ = await _resource(self._t, "r2", self._binding, "put",
                                  {"key": key, "http_metadata": http_metadata, "custom_metadata": custom_metadata}, data)
        return R2Object(meta["object"])

    async def get(self, key: str, *, range: dict | None = None) -> R2ObjectBody | None:
        meta, data = await _resource(self._t, "r2", self._binding, "get", {"key": key, "range": range})
        return R2ObjectBody(meta["object"], data) if meta["object"] else None

    async def head(self, key: str) -> R2Object | None:
        meta, _ = await _resource(self._t, "r2", self._binding, "head", {"key": key})
        return R2Object(meta["object"]) if meta["object"] else None

    async def delete(self, keys) -> None:
        await _resource(self._t, "r2", self._binding, "delete", {"keys": [keys] if isinstance(keys, str) else list(keys)})

    async def list(self, *, prefix: str = "", limit: int = 1000, cursor: str | None = None,
                   delimiter: str | None = None) -> dict:
        meta, _ = await _resource(self._t, "r2", self._binding, "list",
                                  {"prefix": prefix, "limit": limit, "cursor": cursor, "delimiter": delimiter})
        result = meta["result"]
        result["objects"] = [R2Object(o) for o in result["objects"]]
        return result

    def __repr__(self) -> str:
        return f"<R2Bucket {self._binding}>"


def _encode_message(body, content_type: str | None) -> tuple[bytes, str]:
    ct = content_type or ("bytes" if isinstance(body, (bytes, bytearray, memoryview)) else
                          "text" if isinstance(body, str) else "json")
    if ct == "json":
        return _json.dumps(body).encode("utf-8"), ct
    if ct == "text":
        if not isinstance(body, str):
            raise TypeError("a 'text' message body must be a str")
        return body.encode("utf-8"), ct
    if ct == "bytes":
        if not isinstance(body, (bytes, bytearray, memoryview)):
            raise TypeError("a 'bytes' message body must be bytes")
        return bytes(body), ct
    raise ValueError("content_type must be 'json', 'text' or 'bytes'")


def decode_message(data: bytes, content_type: str):
    if content_type == "json":
        return _json.loads(data)
    if content_type == "text":
        return data.decode("utf-8")
    return data


class Queue:
    """``env.<binding>`` for a queue producer."""

    def __init__(self, binding: str, transport: Transport):
        self._binding = binding
        self._t = transport

    async def send(self, body, *, content_type: str | None = None, delay_seconds: float = 0) -> None:
        await self.send_batch([{"body": body, "content_type": content_type, "delay_seconds": delay_seconds}])

    async def send_batch(self, messages, *, delay_seconds: float = 0) -> None:
        specs, chunks = [], []
        for m in messages:
            if not isinstance(m, dict) or "body" not in m:
                raise TypeError("send_batch takes dicts with a 'body' key")
            data, ct = _encode_message(m["body"], m.get("content_type"))
            specs.append({"size": len(data), "content_type": ct,
                          "delay_seconds": m.get("delay_seconds") or delay_seconds})
            chunks.append(data)
        await _resource(self._t, "queue", self._binding, "send", {"messages": specs}, b"".join(chunks))

    def __repr__(self) -> str:
        return f"<Queue {self._binding}>"


class Service:
    """``env.<binding>`` for a service binding: another application on this host."""

    def __init__(self, binding: str, service: str, transport: Transport):
        self._binding = binding
        self._service = service
        self._t = transport

    async def fetch(self, request: Request) -> Response:
        if not isinstance(request, Request):
            raise TypeError("service.fetch expects a hoshiko.Request")
        meta, body = await self._t.call_service(self._binding, request)
        if meta.get("outcome") != "ok":
            raise BindingError(meta.get("error") or f"service {self._service!r} is unavailable")
        r = meta["response"]
        return Response(body, status=r["status"], headers=[tuple(h) for h in r["headers"]])

    def __repr__(self) -> str:
        return f"<Service {self._binding} -> {self._service}>"
