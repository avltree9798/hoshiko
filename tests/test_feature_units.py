"""Unit tests for cron parsing, the new manifest sections, resources, WebSockets and ASGI streaming."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from hoshiko import Request, Response
from hoshiko._asgi import AsgiAdapter
from hoshiko._cron import CronError, parse_cron
from hoshiko._manifest import Manifest, ManifestError, _validate
from hoshiko._resources import ResourceError, ResourceStore
from hoshiko._supervisor import read_dev_vars
from hoshiko._websocket import (
    OP_BINARY,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    WebSocket,
    WebSocketDisconnect,
    WebSocketError,
    encode_frame,
    read_message,
)

BASE = {"name": "app", "entrypoint": "app:fetch", "python": "3.13"}


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


# ---------------------------------------------------------------- cron


def test_cron_fields_and_aliases():
    c = parse_cron("*/15 9-17 * * mon-fri")
    assert c.matches(utc(2026, 12, 15, 9, 30))  # a Tuesday
    assert not c.matches(utc(2026, 12, 15, 9, 31))
    assert not c.matches(utc(2026, 12, 19, 9, 30))  # Saturday
    daily = parse_cron("@daily")
    assert daily.matches(utc(2026, 12, 15)) and not daily.matches(utc(2026, 12, 15, 0, 1))
    assert parse_cron("0 0 * * 7").matches(utc(2026, 12, 20))  # 7 is Sunday
    # Day-of-month and day-of-week restricted: either matches.
    either = parse_cron("0 0 1 * fri")
    assert either.matches(utc(2026, 12, 1)) and either.matches(utc(2026, 12, 18))
    assert parse_cron("0 12 * jan,jun *").next_after(utc(2026, 12, 15)) == utc(2027, 1, 1, 12, 0)


@pytest.mark.parametrize("bad", ["", "* * * *", "60 * * * *", "* * 0 * *", "*/0 * * * *", "5-1 * * * *",
                                 "@sometimes", "* * * foo *"])
def test_cron_rejects(bad):
    with pytest.raises(CronError):
        parse_cron(bad)


# ---------------------------------------------------------------- manifest


def test_manifest_new_sections_round_trip():
    m = _validate(dict(
        BASE,
        routes=["app.example.com", "*.app.example.com"],
        triggers={"crons": ["0 * * * *"], "handler": "jobs:tick"},
        kv_namespaces=[{"binding": "CACHE", "id": "cache-v1"}],
        r2_buckets={"FILES": {"bucket_name": "files-v1"}},
        queues={"producers": [{"binding": "JOBS", "queue": "jobs"}],
                "consumers": [{"queue": "jobs", "max_batch_size": 20, "dead_letter_queue": "jobs-dlq"}]},
        services=[{"binding": "AUTH", "service": "auth"}],
    ), source="test")
    assert m.crons == ("0 * * * *",) and m.scheduled_handler == "jobs:tick"
    assert m.kv_namespaces == {"CACHE": "cache-v1"} and m.r2_buckets == {"FILES": "files-v1"}
    assert m.queue_consumers["jobs"].max_batch_size == 20
    assert m.binding_names() >= {"CACHE", "FILES", "JOBS", "AUTH"}
    again = Manifest.from_dict(m.to_dict())
    assert again.to_dict() == m.to_dict()


@pytest.mark.parametrize("extra, message", [
    ({"routes": ["not a host!"]}, "routes"),
    ({"triggers": {"crons": ["nope"]}}, "triggers.crons"),
    ({"kv_namespaces": [{"binding": "A", "id": "x"}], "r2_buckets": [{"binding": "A", "bucket_name": "abc"}]},
     "more than once"),
    ({"r2_buckets": [{"binding": "B", "bucket_name": "UPPER"}]}, "buckets.B.bucket"),
    ({"buckets": [{"binding": "B", "bucket": "UPPER"}]}, "buckets.B.bucket"),
    ({"links": [{"binding": "S", "hoshi": "bad name"}]}, "links.S.hoshi"),
    ({"kura": {}, "durable_objects": {}}, "either"),
    ({"buckets": [{"binding": "B", "bucket": "abc", "bucket_name": "abc"}]}, "either"),
    ({"kura": {"x": {"class": "a:B", "namespace_id": "n"}}, "databases": {"x": {"database_id": "d"}}}, "a kura and a database"),
    ({"queues": {"consumers": [{"queue": "q", "max_batch_size": 500}]}}, "max_batch_size"),
    ({"queues": {"consumers": [{"queue": "q", "dead_letter_queue": "q"}]}}, "dead_letter_queue"),
    ({"services": [{"binding": "S", "service": "bad name"}]}, "application name"),
    ({"vars": {"CACHE": "x"}, "kv_namespaces": [{"binding": "CACHE", "id": "c"}]}, "CACHE"),
])
def test_manifest_new_sections_rejected(extra, message):
    with pytest.raises(ManifestError, match=message):
        _validate(dict(BASE, **extra), source="test")


def test_hoshiko_names_and_legacy_names_are_equivalent(tmp_path):
    new = _validate(dict(
        BASE,
        kura={"COUNTERS": {"class": "app:Counter", "namespace_id": "counters-v1"}},
        stores=[{"binding": "CACHE", "id": "cache-v1"}],
        buckets=[{"binding": "FILES", "bucket": "files-v1"}],
        links=[{"binding": "AUTH", "hoshi": "auth"}],
    ), source="hoshi.toml")
    old = _validate(dict(
        BASE,
        durable_objects={"COUNTERS": {"class": "app:Counter", "namespace_id": "counters-v1"}},
        kv_namespaces=[{"binding": "CACHE", "id": "cache-v1"}],
        r2_buckets=[{"binding": "FILES", "bucket_name": "files-v1"}],
        services=[{"binding": "AUTH", "service": "auth"}],
    ), source="worker.toml")
    assert new.to_dict() == old.to_dict()

    from hoshiko import Bucket, DurableObject, Kura, KVNamespace, Link, R2Bucket, Service, Store
    from hoshiko._manifest import load_manifest, manifest_path

    assert (Kura, Store, Bucket, Link) == (DurableObject, KVNamespace, R2Bucket, Service)
    (tmp_path / "worker.toml").write_text('name = "legacy"\nentrypoint = "app:fetch"\n')
    assert manifest_path(tmp_path).name == "worker.toml" and load_manifest(tmp_path).name == "legacy"
    (tmp_path / "hoshi.toml").write_text('name = "current"\nentrypoint = "app:fetch"\n')
    assert manifest_path(tmp_path).name == "hoshi.toml" and load_manifest(tmp_path).name == "current"
    with pytest.raises(ManifestError, match="needs a hoshi.toml"):
        load_manifest(tmp_path / "missing")


def test_dev_vars(tmp_path):
    path = tmp_path / ".dev.vars"
    path.write_text('# comment\nA=1\nexport B = "two words"\nC=\'single\'\nD="line\\nbreak"\n\n')
    assert read_dev_vars(path) == {"A": "1", "B": "two words", "C": "single", "D": "line\nbreak"}
    assert read_dev_vars(tmp_path / "missing") == {}
    path.write_text("not a pair\n")
    with pytest.raises(ManifestError, match="NAME=value"):
        read_dev_vars(path)


# ---------------------------------------------------------------- resources


def test_resource_store(tmp_path):
    store = ResourceStore(tmp_path)

    def run(kind, op, target, args=None, body=b""):
        return asyncio.run(store.run(kind, op, target, args or {}, body))

    run("kv", "put", "ns", {"key": "k", "type": "bytes", "metadata": {"a": 1}}, b"v")
    meta, data = run("kv", "get", "ns", {"key": "k"})
    assert data == b"v" and meta["metadata"] == {"a": 1}
    assert run("kv", "get", "other", {"key": "k"})[0] == {"found": False}
    with pytest.raises(ResourceError):
        run("kv", "put", "ns", {"key": "k", "expiration_ttl": 5}, b"v")
    with pytest.raises(ResourceError):
        run("kv", "nope", "ns")

    run("r2", "put", "bucket", {"key": "a/1"}, b"one")
    run("r2", "put", "bucket", {"key": "a/2"}, b"two")
    run("r2", "put", "bucket", {"key": "b"}, b"three")
    listed = run("r2", "list", "bucket", {"delimiter": "/"})[0]["result"]
    assert [o["key"] for o in listed["objects"]] == ["b"] and listed["delimited_prefixes"] == ["a/"]
    meta, data = run("r2", "get", "bucket", {"key": "b", "range": {"offset": 1, "length": 3}})
    assert data == b"hre"

    run("queue", "send", "q", {"messages": [{"size": 1}, {"size": 2, "delay_seconds": 60}]}, b"abc")
    leased = store.queue_lease("q", 10, 30)
    assert [m["body"] for m in leased] == [b"a"] and leased[0]["attempts"] == 1
    assert store.queue_lease("q", 10, 30) == []
    store.queue_settle([], {leased[0]["id"]: 0}, {})
    again = store.queue_lease("q", 10, 30)
    assert again[0]["attempts"] == 2
    store.queue_settle([], {}, {again[0]["id"]: "dlq"})
    assert store.queue_depths() == {"q": 1, "dlq": 1}
    with pytest.raises(ResourceError):
        run("queue", "send", "q", {"messages": []})
    store.close()


# ---------------------------------------------------------------- WebSockets


class _Writer:
    def __init__(self):
        self.data = bytearray()

    def write(self, b):
        self.data += b


def _reader(data: bytes) -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(data)
    r.feed_eof()
    return r


def test_websocket_codec():
    async def go():
        w = _Writer()
        frames = (encode_frame(OP_PING, b"p", mask=True)
                  + bytes([OP_TEXT, 0x80 | 2]) + b"\0\0\0\0" + b"he"  # unfinished text frame
                  + bytes([0x80, 0x80 | 3]) + b"\0\0\0\0" + b"llo")  # final continuation
        assert await read_message(_reader(frames), w, 100) == (OP_TEXT, b"hello")
        assert bytes(w.data) == encode_frame(OP_PONG, b"p")
        with pytest.raises(WebSocketError, match="masked"):
            await read_message(_reader(encode_frame(OP_TEXT, b"x")), w, 100)
        with pytest.raises(WebSocketError, match="too big"):
            await read_message(_reader(encode_frame(OP_BINARY, b"x" * 200, mask=True)), w, 100)
        with pytest.raises(WebSocketError, match="UTF-8"):
            await read_message(_reader(encode_frame(OP_TEXT, b"\xff", mask=True)), w, 100)
        big = encode_frame(OP_BINARY, b"y" * 70000, mask=True)
        assert (await read_message(_reader(big), w, 1 << 20))[1] == b"y" * 70000

    asyncio.run(go())


def test_websocket_object():
    async def go():
        sent = []

        async def send(h, b):
            sent.append((h, b))

        ws = WebSocket(None, send)
        ws._deliver(True, b"hi")
        ws._deliver(False, b"\x00")
        assert [m async for m in _take(ws, 2)] == ["hi", b"\x00"]
        await ws.send_json({"a": 1})
        ws._disconnected(1001, "gone")
        with pytest.raises(WebSocketDisconnect):
            await ws.receive()
        with pytest.raises(WebSocketDisconnect):
            await ws.send("late")
        assert sent == [({"t": "ws_send", "text": True}, b'{"a":1}')]

    asyncio.run(go())


async def _take(ws, n):
    for _ in range(n):
        yield await ws.receive()


# ---------------------------------------------------------------- ASGI streaming and WebSockets


def test_asgi_streaming_response():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        for i in range(3):
            await send({"type": "http.response.body", "body": f"{i}".encode(), "more_body": True})
        await send({"type": "http.response.body", "body": b"!", "more_body": False})

    async def go():
        adapter = AsgiAdapter(app, None, 1 << 20)
        response = await adapter(Request("http://x/"), None)
        assert response.body_stream is not None
        return b"".join([c async for c in response.body_stream])

    assert asyncio.run(go()) == b"012!"


def test_asgi_buffered_response_limit():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"x" * 100})

    with pytest.raises(Exception, match="exceeds"):
        asyncio.run(AsgiAdapter(app, None, 10)(Request("http://x/"), None))


def test_asgi_websocket():
    async def app(scope, receive, send):
        assert scope["type"] == "websocket" and scope["scheme"] == "ws"
        assert (await receive())["type"] == "websocket.connect"
        await send({"type": "websocket.accept", "subprotocol": "chat"})
        message = await receive()
        await send({"type": "websocket.send", "text": message["text"] + "!"})
        assert (await receive())["type"] == "websocket.disconnect"

    async def go():
        frames = []

        async def send_frame(h, b):
            frames.append((h, b))

        ws = WebSocket(None, send_frame)
        ws._deliver(True, b"hey")

        async def send_then_close(h, b):
            await send_frame(h, b)
            if h["t"] == "ws_send":
                ws._disconnected(1000, "")

        ws._send = send_then_close
        request = Request("http://x/ws", headers={"sec-websocket-protocol": "chat"})
        await AsgiAdapter(app, None, 100).websocket(request, None, "rid", ws, send_frame)
        return frames

    frames = asyncio.run(go())
    assert frames[0][0] == {"t": "ws_accept", "protocol": "chat", "headers": []}
    assert frames[1] == ({"t": "ws_send", "text": True}, b"hey!")


def test_asgi_websocket_rejected():
    async def app(scope, receive, send):
        await receive()
        await send({"type": "websocket.close", "code": 1008})

    async def go():
        frames = []

        async def send_frame(h, b):
            frames.append((h, b))

        ws = WebSocket(None, send_frame)
        await AsgiAdapter(app, None, 100).websocket(Request("http://x/ws"), None, "rid", ws, send_frame)
        return frames

    frames = asyncio.run(go())
    assert frames[0][0]["t"] == "ws_reject" and frames[0][0]["response"]["status"] == 403


def test_response_stream_validation():
    with pytest.raises(TypeError):
        Response.stream(b"bytes are not chunks")
    r = Response.stream(iter([b"a"]))
    assert r.body == b"" and "streamed" in repr(r)


def test_management_command_without_server_explains_how_to_start_one(tmp_path):
    from hoshiko.cli import ManagementClientError, management_request

    with pytest.raises(ManagementClientError) as excinfo:
        management_request(tmp_path, {"op": "status"})
    message = str(excinfo.value)
    assert "hoshiko serve --data-dir" in message
    assert "hoshiko dev" in message


def test_validation_explains_missing_packages(tmp_path):
    import sys
    from pathlib import Path

    import hoshiko
    from hoshiko._build import BuildError, validate
    from hoshiko._manifest import load_manifest

    (tmp_path / "hoshi.toml").write_text('name = "missing"\nentrypoint = "app:App"\n')
    (tmp_path / "app.py").write_text("import not_a_locked_package\n")
    runtime = Path(hoshiko.__file__).resolve().parent.parent
    with pytest.raises(BuildError) as excinfo:
        asyncio.run(validate(sys.executable, runtime, tmp_path, load_manifest(tmp_path)))
    message = str(excinfo.value)
    assert "not_a_locked_package" in message
    assert "requirements.lock" in message and "uv pip compile" in message
