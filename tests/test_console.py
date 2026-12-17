"""The dashboard hoshi: accounts in D1, sign-up by invite, and its API to the server.

Needs Kitsune (``pip install 'hoshiko[console]'``); CI's frameworks job runs it.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import re
from urllib.parse import urlencode, urlsplit

import pytest

from conftest import run_cli, wait_for

pytestmark = pytest.mark.skipif(importlib.util.find_spec("kitsune") is None, reason="Kitsune is not installed")


class Browser:
    """Just enough of a browser: cookies, redirects not followed, form posts with the CSRF token."""

    def __init__(self, url: str):
        parts = urlsplit(url)
        self.host, self.port = parts.hostname, parts.port
        self.cookies: dict[str, str] = {}

    def request(self, method: str, path: str, form: dict | None = None, json_body: dict | None = None,
                headers: dict | None = None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=120)
        hdrs = dict(headers or {})
        if self.cookies:
            hdrs["cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        body = None
        if form is not None:
            body = urlencode(form).encode()
            hdrs["content-type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            body = json.dumps(json_body).encode()
            hdrs["content-type"] = "application/json"
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            for k, v in resp.getheaders():
                if k.lower() == "set-cookie":
                    name, _, rest = v.partition("=")
                    self.cookies[name] = rest.split(";", 1)[0]
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read().decode()
        finally:
            conn.close()

    def csrf(self, path: str) -> str:
        status, _, page = self.request("GET", path)
        assert status == 200, (status, page[:500])
        return re.search(r'name="_token" value="([^"]+)"', page).group(1)

    def submit(self, page: str, action: str, fields: dict):
        return self.request("POST", action, form={"_token": self.csrf(page), **fields})


def _console(servers, tmp_path):
    s = servers(["serve", "--data-dir", str(tmp_path / "data"), "--admin", "127.0.0.1:0"]).start()

    def up():
        status, _, _ = Browser(s.admin_url).request("GET", "/login")
        return status in (200, 302)

    wait_for(up, timeout=180, interval=0.5)
    return s


def test_owner_signs_up_then_invites(servers, tmp_path, monkeypatch):
    # The server's environment reaches every hoshi; a stray empty APP_KEY must not hide the console's key.
    monkeypatch.setenv("APP_KEY", "")
    s = _console(servers, tmp_path)
    owner = Browser(s.admin_url)
    status, headers, _ = owner.request("GET", "/")
    assert status == 302 and headers["location"].endswith("/login")
    status, headers, _ = owner.request("GET", "/login")
    assert status == 302 and headers["location"].endswith("/register")  # no accounts yet

    # A form without the CSRF token is refused.
    assert owner.request("POST", "/register", form={"name": "x"})[0] == 419
    fields = {
        "name": "Ada", "email": "Ada@Example.com", "password": "correct horse 1",
        "password_confirmation": "correct horse 1"}
    status, headers, _ = owner.submit("/register", "/register", fields)
    assert status == 302 and headers["location"].endswith("/register")
    assert "Enter a valid dashboard setup code" in owner.request("GET", "/register")[2]

    setup_args = ("console-setup", "--data-dir", str(tmp_path / "data"))
    previous, setup = run_cli(*setup_args), run_cli(*setup_args)
    assert previous.returncode == setup.returncode == 0, (previous.stderr, setup.stderr)
    status, headers, _ = owner.submit("/register", "/register", dict(fields, setup_code=previous.stdout.strip()))
    assert status == 302 and headers["location"].endswith("/register")

    status, headers, _ = owner.submit("/register", "/register", dict(fields, setup_code=setup.stdout.strip()))
    assert status == 302 and headers["location"].endswith("/"), headers
    status, _, page = owner.request("GET", "/")
    assert status == 200 and "ada@example.com" in page and "owner" in page
    assert run_cli(*setup_args).returncode == 1

    # The dashboard API speaks to the server, with the session and the CSRF header.
    status, _, body = owner.request("GET", "/console/api/status", headers={"accept": "application/json"})
    assert status == 200 and json.loads(body)["apps"] == []
    token = owner.csrf("/team")
    status, _, body = owner.request("POST", "/console/api/upload-ticket", json_body={},
                                    headers={"x-csrf-token": token, "accept": "application/json"})
    assert status == 200 and json.loads(body)["url"].startswith("/upload/")

    # A second sign-up needs an invite.
    stranger = Browser(s.admin_url)
    status, _, page = stranger.request("GET", "/register")
    assert status == 200 and "needs an invite link" in page
    status, _, _ = stranger.request("POST", "/register", form={
        "_token": re.search(r'name="csrf-token" content="([^"]+)"', page).group(1),
        "name": "Eve", "email": "eve@example.com", "password": "0123456789x", "password_confirmation": "0123456789x"})
    assert status == 302
    assert "eve@example.com" not in owner.request("GET", "/team")[2]

    owner.submit("/team", "/team/invites", {"note": "Grace"})
    link = re.search(r"(/register\?invite=[\w-]+)", owner.request("GET", "/team")[2]).group(1)
    grace = Browser(s.admin_url)
    status, headers, _ = grace.submit(link, "/register", {
        "invite": link.split("=", 1)[1], "name": "Grace", "email": "grace@example.com",
        "password": "another pass 2", "password_confirmation": "another pass 2"})
    assert status == 302 and headers["location"].endswith("/")
    team = owner.request("GET", "/team")[2]
    assert "grace@example.com" in team and "Grace" in team
    assert "not valid" in Browser(s.admin_url).request("GET", link)[2]  # used once

    # Personal API tokens work with the CLI's --remote API.
    grace.submit("/tokens", "/tokens", {"label": "laptop"})
    api_token = re.search(r"(hsk_[\w-]+)", grace.request("GET", "/tokens")[2]).group(1)
    conn = http.client.HTTPConnection(urlsplit(s.admin_url).hostname, urlsplit(s.admin_url).port, timeout=30)
    conn.request("GET", "/api/status", headers={"authorization": f"Bearer {api_token}"})
    assert conn.getresponse().status == 200
    conn.close()

    # Wrong passwords are refused, then throttled.
    intruder = Browser(s.admin_url)
    for _ in range(5):
        status, _, _ = intruder.submit("/login", "/login", {"email": "ada@example.com", "password": "wrong password"})
        assert status == 302
    intruder.submit("/login", "/login", {"email": "ada@example.com", "password": "correct horse 1"})
    assert "Too many attempts" in intruder.request("GET", "/login")[2]
    assert intruder.request("GET", "/")[0] == 302  # still signed out

    # Signing out ends the session.
    owner.submit("/team", "/logout", {})
    assert owner.request("GET", "/")[0] == 302
