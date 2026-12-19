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

    # Concurrent API reads must not race while saving the same session cookie.
    from concurrent.futures import ThreadPoolExecutor
    cookies = dict(owner.cookies)
    def parallel_status(_):
        client = Browser(s.admin_url)
        client.cookies = dict(cookies)
        return client.request("GET", "/console/api/status", headers={"accept": "application/json"})[0]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(parallel_status, range(24))) == [200] * 24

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

    assert grace.submit('/team', '/team/invites', {'note':'unauthorized'})[0] == 403
    assert grace.submit('/team', '/team/members/1/access', {'application':'*','capability':'*'})[0] == 403
    # Personal API tokens work with the CLI's --remote API.
    grace.submit("/tokens", "/tokens", {"label": "laptop"})
    api_token = re.search(r"(hsk_[\w-]+)", grace.request("GET", "/tokens")[2]).group(1)
    conn = http.client.HTTPConnection(urlsplit(s.admin_url).hostname, urlsplit(s.admin_url).port, timeout=30)
    conn.request("GET", "/api/status", headers={"authorization": f"Bearer {api_token}"})
    assert conn.getresponse().status == 200
    conn.close()

    from hoshiko.cli import management_request
    tokens = management_request(tmp_path/'data', {'op':'token_list'})['tokens']
    personal = next(t for t in tokens if t['name']=='u2.laptop')
    assert personal['policy'] == {'*':['read']}

    assert owner.submit('/team','/team/members/2/access',{'application':'*','capability':'none'})[0] == 302
    assert management_request(tmp_path/'data', {'op':'token_list'})['tokens'] == []
    member_status = json.loads(grace.request('GET','/console/api/status',headers={'accept':'application/json'})[2])
    assert not member_status['is_admin']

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


def test_environment_and_configuration_api(servers, tmp_path):
    from conftest import EXAMPLES
    s = _console(servers, tmp_path)
    browser = Browser(s.admin_url)
    data = tmp_path / "data"
    code = run_cli("console-setup", "--data-dir", str(data)).stdout.strip()
    browser.submit("/register", "/register", {"name":"Tester", "email":"test@example.test",
                   "password":"console test 123", "password_confirmation":"console test 123", "setup_code":code})
    assert run_cli("deploy", str(EXAMPLES / "counter"), "--data-dir", str(data), "--no-index").returncode == 0
    csrf = browser.csrf("/")
    headers = {"x-csrf-token":csrf, "accept":"application/json"}
    def api(method, path, body=None):
        status, _, response = browser.request(method, "/console/api" + path, json_body=body, headers=headers)
        return status, json.loads(response)
    status, result = api('POST','/platform/playground',{'payload':{'app':'counter-service','path':'/','method':'GET','body_base64':''}})
    assert status == 200, result
    fields = {"app":"counter-service", "name":"TOKEN", "value":"do-not-export-this"}
    assert browser.request("PUT", "/console/api/secrets", json_body=fields)[0] == 419
    assert api("PUT", "/secrets", fields)[0] == 200
    assert api("GET", "/secrets?app=counter-service")[1]["secrets"] == ["TOKEN"]
    status, snapshot = api("GET", "/configuration?app=counter-service")
    assert status == 200 and "do-not-export-this" not in json.dumps(snapshot)
    snapshot["configuration"]["kv_namespaces"] = [{"binding":"BINARY","id":"browser-binary"}]
    snapshot["configuration"]["vars"].update(ORIGIN="https://example.test", EMPTY="", SPACED="  keep whitespace  ")
    status, result = api("POST", "/configuration", {"app":"counter-service", "version":snapshot["version"], "configuration":snapshot["configuration"]})
    assert status == 200, result
    def done():
        result2 = api("GET", "/jobs/" + result["job"])[1]
        return result2 if result2["done"] else None
    assert wait_for(done, timeout=60)["ok"]
    assert api("GET", "/configuration?app=counter-service")[1]["configuration"]["vars"]["ORIGIN"] == "https://example.test"
    import base64
    binary=base64.b64encode(b'\xff'*(1024*1024)).decode()
    payload={'app':'counter-service','kind':'store','binding':'BINARY','args':{'key':'large'},'body_base64':binary,'action':'put'}
    status, result = api('POST','/platform/resources',{'payload':payload})
    assert status == 200, result
    status, result = api('POST','/platform/resources',{'payload':{'app':'counter-service','kind':'store','binding':'BINARY','args':{'key':'large'},'action':'get'}})
    assert status == 200 and result['body_base64'] == binary
    saved = api('GET','/configuration?app=counter-service')[1]['configuration']['vars']
    assert saved['EMPTY'] == '' and saved['SPACED'] == '  keep whitespace  '
    assert api("DELETE", "/secrets?app=counter-service&name=TOKEN")[0] == 200
    assert api("GET", "/metrics?app=counter-service&window=1h")[0] == 200
    assert api("GET", "/metrics?app=counter-service&version=bad")[0] == 400


def test_invite_can_only_be_claimed_once_under_concurrency(servers, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    s = _console(servers, tmp_path)
    data = tmp_path / "data"
    owner = Browser(s.admin_url)
    code = run_cli("console-setup", "--data-dir", str(data)).stdout.strip()
    status, headers, _ = owner.submit("/register", "/register", {
        "name": "Owner", "email": "owner@example.com", "password": "owner pass 123",
        "password_confirmation": "owner pass 123", "setup_code": code})
    assert status == 302 and headers["location"].endswith("/"), headers
    assert owner.submit("/team", "/team/invites", {"note": "shared"})[0] == 302
    link = re.search(r"(/register\?invite=[\w-]+)", owner.request("GET", "/team")[2]).group(1)
    invite = link.split("=", 1)[1]

    def register(i):
        browser = Browser(s.admin_url)
        return browser.submit(link, "/register", {
            "invite": invite, "name": f"User {i}", "email": f"user{i}@example.com",
            "password": "another pass 2", "password_confirmation": "another pass 2"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(register, range(2)))
    team = owner.request("GET", "/team")[2]
    registered = [i for i in range(2) if f"user{i}@example.com" in team]
    assert len(registered) == 1, (results, team)
