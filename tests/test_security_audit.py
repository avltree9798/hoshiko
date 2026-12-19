"""Regression tests for the security audit findings.

Each test reproduces one finding against the current implementation before the
fix: upload-ticket principal, console self-service tokens, proxy client IP,
request timeouts and connection caps, pre-extraction authorization, console
host environment, child environments, secret app names, token grant cleanup,
failed-login eviction, and release diff variable exposure.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import sqlite3
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from conftest import Server, copy_app, hoshiko_env, run_cli, wait_for
from hoshiko._admin import AdminError, AdminServer, _Request
from hoshiko._remote import pack_project
from hoshiko.cli import ManagementClientError, management_request
from test_admin import _admin, _call, _token


def _control_db(data: Path) -> sqlite3.Connection:
    return sqlite3.connect(data / "control" / "control.sqlite3")


def _poll_job(data: Path, job_id: str, timeout: float = 120) -> dict:
    return wait_for(lambda: (row if (row := management_request(data, {"op": "job_poll", "id": job_id}))["done"] else None),
                    timeout=timeout)


def _call_with_headers(url: str, method: str, path: str, token: str | None = None, body=None,
                       headers: dict | None = None):
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=120)
    hdrs = dict(headers or {})
    if token:
        hdrs["authorization"] = f"Bearer {token}"
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        hdrs["content-type"] = "application/json"
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


# ---------------------------------------------------------------- 1. upload ticket principal


def test_upload_ticket_deploy_checks_the_ticket_holders_deploy_capability(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data)
    project = copy_app("lab", tmp_path / "lab")
    assert run_cli("deploy", str(project), "--data-dir", str(data), "--no-index").returncode == 0
    management_request(data, {"op": "access_manage", "action": "set", "principal": "user:deployer",
                              "policy": {"lab": ["read", "deploy"]}})
    # A member with deploy on one app can get an upload ticket.
    ticket = management_request(data, {"op": "upload_ticket", "by": "d@example.test",
                                       "_principal": "user:deployer"})["url"].rsplit("/", 1)[-1]
    # The same ticket holder cannot deploy a different app by uploading its archive.
    other = copy_app("lab", tmp_path / "other")
    manifest = other / "hoshi.toml"
    manifest.write_text(manifest.read_text().replace('name = "lab"', 'name = "other"'))
    archive, _ = pack_project(other)
    status, _, body = _call(s.admin_url, "POST", f"/upload/{ticket}", body=archive)
    assert status == 200, body
    result = json.loads(body)
    job = _poll_job(data, result["job"])
    assert job["ok"] is False and "permission denied" in job["error"]

    # And the holder can still deploy the app they do have deploy access to.
    ticket = management_request(data, {"op": "upload_ticket", "by": "d@example.test",
                                       "_principal": "user:deployer"})["url"].rsplit("/", 1)[-1]
    archive, _ = pack_project(project)
    status, _, body = _call(s.admin_url, "POST", f"/upload/{ticket}", body=archive)
    assert status == 200, body
    result = json.loads(body)
    assert "job" in result, result
    job = _poll_job(data, result["job"])
    assert job["ok"] is True, job


# ---------------------------------------------------------------- 2. member self-service tokens


def test_member_can_manage_only_their_own_tokens_without_admin(servers, tmp_path):
    data = tmp_path / "data"
    servers(["serve", "--data-dir", str(data)]).start()
    management_request(data, {"op": "access_manage", "action": "set", "principal": "user:2",
                              "policy": {"notes": ["read"]}})
    created = management_request(data, {"op": "token_create", "name": "u2.laptop",
                                        "policy": {"notes": ["read"]}, "_principal": "user:2"})
    assert created["name"] == "u2.laptop" and created["token"].startswith("hsk_")
    with pytest.raises(ManagementClientError):
        management_request(data, {"op": "token_create", "name": "u3.evil",
                                  "policy": {"notes": ["read"]}, "_principal": "user:2"})
    with pytest.raises(ManagementClientError):
        management_request(data, {"op": "token_create", "name": "u2.admin",
                                  "policy": {"*": ["*"]}, "_principal": "user:2"})
    with pytest.raises(ManagementClientError):
        management_request(data, {"op": "token_create", "name": "u2.nopolicy", "_principal": "user:2"})
    with pytest.raises(ManagementClientError):
        management_request(data, {"op": "token_revoke", "name": "u3.other", "_principal": "user:2"})
    assert management_request(data, {"op": "token_revoke", "name": "u2.laptop",
                                     "_principal": "user:2"})["revoked"] == "u2.laptop"
    own = management_request(data, {"op": "access_manage", "action": "get", "principal": "user:2",
                                    "_principal": "user:2"})
    assert own["policy"] == {"notes": ["read"]}
    with pytest.raises(ManagementClientError):
        management_request(data, {"op": "access_manage", "action": "set", "principal": "user:2",
                                  "policy": {"*": ["*"]}, "_principal": "user:2"})


# ---------------------------------------------------------------- 3. proxy client IP


def test_client_ip_uses_forwarded_for_only_from_trusted_proxy():
    from hoshiko._admin import _client_ip

    assert _client_ip("127.0.0.1", {"x-forwarded-for": "203.0.113.5"}, {"127.0.0.1"}) == "203.0.113.5"
    assert _client_ip("127.0.0.1", {"x-forwarded-for": "198.51.100.1, 203.0.113.5"}, {"127.0.0.1"}) == "203.0.113.5"
    assert _client_ip("203.0.113.9", {"x-forwarded-for": "198.51.100.1"}, {"127.0.0.1"}) == "203.0.113.9"
    assert _client_ip("127.0.0.1", {}, {"127.0.0.1"}) == "127.0.0.1"


def test_admin_token_throttle_is_per_client_behind_a_trusted_proxy(servers, tmp_path, monkeypatch):
    monkeypatch.setenv("HOSHIKO_TRUSTED_PROXIES", "127.0.0.1")
    data = tmp_path / "data"
    s = _admin(servers, data)
    token = _token(data)
    for i in range(20):
        status, _, _ = _call_with_headers(s.admin_url, "GET", "/api/status", token=f"hsk_bad_{i}",
                                          headers={"x-forwarded-for": "203.0.113.7"})
        assert status == 401
    assert _call_with_headers(s.admin_url, "GET", "/api/status", token=token,
                              headers={"x-forwarded-for": "203.0.113.7"})[0] == 429
    # A different client behind the same trusted proxy is not locked out.
    assert _call_with_headers(s.admin_url, "GET", "/api/status", token=token,
                              headers={"x-forwarded-for": "203.0.113.8"})[0] == 200


# ---------------------------------------------------------------- 4. timeouts and connection cap


def test_admin_server_times_out_partial_requests_and_caps_connections():
    class StubSupervisor:
        pass

    async def timeout_case():
        srv = AdminServer(StubSupervisor(), "127.0.0.1", 0)
        srv.read_timeout = 0.1
        server = await asyncio.start_server(srv._handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        writer = None
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET /api/status HTTP/1.1\r\n")
            await writer.drain()
            started = time.monotonic()
            data = await asyncio.wait_for(reader.read(), 2)
            assert data == b"" and time.monotonic() - started < 1.5
        finally:
            if writer is not None:
                writer.close()
            server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 1)

    async def cap_case():
        srv = AdminServer(StubSupervisor(), "127.0.0.1", 0)
        srv.read_timeout = 5
        srv.max_connections = 1
        server = await asyncio.start_server(srv._handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        w1 = w2 = None
        try:
            r1, w1 = await asyncio.open_connection("127.0.0.1", port)
            w1.write(b"GET /api/status HTTP/1.1\r\n")
            await w1.drain()
            await asyncio.sleep(0.05)
            r2, w2 = await asyncio.open_connection("127.0.0.1", port)
            data = await asyncio.wait_for(r2.read(), 1)
            assert data == b""
        finally:
            for w in (w1, w2):
                if w is not None:
                    w.close()
            server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 1)

    asyncio.run(timeout_case())
    asyncio.run(cap_case())


def test_public_http_request_reads_time_out(monkeypatch):
    from hoshiko import _http
    from hoshiko._limits import Limits

    monkeypatch.setattr(_http, "READ_TIMEOUT", 0.1)
    seen: list[int] = []

    async def scenario():
        async def handler(reader, writer):
            try:
                await _http.read_request_with_continue(reader, writer, Limits(), "http", "localhost")
            except _http.HttpError as exc:
                seen.append(exc.status)
            finally:
                writer.close()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        writer = None
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET / HTTP/1.1\r\n")
            await writer.drain()
            started = time.monotonic()
            await asyncio.wait_for(reader.read(), 2)
            assert time.monotonic() - started < 1.5
        finally:
            if writer is not None:
                writer.close()
            server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 1)

    asyncio.run(scenario())
    assert seen == [408]


# ---------------------------------------------------------------- 5. authorize before side effects


def test_restricted_token_is_denied_before_upload_and_workspace_side_effects(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data)
    project = copy_app("lab", tmp_path / "lab")
    assert run_cli("deploy", str(project), "--data-dir", str(data), "--no-index").returncode == 0
    token = management_request(data, {"op": "token_create", "name": "reader",
                                      "policy": {"lab": ["read"]}})["token"]
    status, _, body = _call(s.admin_url, "POST", "/api/deploy", token=token, body=b"not an archive")
    assert status == 403 and b"permission denied" in body
    status, _, body = _call(s.admin_url, "POST", "/api/workspace/deploy", token=token, body={"app": "lab"})
    assert status == 403, body
    assert not (data / "workspaces").exists() or not any((data / "workspaces").iterdir())


# ---------------------------------------------------------------- 6. console ignores host env


def test_console_security_settings_ignore_host_environment(monkeypatch):
    pytest.importorskip("kitsune")
    import importlib
    import sys

    console = Path(__file__).resolve().parent.parent / "src" / "hoshiko" / "console"
    monkeypatch.syspath_prepend(str(console))
    monkeypatch.setenv("APP_DEBUG", "true")
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("APP_URL", "http://evil.example")
    monkeypatch.setenv("SESSION_DRIVER", "cookie")
    monkeypatch.setenv("SESSION_LIFETIME", "1")
    monkeypatch.setenv("SESSION_SECURE_COOKIE", "true")
    saved = {name: sys.modules.pop(name) for name in list(sys.modules)
             if name == "app" or name.startswith("app.")}
    import importlib.util

    def load(path: Path):
        spec = importlib.util.spec_from_file_location("audit_" + path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.config

    try:
        app_config = load(console / "config" / "app.py")
        session_config = load(console / "config" / "session.py")
        assert app_config["debug"] is False
        assert app_config["env"] == "production"
        assert app_config["url"] == "http://127.0.0.1:8788"
        assert session_config["driver"] == "database"
        assert session_config["lifetime"] == 720
        assert session_config["secure"] is False
    finally:
        for name in list(sys.modules):
            if name == "app" or name.startswith("app."):
                del sys.modules[name]
        sys.modules.update(saved)


# ---------------------------------------------------------------- 7. secrets out of child env


def test_child_process_environment_does_not_contain_app_secrets(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data)
    management_request(data, {"op": "token_create", "name": "ci"})
    project = tmp_path / "probe"
    project.mkdir()
    (project / "requirements.lock").write_text("")
    (project / "hoshi.toml").write_text('name = "probe"\nentrypoint = "app:fetch"\n')
    (project / "app.py").write_text(
        "import os\nfrom hoshiko import Response\n"
        "async def fetch(request, env):\n"
        "    return Response.json({'env': dict(os.environ)})\n")
    assert run_cli("deploy", str(project), "--data-dir", str(data), "--no-index").returncode == 0
    secret = "child-env-secret-9f3c2a"
    management_request(data, {"op": "secret_put", "app": "probe", "name": "TOKEN", "value": secret})
    status, _, payload = s.json("GET", "/", headers={"host": "probe.localhost"})
    assert status == 200, payload
    environ = payload["env"]
    assert "HOSHIKO_CHILD_CONFIG" not in environ
    assert secret not in json.dumps(environ)
    assert "HOSHIKO_CHILD_FDS" not in environ


# ---------------------------------------------------------------- 8. secret operations and app names


def test_secret_operations_validate_app_names_and_do_not_allocate_on_list(servers, tmp_path):
    data = tmp_path / "data"
    servers(["serve", "--data-dir", str(data)]).start()
    assert management_request(data, {"op": "secret_list", "app": "ghost"})["secrets"] == []
    conn = _control_db(data)
    try:
        names = [row[0] for row in conn.execute("SELECT name FROM applications")]
    finally:
        conn.close()
    assert "ghost" not in names
    with pytest.raises(ManagementClientError):
        management_request(data, {"op": "secret_put", "app": "Bad Name!", "name": "X", "value": "y"})
    with pytest.raises(ManagementClientError):
        management_request(data, {"op": "secret_list", "app": "Bad Name!"})
    # A valid name can still have secrets set before its first deploy.
    assert management_request(data, {"op": "secret_put", "app": "shop", "name": "KEY", "value": "v"})["name"] == "KEY"


# ---------------------------------------------------------------- 9. revoke removes grants


def test_revoking_a_token_removes_its_access_and_resource_grants(servers, tmp_path):
    data = tmp_path / "data"
    servers(["serve", "--data-dir", str(data)]).start()
    management_request(data, {"op": "token_create", "name": "scoped", "policy": {"lab": ["read"]}})
    conn = _control_db(data)
    conn.execute("INSERT OR REPLACE INTO resource_grants VALUES (?, ?, ?)",
                 ("res-x", "token:scoped", "read"))
    conn.commit()
    conn.close()
    management_request(data, {"op": "token_revoke", "name": "scoped"})
    conn = _control_db(data)
    try:
        assert conn.execute("SELECT count(*) FROM access_grants WHERE principal='token:scoped'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM resource_grants WHERE principal='token:scoped'").fetchone()[0] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------- 10. failed-login table eviction


def test_failed_login_table_evicts_oldest_instead_of_clearing_all():
    class Control:
        def token(self, token_id):
            return None

    class StubSupervisor:
        control = Control()

    srv = AdminServer(StubSupervisor(), "127.0.0.1", 0)
    now = time.monotonic()
    for i in range(10_000):
        srv._failures[f"peer-{i}"] = [now]
    srv._failures["peer-9999"] = [now] * 20
    with pytest.raises(AdminError) as exc:
        srv._authenticate(_Request("GET", "/api/status", {"authorization": "Bearer hsk_x_y"}, "new-peer"))
    assert exc.value.status == 401
    assert len(srv._failures) <= 10_000
    # A recent locked-out peer keeps its lockout; the oldest entry is dropped.
    assert "peer-0" not in srv._failures
    with pytest.raises(AdminError) as exc:
        srv._authenticate(_Request("GET", "/api/status", {"authorization": "Bearer hsk_x_y"}, "peer-9999"))
    assert exc.value.status == 429


# ---------------------------------------------------------------- 12. release diff hides vars


def test_release_diff_does_not_expose_manifest_variable_values(tmp_path):
    from hoshiko._release_api import changed_files

    before, after = tmp_path / "a", tmp_path / "b"
    before.mkdir()
    after.mkdir()
    (before / "hoshi.toml").write_text('[vars]\nKEY = "old-secret-var"\n')
    (after / "hoshi.toml").write_text('[vars]\nKEY = "new-secret-var"\n')
    (before / "app.py").write_text("x = 1\n")
    (after / "app.py").write_text("x = 2\n")
    changes = changed_files(before, after)
    paths = [c["path"] for c in changes]
    assert "app.py" in paths and "hoshi.toml" not in paths
    assert "new-secret-var" not in json.dumps(changes) and "old-secret-var" not in json.dumps(changes)
