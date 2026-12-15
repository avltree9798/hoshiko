"""ASGI applications as entry points."""

from __future__ import annotations

import json

import pytest

from conftest import copy_app, run_cli


def test_asgi_app(servers, tmp_path):
    project = copy_app("asgi", tmp_path / "asgi")
    s = servers(["dev", str(project)]).start()
    status, headers, body = s.request("POST", "/a%20b/c?x=1&y=2", body=b"payload", headers={"X-Trace": "t"})
    assert status == 200
    data = json.loads(body)
    assert data == {
        "path": "/a b/c", "query": "x=1&y=2", "method": "POST", "echo": "payload", "started": True,
        "boot": "ok", "greeting": "hi", "headers": ["x-trace"],
    }
    assert s.json("POST", "/counters/blue")[2] == {"value": 1}
    assert s.json("POST", "/counters/blue")[2] == {"value": 2}


def test_asgi_repeated_response_headers(servers, tmp_path):
    import http.client

    project = copy_app("asgi", tmp_path / "asgi")
    s = servers(["dev", str(project)]).start()
    conn = http.client.HTTPConnection("127.0.0.1", s.port, timeout=30)
    conn.request("GET", "/")
    resp = conn.getresponse()
    resp.read()
    assert resp.msg.get_all("set-cookie") == ["a=1", "b=2"]


def test_failed_lifespan_fails_activation(servers, tmp_path):
    data = tmp_path / "data"
    good = copy_app("asgi", tmp_path / "good")
    broken = copy_app("asgi_broken", tmp_path / "broken")
    # Same app name (the legacy worker.toml of "good"), broken code.
    (broken / "hoshi.toml").write_text((good / "worker.toml").read_text())
    s = servers(["serve", "--data-dir", str(data)]).start()
    assert run_cli("deploy", str(good), "--data-dir", str(data), "--no-index").returncode == 0
    r = run_cli("deploy", str(broken), "--data-dir", str(data), "--no-index")
    assert r.returncode == 1 and "database unreachable" in r.stderr, r.stderr
    assert s.json("GET", "/")[2]["greeting"] == "hi"


def test_starlette_app(servers, tmp_path):
    pytest.importorskip("starlette")
    project = tmp_path / "star"
    project.mkdir()
    (project / "worker.toml").write_text('name = "star"\nentrypoint = "app:app"\ninterface = "asgi"\npython = "3.13"\n')
    (project / "requirements.lock").write_text("")
    (project / "app.py").write_text(
        "from starlette.applications import Starlette\n"
        "from starlette.responses import JSONResponse\n"
        "from starlette.routing import Route\n"
        "async def home(request):\n"
        "    body = await request.json()\n"
        "    return JSONResponse({'hello': body['name'], 'q': request.query_params.get('q')})\n"
        "app = Starlette(routes=[Route('/', home, methods=['POST'])])\n"
    )
    s = servers(["dev", str(project)]).start()
    status, _, body = s.json("POST", "/?q=1", body=b'{"name": "kitsune"}', headers={"content-type": "application/json"})
    assert status == 200 and body == {"hello": "kitsune", "q": "1"}
