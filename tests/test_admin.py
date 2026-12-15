"""The admin server: tokens, remote deploys, the API and the dashboard."""

from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from conftest import copy_app, hoshiko_env, run_cli

from hoshiko._admin import AdminError, check_token, extract_project, new_token
from hoshiko._console_host import LogRing
from hoshiko._remote import pack_project
from hoshiko._storage import ControlDB


# ---------------------------------------------------------------- units


def _tar(entries: list[tarfile.TarInfo | tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for e in entries:
            if isinstance(e, tarfile.TarInfo):
                tf.addfile(e)
            else:
                info = tarfile.TarInfo(e[0])
                info.size = len(e[1])
                tf.addfile(info, io.BytesIO(e[1]))
    return buf.getvalue()


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_log_ring_returns_recent_entries_then_new_ones():
    ring = LogRing(size=10)
    assert ring.since(0, None) == {"entries": [], "last": 0}
    for i in range(1, 8):
        ring.entries.append((i, {"msg": str(i), "app": "hoshiko-console" if i == 3 else "a"}))
    first = ring.since(0, None, limit=3)
    assert [e["msg"] for e in first["entries"]] == ["5", "6", "7"] and first["last"] == 7
    assert [e["msg"] for e in ring.since(1, None)["entries"]] == ["2", "4", "5", "6", "7"]
    assert [e["msg"] for e in ring.since(1, "hoshiko-console")["entries"]] == ["3"]


def test_extract_accepts_a_dot_root(tmp_path):
    dot = tarfile.TarInfo(".")
    dot.type = tarfile.DIRTYPE
    root = extract_project(_tar([dot, ("./hoshi.toml", b"x"), ("./app.py", b"")]), tmp_path / "a")
    assert (root / "hoshi.toml").is_file()


def test_extract_finds_project_root(tmp_path):
    root = extract_project(_tar([("hoshi.toml", b"x"), ("app.py", b"")]), tmp_path / "a")
    assert root == tmp_path / "a"
    root = extract_project(_zip({"proj/hoshi.toml": b"x", "proj/app.py": b""}), tmp_path / "b")
    assert root == tmp_path / "b" / "proj"


@pytest.mark.parametrize("archive", [
    lambda: _tar([("../evil.py", b"x"), ("hoshi.toml", b"")]),
    lambda: _tar([("/etc/evil", b"x")]),
    lambda: _zip({"../evil.py": b"x", "hoshi.toml": b""}),
    lambda: _zip({"a/../../evil.py": b"x"}),
])
def test_extract_rejects_path_traversal(tmp_path, archive):
    with pytest.raises(AdminError):
        extract_project(archive(), tmp_path / "x")
    assert not (tmp_path / "evil.py").exists()


def test_extract_rejects_links_and_junk(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("hoshi.toml")
        info.external_attr = (0o120777) << 16  # a symbolic link
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(AdminError, match="only files"):
        extract_project(buf.getvalue(), tmp_path / "z")
    link = tarfile.TarInfo("hoshi.toml")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    with pytest.raises(AdminError, match="only files"):
        extract_project(_tar([link]), tmp_path / "a")
    with pytest.raises(AdminError) as exc:
        extract_project(b"not an archive", tmp_path / "b")
    assert exc.value.status == 415
    with pytest.raises(AdminError, match="no hoshi.toml"):
        extract_project(_tar([("deep/er/hoshi.toml", b"")]), tmp_path / "c")


def test_pack_leaves_out_local_files(tmp_path):
    project = tmp_path / "p"
    for rel in ("hoshi.toml", "app.py", ".dev.vars", ".env", ".git/config", ".venv/x.py", "pkg/__pycache__/a.pyc",
                "pkg/mod.py", ".hoshiko/control.db"):
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text("x")
    data, count = pack_project(project)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        names = sorted(tf.getnames())
    assert names == ["app.py", "hoshi.toml", "pkg/mod.py"]
    assert count == 3


def test_tokens_are_stored_as_digests(tmp_path):
    db = ControlDB(tmp_path / "control.db")
    token, token_id, digest = new_token()
    db.create_token("ci", token_id, digest)
    assert token.split("_", 2)[-1] not in json.dumps(db.conn.execute("SELECT * FROM admin_tokens").fetchall())
    assert check_token(db, token) == "ci"
    assert check_token(db, token[:-1] + ("A" if token[-1] != "A" else "B")) is None
    assert check_token(db, "hsk_nope_nope") is None
    assert check_token(db, "") is None
    with pytest.raises(ValueError):
        db.create_token("ci", "other", digest)
    assert db.revoke_token("ci")
    assert check_token(db, token) is None
    db.close()


# ---------------------------------------------------------------- server


def _admin(servers, data, *extra):
    s = servers(["serve", "--data-dir", str(data), "--admin", "127.0.0.1:0", *extra]).start()
    assert s.admin_url, s.log()
    return s


def _token(data, name="test") -> str:
    r = run_cli("token", "create", name, "--data-dir", str(data))
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _call(url: str, method: str, path: str, token: str | None = None, body: bytes | dict | None = None):
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=120)
    headers = {"authorization": f"Bearer {token}"} if token else {}
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        headers["content-type"] = "application/json"
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def _remote(admin_url: str, token: str, *args: str, timeout: float = 300) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "hoshiko", *args, "--remote", admin_url],
                          env=hoshiko_env({"HOSHIKO_TOKEN": token}), capture_output=True, text=True,
                          timeout=timeout)


