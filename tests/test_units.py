"""Unit tests for manifest, SQL guard rails, migrations, identities and HTTP parsing."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from hoshiko import Request, Response, SqlError
from hoshiko._http import HttpError, read_request
from hoshiko._limits import Limits
from hoshiko._manifest import ManifestError, _validate
from hoshiko._migrations import Migration, MigrationError, checksum, pending, split_statements
from hoshiko._sql import Authorizer, SqlStorage
from hoshiko._storage import FileLock, identity_digest, validate_object_name

BASE = {"name": "app", "entrypoint": "app:fetch", "python": "3.13"}


def manifest(**extra):
    return _validate(dict(BASE, **extra), source="test")


def test_manifest_valid_bindings():
    m = manifest(
        durable_objects={"counters": {"class": "app:Counter", "namespace_id": "counters-v1"}},
        databases={"catalogue": {"database_id": "catalogue-v1", "migrations": "migrations/catalogue"}},
    )
    assert m.durable_objects["counters"].namespace_id == "counters-v1"
    assert m.databases["catalogue"].database_id == "catalogue-v1"


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"python": "3.12"}, "python"),
        ({"entrypoint": "app"}, "module:attribute"),
        ({"durable_objects": {"x": {"class": "a:B", "namespace_id": "n"}}, "databases": {"x": {"database_id": "d"}}}, "both"),
        ({"durable_objects": {"a": {"class": "a:B", "namespace_id": "n"}, "b": {"class": "a:C", "namespace_id": "n"}}}, "share"),
        ({"databases": {"d": {"database_id": "x", "migrations": "../escape"}}}, "relative"),
        ({"durable_objects": {"class": {"class": "a:B", "namespace_id": "n"}}}, "invalid binding"),
        ({"surprise": 1}, "unknown keys"),
    ],
)
def test_manifest_rejections(extra, message):
    with pytest.raises(ManifestError, match=message):
        manifest(**extra)


def test_identity_digest_is_length_prefixed():
    assert identity_digest("a", "bc", "d") != identity_digest("ab", "c", "d")
    assert identity_digest("app", "ns", "Blue") != identity_digest("app", "ns", "blue")
    assert len(identity_digest("app", "ns", "x")) == 64


def test_object_name_limits():
    assert validate_object_name("é" * 10, 1024)
    with pytest.raises(ValueError):
        validate_object_name("", 1024)
    with pytest.raises(ValueError):
        validate_object_name("x" * 1025, 1024)
    with pytest.raises(ValueError):
        validate_object_name("\udcff", 1024)
    with pytest.raises(TypeError):
        validate_object_name(b"bytes", 1024)


def _storage():
    conn = sqlite3.connect(":memory:", autocommit=True, cached_statements=0)
    auth = Authorizer()
    conn.set_authorizer(auth)
    conn.execute("BEGIN IMMEDIATE")
    return conn, SqlStorage(conn, auth, max_sql_length=1000, max_params=3)


@pytest.mark.parametrize(
    "sql",
    ["COMMIT", "ROLLBACK", "BEGIN", "SAVEPOINT s", "RELEASE s", "ATTACH ':memory:' AS x", "DETACH x",
     "PRAGMA journal_mode=DELETE", "PRAGMA synchronous=OFF", "CREATE TABLE _hoshiko_x (a)",
     "SELECT load_extension('x')"],
)
def test_sql_guard_rejects(sql):
    conn, sql_store = _storage()
    with pytest.raises((SqlError, sqlite3.Error)):
        sql_store.execute(sql)
    assert conn.in_transaction


def test_sql_guard_allows_normal_sql_and_invalidates():
    conn, db = _storage()
    db.execute("CREATE TABLE t (a, b)")
    db.execute("INSERT INTO t VALUES (?, ?)", (1, 2))
    cur = db.execute("SELECT a, b FROM t")
    assert db.execute("PRAGMA user_version").fetchone() == (0,)
    db.execute("PRAGMA user_version = 3")
    assert db.execute("PRAGMA table_info(t)").fetchall()
    with pytest.raises(SqlError):
        db.execute("SELECT ?, ?, ?, ?", (1, 2, 3, 4))
    with pytest.raises(SqlError):
        db.execute("SELECT 1 --" + "x" * 2000)
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute("SELECT 1; SELECT 2")
    db.invalidate()
    with pytest.raises(SqlError):
        cur.fetchone()
    with pytest.raises(SqlError):
        db.execute("SELECT 1")


def test_split_statements_keeps_triggers():
    sql = """
    -- comment
    CREATE TABLE a (x);
    CREATE TRIGGER t AFTER INSERT ON a BEGIN
        INSERT INTO a VALUES (1);
        SELECT 1;
    END;
    /* trailing */ INSERT INTO a VALUES (2)
    """
    parts = split_statements(sql)
    assert len(parts) == 3
    assert parts[1].startswith("CREATE TRIGGER") and parts[1].endswith("END;")
    with pytest.raises(MigrationError):
        split_statements("CREATE TRIGGER t AFTER INSERT ON a BEGIN SELECT 1;")


def _m(n, sql):
    return Migration(n, f"{n:04d}_m.sql", checksum(sql.encode()), sql)


def test_pending_migrations():
    m1, m2 = _m(1, "CREATE TABLE a (x);"), _m(2, "CREATE TABLE b (x);")
    assert pending([], [m1, m2], label="t") == [m1, m2]
    assert pending([(1, m1.name, m1.checksum)], [m1, m2], label="t") == [m2]
    with pytest.raises(MigrationError, match="edited"):
        pending([(1, m1.name, "0" * 64)], [m1, m2], label="t")
    with pytest.raises(MigrationError, match="sort before"):
        pending([(2, m2.name, m2.checksum)], [m1, m2], label="t")
    # A code rollback: the database is ahead of the files.
    assert pending([(1, m1.name, m1.checksum), (2, m2.name, m2.checksum)], [m1], label="t") == []


def test_file_lock_is_exclusive(tmp_path):
    a, b = FileLock(tmp_path / "x.lock"), FileLock(tmp_path / "x.lock")
    assert a.try_acquire()
    assert not b.try_acquire()
    assert not b.acquire(0.1)
    a.release()
    assert b.try_acquire()
    b.release()


def _parse(raw: bytes, limits=Limits()):
    async def go():
        reader = asyncio.StreamReader(limit=limits.max_header_bytes)
        reader.feed_data(raw)
        reader.feed_eof()
        return await read_request(reader, limits, "http", "localhost:1")

    return asyncio.run(go())


def test_http_parsing():
    req = _parse(b"POST /a?b=1 HTTP/1.1\r\nHost: h\r\nX-A: 1\r\nX-A: 2\r\nContent-Length: 3\r\n\r\nabc")
    assert req.url == "http://h/a?b=1" and req.body == b"abc" and req.keep_alive
    assert [v for k, v in req.headers if k == "X-A"] == ["1", "2"]
    req = _parse(b"POST / HTTP/1.1\r\nHost: h\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n")
    assert req.body == b"abcde"
    with pytest.raises(HttpError) as e:
        _parse(b"POST / HTTP/1.1\r\nContent-Length: 99999999\r\n\r\n")
    assert e.value.status == 413
    with pytest.raises(HttpError) as e:
        _parse(b"GET / HTTP/1.1\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n")
    assert e.value.status == 400


def test_request_response_api():
    r = Request("http://h/x?y=1", method="post", headers=[("A", "1"), ("a", "2")], body="hi")
    assert r.method == "POST" and r.path == "/x" and r.headers.get_all("a") == ["1", "2"]
    assert r.query_params == [("y", "1")]
    resp = Response.json({"a": 1}, status=201)
    assert resp.headers["content-type"] == "application/json" and resp.json_body() == {"a": 1}
    assert Response.text("x").headers["Content-Type"].startswith("text/plain")
    with pytest.raises(ValueError):
        Response(status=99)
    with pytest.raises(ValueError):
        Response(headers={"bad\nname": "x"})
