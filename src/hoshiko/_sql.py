"""Request-scoped SQL access for Durable Objects.

Hoshiko owns the connection and the transaction. Application SQL runs under a
SQLite authorizer that rejects transaction control, ATTACH/DETACH, unsafe
pragmas and access to Hoshiko's own metadata tables.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence

from ._sdk import SqlError

META_PREFIX = "_hoshiko_"

# Pragmas an application may use. Values: True if it may also be assigned.
_ALLOWED_PRAGMAS = {
    "user_version": True,
    "application_id": False,
    "data_version": False,
    "schema_version": False,
    "page_count": False,
    "page_size": False,
    "freelist_count": False,
    "table_info": False,
    "table_xinfo": False,
    "table_list": False,
    "index_list": False,
    "index_info": False,
    "index_xinfo": False,
    "foreign_key_list": False,
    "foreign_key_check": False,
    "integrity_check": False,
    "quick_check": False,
    "collation_list": False,
    "function_list": False,
    "pragma_list": False,
    "compile_options": False,
}

_DENY_ALWAYS = {
    sqlite3.SQLITE_TRANSACTION,
    sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_ATTACH,
    sqlite3.SQLITE_DETACH,
}

# Actions whose second argument names a table (indexes and triggers).
_ARG2_IS_TABLE = {
    sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_CREATE_TEMP_INDEX,
    sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
    sqlite3.SQLITE_CREATE_TRIGGER,
    sqlite3.SQLITE_DROP_INDEX,
    sqlite3.SQLITE_DROP_TEMP_INDEX,
    sqlite3.SQLITE_DROP_TEMP_TRIGGER,
    sqlite3.SQLITE_DROP_TRIGGER,
}


class Authorizer:
    """SQLite authorizer that is permissive only while Hoshiko itself runs SQL."""

    def __init__(self):
        self.app_mode = False
        self.read_only = False
        self.last_denial: str | None = None

    def _deny(self, reason: str) -> int:
        self.last_denial = reason
        return sqlite3.SQLITE_DENY

    def __call__(self, action, arg1, arg2, dbname, trigger):
        if not self.app_mode:
            return sqlite3.SQLITE_OK
        if self.read_only:
            if action == sqlite3.SQLITE_PRAGMA:
                name=(arg1 or '').lower()
                if name not in _ALLOWED_PRAGMAS or (arg2 is not None and name not in _TABLE_ARG_PRAGMAS):
                    return self._deny('read-only database grant forbids writes')
            elif action not in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION,sqlite3.SQLITE_RECURSIVE):
                return self._deny('read-only database grant forbids writes')
        if action in _DENY_ALWAYS:
            return self._deny("transaction control and ATTACH/DETACH are managed by Hoshiko")
        if action == sqlite3.SQLITE_PRAGMA:
            name = (arg1 or "").lower()
            assignable = _ALLOWED_PRAGMAS.get(name)
            if assignable is None or (arg2 is not None and not assignable and name not in _TABLE_ARG_PRAGMAS):
                return self._deny(f"PRAGMA {name} is not permitted")
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() == "load_extension":
            return self._deny("load_extension is not permitted")
        if isinstance(arg1, str) and arg1.lower().startswith(META_PREFIX) and action != sqlite3.SQLITE_FUNCTION:
            return self._deny("Hoshiko metadata tables are not accessible")
        if action in _ARG2_IS_TABLE and isinstance(arg2, str) and arg2.lower().startswith(META_PREFIX):
            return self._deny("Hoshiko metadata tables are not accessible")
        if dbname not in (None, "main", "temp"):
            return self._deny("only the object's own database is accessible")
        return sqlite3.SQLITE_OK


# Pragmas whose "argument" is a table or index name rather than an assignment.
_TABLE_ARG_PRAGMAS = {
    "table_info",
    "table_xinfo",
    "table_list",
    "index_list",
    "index_info",
    "index_xinfo",
    "foreign_key_list",
    "foreign_key_check",
    "integrity_check",
    "quick_check",
}


class SqlStorage:
    """The ``ctx.sql`` interface. Valid for one invocation only."""

    def __init__(self, conn: sqlite3.Connection, authorizer: Authorizer, *, max_sql_length: int, max_params: int):
        self._conn = conn
        self._auth = authorizer
        self._active = True
        self._max_sql_length = max_sql_length
        self._max_params = max_params

    def _check(self) -> None:
        if not self._active:
            raise SqlError("this SQL handle has expired; use self.ctx.sql inside the current invocation")

    def _check_statement(self, sql: str, params) -> None:
        self._check()
        if not isinstance(sql, str):
            raise TypeError("SQL must be a str")
        if len(sql) > self._max_sql_length:
            raise SqlError(f"SQL is {len(sql)} characters; the maximum is {self._max_sql_length}")
        if isinstance(params, (Mapping, Sequence)) and not isinstance(params, (str, bytes)):
            if len(params) > self._max_params:
                raise SqlError(f"{len(params)} parameters exceed the maximum of {self._max_params}")
        else:
            raise TypeError("SQL parameters must be a sequence or a mapping")

    def _run(self, fn, *args):
        self._auth.last_denial = None
        self._auth.app_mode = True
        try:
            return fn(*args)
        except sqlite3.DatabaseError as exc:
            if self._auth.last_denial:
                raise SqlError(self._auth.last_denial) from exc
            raise
        finally:
            self._auth.app_mode = False

    def execute(self, sql: str, params=()) -> "SqlCursor":
        self._check_statement(sql, params)
        cur = self._run(self._conn.execute, sql, params)
        return SqlCursor(self, cur)

    def executemany(self, sql: str, seq_of_params) -> "SqlCursor":
        self._check_statement(sql, ())
        rows = list(seq_of_params)
        for params in rows:
            self._check_statement(sql, params)
        cur = self._run(self._conn.executemany, sql, rows)
        return SqlCursor(self, cur)

    def transaction(self) -> "_Savepoint":
        """A nested transaction (savepoint) inside the invocation's transaction.

        ``with ctx.sql.transaction(): ...`` rolls back only its own writes if the
        block raises. The invocation's outer transaction is still Hoshiko's.
        """
        self._check()
        return _Savepoint(self)

    def invalidate(self) -> None:
        self._active = False
        self._conn = None


class _Savepoint:
    _counter = 0

    def __init__(self, sql: SqlStorage):
        _Savepoint._counter += 1
        self._sql = sql
        self._name = f"hoshiko_sp_{_Savepoint._counter}"

    def __enter__(self) -> SqlStorage:
        self._sql._check()
        self._sql._conn.execute(f"SAVEPOINT {self._name}")
        return self._sql

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._sql._check()
        conn = self._sql._conn
        if exc_type is not None:
            conn.execute(f"ROLLBACK TO {self._name}")
        conn.execute(f"RELEASE {self._name}")
        return False


class SqlCursor:
    """A cursor that becomes unusable once the invocation ends."""

    __slots__ = ("_sql", "_cur")

    def __init__(self, sql: SqlStorage, cur: sqlite3.Cursor):
        self._sql = sql
        self._cur = cur

    def _c(self) -> sqlite3.Cursor:
        self._sql._check()
        return self._cur

    def fetchone(self):
        return self._sql._run(self._c().fetchone)

    def fetchmany(self, size: int = 1):
        return self._sql._run(self._c().fetchmany, size)

    def fetchall(self):
        return self._sql._run(self._c().fetchall)

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    @property
    def description(self):
        return self._c().description

    @property
    def rowcount(self) -> int:
        return self._c().rowcount

    @property
    def lastrowid(self):
        return self._c().lastrowid