def test_code_editor_is_bundled(servers, tmp_path):
    from importlib import resources

    from hoshiko._admin import MONACO_VERSION

    vs = resources.files("hoshiko").joinpath("dashboard", "monaco", "vs")
    for rel in ("loader.js", "editor/editor.main.js", "editor/editor.main.css", "base/worker/workerMain.js",
                "basic-languages/python/python.js"):
        assert vs.joinpath(*rel.split("/")).is_file(), rel
    assert MONACO_VERSION in vs.joinpath("editor", "editor.main.js").read_text()[:400]
    s = _admin(servers, tmp_path / "data")
    status, headers, body = _call(s.admin_url, "GET", "/monaco/vs/loader.js")
    assert status == 200 and headers["content-type"].startswith("text/javascript") and body
    assert "jsdelivr" not in headers["content-security-policy"]


def test_admin_requires_a_token(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data)
    status, headers, body = _call(s.admin_url, "GET", "/static/dashboard.js")
    assert status == 200 and b"/console/api" in body
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    # Every other page is the console hoshi: a sign-in redirect, or a "starting" page while it builds.
    status, headers, _ = _call(s.admin_url, "GET", "/")
    assert status in (302, 503) and "frame-ancestors 'none'" in headers["content-security-policy"]
    assert _call(s.admin_url, "GET", "/api/status")[0] == 401
    for path in ("/monaco/../_admin.py", "/monaco/vs/../../../_admin.py", "/monaco/vs/nope.js"):
        assert _call(s.admin_url, "GET", path)[0] == 404
    assert _call(s.admin_url, "GET", "/api/status", token="hsk_abc_def")[0] == 401
    token = _token(data)
    status, _, body = _call(s.admin_url, "GET", "/api/session", token=token)
    assert status == 200 and json.loads(body)["token"] == "test"
    assert run_cli("token", "revoke", "test", "--data-dir", str(data)).returncode == 0
    assert _call(s.admin_url, "GET", "/api/session", token=token)[0] == 401


def test_repeated_bad_tokens_are_throttled(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data)
    token = _token(data)
    codes = [_call(s.admin_url, "GET", "/api/status", token=f"hsk_bad_{i}")[0] for i in range(21)]
    assert codes[:20] == [401] * 20 and codes[20] == 429
    assert _call(s.admin_url, "GET", "/api/status", token=token)[0] == 429


