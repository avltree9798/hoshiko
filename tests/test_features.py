"""Development features: bindings, events, multi-app hosting, reload, secrets, tooling."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys

import pytest

from conftest import APPS, hoshiko_env, run_cli, wait_for

from hoshiko.testing import DevServer, DevServerError
from hoshiko._websocket import OP_BINARY, OP_CLOSE, OP_TEXT, encode_frame, parse_close, read_message

FEATURES = {"host": "features.test"}


@pytest.fixture
def apps(tmp_path):
    shutil.copytree(APPS / "features", tmp_path / "features")
    shutil.copytree(APPS / "backend", tmp_path / "backend")
    return tmp_path


@pytest.fixture
def server(apps):
    (apps / "features" / ".dev.vars").write_text('# local only\nDEV_ONLY="from dev vars"\nexport OTHER=1\n')
    s = DevServer(apps / "features", apps / "backend", data_dir=apps / "data", env=hoshiko_env())
    s.start()
    yield s
    s.stop()


def test_routing_by_host(server):
    assert server.get("/", headers=FEATURES).text() == "hello v1"
    assert server.get("/", headers={"host": "api.features.test"}).text() == "hello v1"
    assert server.get("/", headers={"host": "backend.test:8787"}).text() == "backend / from=-"
    r = server.get("/", headers={"host": "elsewhere.test"})
    assert r.status == 404
    status = server.status()
    assert {a["name"] for a in status["apps"]} == {"features", "backend"}
    assert status["active"] is None and status["ready"]


def test_service_binding(server):
    assert server.get("/service", headers=FEATURES).text() == "backend said: backend /hello from=features"


def test_kv_and_r2(server):
    assert server.put("/kv/user:1", body=b"alice", headers=FEATURES).text() == "ok"
    assert server.put("/kv/user:2", body=b"bob", headers=FEATURES).text() == "ok"
    assert server.get("/kv/user:1", headers=FEATURES).json() == {"value": "alice", "metadata": {"len": 5}}
    listed = server.get("/kv?prefix=user:", headers=FEATURES).json()
    assert [k["name"] for k in listed["keys"]] == ["user:1", "user:2"] and listed["list_complete"]
    server.delete("/kv/user:1", headers=FEATURES)
    assert server.get("/kv/user:1", headers=FEATURES).json() == {"value": None, "metadata": None}

    put = server.put("/files/docs/a.txt", body=b"file body", headers=FEATURES).json()
    assert put["size"] == 9
    got = server.get("/files/docs/a.txt", headers=FEATURES)
    assert got.status == 200 and got.body == b"file body" and got.headers["content-type"] == "text/plain"
    assert server.get("/files/missing", headers=FEATURES).status == 404


def test_streaming_response(server):
    r = server.get("/stream", headers=FEATURES)
    assert r.status == 200
    assert r.headers["transfer-encoding"] == "chunked"
    assert r.body == b"chunk0\nchunk1\nchunk2\n"


def test_queue_consumer_retries_and_dead_letters(server):
    server.post("/enqueue", json=[{"n": 1}, {"n": 2}, {"fail": True}], headers=FEATURES)

    def settled():
        events = server.get("/events", headers=FEATURES).json()
        queues = server.status()["queues"]
        return events if queues.get("jobs-dead") == 1 and "jobs" not in queues else None

    events = wait_for(settled, timeout=20)
    assert [e["detail"] for e in events if e["kind"] == "queue"] == ['{"n": 1}', '{"n": 2}']


def test_scheduled_trigger_and_d1_execute(server, apps):
    with pytest.raises(DevServerError, match="pass --app"):
        server.trigger_scheduled()
    assert server.trigger_scheduled(app="features") == {"app": "features", "cron": "*/5 * * * *"}
    events = server.get("/events", headers=FEATURES).json()
    assert events == [{"kind": "scheduled", "detail": "*/5 * * * *"}]

    results = server.execute_sql("store", "SELECT count(*) AS n FROM events; SELECT 'x' AS y", app="features")
    assert [r["rows"] for r in results] == [[{"n": 1}], [{"y": "x"}]]

    r = run_cli("d1", "execute", "store", "--app", "features", "--command", "SELECT kind FROM events",
                "--data-dir", str(apps / "data"))
    assert r.returncode == 0, r.stderr
    assert "| scheduled |" in r.stdout and "1 row(s)" in r.stdout
    r = run_cli("d1", "execute", "store", "--app", "features", "--command", "SELECT nope FROM events",
                "--data-dir", str(apps / "data"))
    assert r.returncode == 1 and "no such column" in r.stderr
    r = run_cli("trigger", "scheduled", "--app", "features", "--cron", "0 0 * * *", "--data-dir", str(apps / "data"))
    assert r.returncode == 0, r.stderr


def test_alarm_fires_and_retries(server):
    assert server.post("/timer/a", json={"delay_ms": 100}, headers=FEATURES).json()["alarm"] > 0
    assert server.post("/timer/b", json={"delay_ms": 100, "fail": True}, headers=FEATURES).status == 200
    wait_for(lambda: server.get("/timer/a", headers=FEATURES).json() == {"fired": 1, "alarm": None}, timeout=10)
    # The first attempt for b raises; the retry (two seconds later) succeeds.
    wait_for(lambda: server.get("/timer/b", headers=FEATURES).json() == {"fired": 1, "alarm": None}, timeout=15)


def test_secrets(server, apps):
    assert server.get("/secret", headers=FEATURES).json() == {"API_KEY": None, "DEV_ONLY": "from dev vars"}
    r = subprocess.run([sys.executable, "-m", "hoshiko", "secret", "put", "API_KEY", "--app", "features",
                        "--data-dir", str(apps / "data")], input="s3cret\n", text=True, capture_output=True,
                       env=hoshiko_env(), timeout=60)
    assert r.returncode == 0, r.stderr
    assert server.get("/secret", headers=FEATURES).json()["API_KEY"] == "s3cret"
    r = run_cli("secret", "list", "--app", "features", "--data-dir", str(apps / "data"))
    assert json.loads(r.stdout)["secrets"] == ["API_KEY"]
    r = run_cli("secret", "put", "CACHE", "--app", "features", "--data-dir", str(apps / "data"), input="x")
    assert r.returncode == 1 and "already a binding" in r.stderr
    r = run_cli("secret", "delete", "API_KEY", "--app", "features", "--data-dir", str(apps / "data"))
    assert r.returncode == 0, r.stderr
    assert server.get("/secret", headers=FEATURES).json()["API_KEY"] is None


def test_tail_streams_logs(server, apps):
    proc = subprocess.Popen([sys.executable, "-m", "hoshiko", "tail", "--json", "--search", "/kv/tailed",
                             "--data-dir", str(apps / "data")], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=hoshiko_env(), text=True)
    try:
        assert "tailing" in _readline(proc.stderr, 20)
        server.get("/kv/tailed", headers=FEATURES)
        server.get("/", headers=FEATURES)
        line = _readline(proc.stdout, 20)
        entry = json.loads(line)
        assert entry["msg"] == "http request" and entry["app"] == "features" and entry["path"] == "/kv/tailed"
    finally:
        proc.terminate()
        proc.wait(10)


def _readline(stream, timeout: float) -> str:
    import threading

    out: list[str] = []
    t = threading.Thread(target=lambda: out.append(stream.readline()), daemon=True)
    t.start()
    t.join(timeout)
    assert out, "no output in time"
    return out[0]


# ---------------------------------------------------------------- WebSockets


async def _ws_connect(port: int, host: str, protocol: str | None = None, path: str = "/ws"):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    key = base64.b64encode(os.urandom(16)).decode()
    extra = f"Sec-WebSocket-Protocol: {protocol}\r\n" if protocol else ""
    writer.write((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n{extra}\r\n").encode())
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    return reader, writer, head.decode()


async def _recv(reader, writer):
    return await asyncio.wait_for(read_message(reader, writer, 1 << 20, require_mask=False), 10)


def test_websocket_echo(server):
    async def go():
        reader, writer, head = await _ws_connect(server.port, "features.test", "echo")
        assert head.startswith("HTTP/1.1 101")
        assert "sec-websocket-protocol: echo" in head.lower()
        assert await _recv(reader, writer) == (OP_TEXT, b"ready")
        writer.write(encode_frame(OP_TEXT, b"hello", mask=True))
        assert await _recv(reader, writer) == (OP_TEXT, b"HELLO")
        writer.write(encode_frame(OP_BINARY, b"\x01\x02\x03", mask=True))
        assert await _recv(reader, writer) == (OP_BINARY, b"\x03\x02\x01")
        writer.write(encode_frame(OP_TEXT, b"close", mask=True))
        opcode, payload = await _recv(reader, writer)
        assert opcode == OP_CLOSE and parse_close(payload) == (4000, "bye")
        writer.close()

        # Client-initiated close.
        reader, writer, head = await _ws_connect(server.port, "features.test")
        assert await _recv(reader, writer) == (OP_TEXT, b"ready")
        writer.write(encode_frame(OP_CLOSE, b"\x03\xe8", mask=True))
        opcode, payload = await _recv(reader, writer)
        assert opcode == OP_CLOSE and parse_close(payload)[0] == 1000
        writer.close()

        # An app that does not accept the upgrade answers with a normal response.
        reader, writer, head = await _ws_connect(server.port, "backend.test")
        assert head.startswith("HTTP/1.1 200")
        writer.close()

    asyncio.run(go())


# ---------------------------------------------------------------- hot reload and the harness


def test_hot_reload(apps):
    project = apps / "features"
    with DevServer(project, data_dir=apps / "data", reload=True, env=hoshiko_env()) as s:
        assert s.get("/").text() == "hello v1"
        app_py = project / "app.py"
        app_py.write_text(app_py.read_text().replace('VERSION = "v1"', 'VERSION = "v2"'))
        wait_for(lambda: s.get("/").text() == "hello v2", timeout=20)
        # A broken edit keeps the last good version serving.
        app_py.write_text(app_py.read_text() + "\nraise RuntimeError('broken edit')\n")
        wait_for(lambda: "reload failed" in s.log(), timeout=20)
        assert s.get("/").text() == "hello v2"


def test_dev_server_errors(tmp_path):
    s = DevServer(tmp_path / "missing", data_dir=tmp_path / "data", startup_timeout=20, env=hoshiko_env())
    with pytest.raises(DevServerError, match="did not start"):
        s.start()
    with pytest.raises(DevServerError, match="not running"):
        s.get("/")


def test_pytest_fixture(tmp_path):
    test = tmp_path / "test_uses_fixture.py"
    test.write_text(
        "def test_it(hoshiko_dev):\n"
        f"    server = hoshiko_dev({str(APPS / 'backend')!r})\n"
        "    assert server.get('/x').text() == 'backend /x from=-'\n"
    )
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "hoshiko.pytest_plugin",
                        str(test)], capture_output=True, text=True, env=hoshiko_env(), cwd=tmp_path, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


def test_duplicate_app_names_rejected(apps):
    shutil.copytree(apps / "backend", apps / "backend2")
    r = run_cli("dev", str(apps / "backend"), str(apps / "backend2"), "--port", "0", "--data-dir",
                str(apps / "dup"), timeout=60)
    assert r.returncode == 1 and "both define application 'backend'" in r.stderr


# ---------------------------------------------------------------- examples


def test_notes_example_tests_pass(tmp_path):
    project = tmp_path / "notes"
    shutil.copytree(APPS.parent.parent / "examples" / "notes", project)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "hoshiko.pytest_plugin",
                        "tests"], capture_output=True, text=True, env=hoshiko_env(), cwd=project, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


def test_gateway_example(tmp_path):
    examples = APPS.parent.parent / "examples"
    for name in ("gateway", "notes"):
        shutil.copytree(examples / name, tmp_path / name)
    (tmp_path / "notes" / ".dev.vars").write_text('ADMIN_TOKEN="dev-token"\n')
    with DevServer(tmp_path / "gateway", tmp_path / "notes", data_dir=tmp_path / "data", env=hoshiko_env()) as s:
        created = s.post("/api/notes", json={"title": "Hi", "body": "hello there"})
        assert created.status == 201 and created.headers["x-served-by"] == "gateway"
        note = s.get("/api/notes/1").json()
        assert note["title"] == "Hi"
        assert s.get("/api/admin/stats", headers={"authorization": "Bearer dev-token"}).status == 200
        assert s.get("/", headers={"host": "notes.localhost"}).json() == {"site": "Hoshiko notes", "notes": 1}
        reminder = s.post("/api/notes/1/remind", json={"in_seconds": 0})
        assert reminder.status == 200 and reminder.json()["remind_at_ms"] > 0

        async def ws():
            reader, writer, head = await _ws_connect(s.port, "notes.localhost", path="/live")
            assert head.startswith("HTTP/1.1 101")
            assert await _recv(reader, writer) == (OP_TEXT, b"connected")
            writer.write(encode_frame(OP_TEXT, b"hi", mask=True))
            assert await _recv(reader, writer) == (OP_TEXT, b"HI")
            writer.close()

        asyncio.run(ws())


def test_rate_limit_binding(server):
    assert [server.get("/limited", headers=FEATURES).status for _ in range(3)] == [200, 200, 429]
    bindings = next(a for a in server.status()["apps"] if a["name"] == "features")["bindings"]
    assert bindings["ratelimits"]["LIMITER"]["simple"]["limit"] == 2


def test_generated_routes_with_configured_base_domain(apps):
    import re
    for name in ("features", "backend"):
        manifest = apps / name / "hoshi.toml"
        manifest.write_text(re.sub(r"^routes\s*=.*\n", "", manifest.read_text(), flags=re.MULTILINE))
    with DevServer(apps / "features", apps / "backend", data_dir=apps / "routing-data",
                   env=hoshiko_env({"HOSHIKO_BASE_DOMAIN": "apps.example.com",
                                    "HOSHIKO_PUBLIC_URL": "https://apps.example.com"}), http_workers=2) as server:
        assert server.get("/", headers={"host": "features.apps.example.com"}).text() == "hello v1"
        assert server.get("/", headers={"host": "backend.apps.example.com"}).text() == "backend / from=-"
        assert server.get("/", headers={"host": "unknown.apps.example.com"}).status == 404
        descriptions = {app["name"]: app for app in server.status()["apps"]}
        assert descriptions["features"]["default_url"] == "https://features.apps.example.com"
        assert [server.get("/limited", headers={"host": "features.apps.example.com"}).status
                for _ in range(3)] == [200, 200, 429]
