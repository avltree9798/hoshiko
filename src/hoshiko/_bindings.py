"""Bindings available to HTTP workers through ``env``."""

from __future__ import annotations

from typing import Any, Protocol

from ._sdk import Request, Response, delivery_error
from ._storage import validate_object_name


class Transport(Protocol):
    async def call_object(self, binding: str, name: str, request: Request) -> tuple[dict, bytes]: ...

    async def call_database(self, binding: str, op: str, statements: list[dict]) -> dict: ...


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

    def __repr__(self) -> str:
        return f"<ObjectHandle {self._ns._binding}:{self.name!r}>"


# ---------------------------------------------------------------- databases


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


class Database:
    """``env.<binding>`` for a shared SQLite database (D1-style)."""

    def __init__(self, binding: str, database_id: str, transport: Transport):
        self._binding = binding
        self._database_id = database_id
        self._transport = transport

    def prepare(self, sql: str) -> "PreparedStatement":
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("prepare() needs a non-empty SQL string")
        return PreparedStatement(self, sql, ())

    async def _call(self, op: str, statements: list["PreparedStatement"]) -> list[dict]:
        payload = [{"sql": s.sql, "params": [_encode_param(v) for v in s.params]} for s in statements]
        meta = await self._transport.call_database(self._binding, op, payload)
        if meta["outcome"] != "committed":
            raise delivery_error(meta["outcome"], meta.get("error") or meta["outcome"], meta.get("request_id"))
        return meta["result"]["results"]

    async def batch(self, statements: list["PreparedStatement"]) -> list["Result"]:
        """Run statements in order in one transaction; any failure rolls back all."""
        statements = list(statements)
        for s in statements:
            if not isinstance(s, PreparedStatement) or s.db is not self:
                raise ValueError("batch() statements must be prepared on this database")
        if not statements:
            return []
        return [Result(r) for r in await self._call("batch", statements)]

    def __repr__(self) -> str:
        return f"<Database {self._binding} ({self._database_id})>"


class Result:
    """Result of one statement: rows, affected-row count and last row id."""

    __slots__ = ("rows", "changes", "last_row_id")

    def __init__(self, raw: dict):
        self.rows = [_decode_row(r) for r in raw["rows"]]
        self.changes = raw["changes"]
        self.last_row_id = raw["last_row_id"]

    def __repr__(self) -> str:
        return f"<Result rows={len(self.rows)} changes={self.changes}>"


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

    async def first(self) -> dict | None:
        (r,) = await self.db._call("first", [self])
        return _decode_row(r["rows"][0]) if r["rows"] else None

    async def all(self) -> list[dict]:
        (r,) = await self.db._call("all", [self])
        return [_decode_row(row) for row in r["rows"]]

    async def run(self) -> int:
        """Execute one write; returns the affected-row count after commit."""
        (r,) = await self.db._call("run", [self])
        return r["changes"]

    def __repr__(self) -> str:
        return f"<PreparedStatement {self.sql!r}>"