def test_remote_deploy_secrets_and_rollback(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data)
    token = _token(data)
    project = copy_app("lab", tmp_path / "lab")
    (project / ".dev.vars").write_text("LOCAL_ONLY=1\n")

    r = _remote(s.admin_url, token, "deploy", str(project))
    assert r.returncode == 0, r.stderr + s.log()
    assert "uploading" in r.stderr and "version 1 is active" in r.stderr
    assert s.json("GET", "/impl")[2]["impl"] == "v1"
    assert not any((data / "deployments").rglob(".dev.vars"))
    assert not (data / "uploads").exists() or not any((data / "uploads").iterdir())

    (project / "impl.py").write_text('IMPL = "v2"\n')
    assert _remote(s.admin_url, token, "deploy", str(project)).returncode == 0
    assert s.json("GET", "/impl")[2]["impl"] == "v2"

    r = subprocess.run([sys.executable, "-m", "hoshiko", "secret", "put", "API_KEY", "--remote", s.admin_url],
                       env=hoshiko_env({"HOSHIKO_TOKEN": token}), input="s3cret", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = _remote(s.admin_url, token, "secret", "list")
    assert json.loads(r.stdout)["secrets"] == ["API_KEY"]

    r = _remote(s.admin_url, token, "d1", "execute", "store", "--command", "SELECT 1 AS one", "--json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)[0]["rows"] == [{"one": 1}]

    r = _remote(s.admin_url, token, "rollback")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"app": "lab", "version": 1, "previous": 2}
    assert s.json("GET", "/impl")[2]["impl"] == "v1"

    status = json.loads(_remote(s.admin_url, token, "status").stdout)
    assert status["active"]["version"] == 1 and status["active"]["secrets"] == ["API_KEY"]
    assert [d["status"] for d in status["deployments"]] == ["active", "ready"]

    r = _remote(s.admin_url, token, "rollback", "--version", "1")
    assert r.returncode == 1 and "already active" in r.stderr
    r = _remote(s.admin_url, "hsk_x_y", "status")
    assert r.returncode == 1 and "HTTP 401" in r.stderr


def test_dashboard_upload_rejects_bad_archives(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data, "--admin-max-upload", "1")
    token = _token(data)
    status, _, body = _call(s.admin_url, "POST", "/api/deploy", token=token,
                            body=_zip({"../x.py": b"", "hoshi.toml": b""}))
    assert status == 400 and b"unsafe path" in body
    parts = urlsplit(s.admin_url)
    with socket.create_connection((parts.hostname, parts.port), timeout=30) as sock:
        sock.sendall(f"POST /api/deploy HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n"
                     f"Content-Length: {2 * 1024 * 1024}\r\n\r\n".encode())
        assert sock.recv(100).startswith(b"HTTP/1.1 413")
    # A failed build streams its error and leaves no upload behind.
    status, _, body = _call(s.admin_url, "POST", "/api/deploy", token=token,
                            body=_tar([("hoshi.toml", b'name = "x"\n')]))
    assert status == 200
    final = json.loads(body.splitlines()[-1])
    assert final["t"] == "result" and final["ok"] is False
    assert not any((data / "uploads").iterdir())


def test_admin_refuses_plain_http_off_loopback(tmp_path):
    r = run_cli("serve", "--data-dir", str(tmp_path / "d"), "--admin", "0.0.0.0:0")
    assert r.returncode == 2 and "without TLS" in r.stderr


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl to make a certificate")
def test_admin_over_tls(servers, tmp_path):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True)
    data = tmp_path / "data"
    s = _admin(servers, data, "--admin-tls-cert", str(cert), "--admin-tls-key", str(key))
    assert s.admin_url.startswith("https://")
    token = _token(data)
    r = _remote(s.admin_url, token, "status")
    assert r.returncode == 1 and "TLS failed" in r.stderr
    r = _remote(s.admin_url, token, "status", "--cacert", str(cert))
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["ready"] is False


# ---------------------------------------------------------------- code editor workspace


