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