def test_workspace_paths_are_confined(tmp_path):
    from hoshiko._workspace import Workspace, WorkspaceError

    src = tmp_path / "deploy"
    (src / "pkg").mkdir(parents=True)
    (src / "hoshi.toml").write_text("x")
    (src / "pkg" / "mod.py").write_text("y")
    os.chmod(src / "hoshi.toml", 0o444)  # deployments are read-only
    ws = Workspace(tmp_path / "ws")
    ws.reset(src, 3)
    assert ws.base_version == 3
    assert [f["path"] for f in ws.files()] == ["hoshi.toml", "pkg/mod.py"]
    ws.write("hoshi.toml", "edited")
    assert ws.read("hoshi.toml") == "edited" and (src / "hoshi.toml").read_text() == "x"
    for bad in ("../x", "/etc/passwd", "a/../../x", "", "__pycache__/x.py", ".venv/x"):
        with pytest.raises(WorkspaceError):
            ws.write(bad, "")
    (ws.src / "link").symlink_to(tmp_path)
    with pytest.raises(WorkspaceError, match="link"):
        ws.write("link/escape.py", "")
    assert not (tmp_path / "escape.py").exists()
    (ws.src / "blob.bin").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(WorkspaceError, match="not a text file"):
        ws.read("blob.bin")
    ws.write("new/dir/file.py", "z")
    ws.delete("new/dir/file.py")
    assert not (ws.src / "new").exists()


def test_edit_and_deploy_from_the_dashboard(servers, tmp_path):
    data = tmp_path / "data"
    s = _admin(servers, data)
    token = _token(data)
    project = copy_app("lab", tmp_path / "lab")
    assert run_cli("deploy", str(project), "--data-dir", str(data), "--no-index", timeout=300).returncode == 0

    status, _, body = _call(s.admin_url, "GET", "/api/workspace?app=lab", token=token)
    ws = json.loads(body)
    assert status == 200 and ws["base_version"] == ws["active_version"] == 1
    assert "impl.py" in [f["path"] for f in ws["files"]]
    status, _, body = _call(s.admin_url, "GET", "/api/workspace/file?app=lab&path=impl.py", token=token)
    assert json.loads(body)["content"] == 'IMPL = "v1"\n'
    assert _call(s.admin_url, "GET", "/api/workspace/file?app=lab&path=../../control/x", token=token)[0] == 400
    assert _call(s.admin_url, "GET", "/api/workspace?app=nope", token=token)[0] == 400

    status, _, _ = _call(s.admin_url, "PUT", "/api/workspace/file", token=token,
                         body={"app": "lab", "path": "impl.py", "content": 'IMPL = "from-editor"\n'})
    assert status == 200
    assert s.json("GET", "/impl")[2]["impl"] == "v1"  # saving does not deploy
    status, _, body = _call(s.admin_url, "POST", "/api/workspace/deploy", token=token, body={"app": "lab"})
    final = json.loads(body.splitlines()[-1])
    assert status == 200 and final["ok"], body
    assert final["result"]["version"] == 2
    assert s.json("GET", "/impl")[2]["impl"] == "from-editor"
    ws = json.loads(_call(s.admin_url, "GET", "/api/workspace?app=lab", token=token)[2])
    assert ws["base_version"] == ws["active_version"] == 2

    # A deploy from elsewhere leaves the workspace behind until it is reset.
    (project / "impl.py").write_text('IMPL = "v3"\n')
    assert run_cli("deploy", str(project), "--data-dir", str(data), "--no-index", timeout=300).returncode == 0
    ws = json.loads(_call(s.admin_url, "GET", "/api/workspace?app=lab", token=token)[2])
    assert (ws["base_version"], ws["active_version"]) == (2, 3)
    assert _call(s.admin_url, "POST", "/api/workspace/reset", token=token, body={"app": "lab"})[0] == 200
    body = _call(s.admin_url, "GET", "/api/workspace/file?app=lab&path=impl.py", token=token)[2]
    assert json.loads(body)["content"] == 'IMPL = "v3"\n'
    assert _call(s.admin_url, "GET", "/api/workspace?app=lab")[0] == 401


def test_old_kitsune_is_reported(monkeypatch):
    from importlib import metadata

    from hoshiko._console_host import old_kitsune

    monkeypatch.setattr(metadata, "version", lambda name: "0.2.0")
    assert "kitsune-framework>=0.3.0" in old_kitsune()
    monkeypatch.setattr(metadata, "version", lambda name: "0.3.1")
    assert old_kitsune() is None
