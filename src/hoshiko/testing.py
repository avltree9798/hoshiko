"""Run a project under ``hoshiko dev`` from tests.

    from hoshiko.testing import DevServer

    def test_home(tmp_path):
        with DevServer(".", data_dir=tmp_path / "data") as server:
            response = server.get("/")
            assert response.status == 200
            assert response.text() == "Hello from Hoshiko"

The server is a real supervisor with its own worker and executor processes,
so tests exercise exactly what ``hoshiko dev`` serves. With pytest, the
``hoshiko_dev`` fixture (see :mod:`hoshiko.pytest_plugin`) starts servers and
stops them after the test.
"""

from __future__ import annotations

import http.client
import json as _json
import os
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

__all__ = ["DevServer", "TestResponse", "DevServerError"]


class DevServerError(RuntimeError):
    pass


class TestResponse:
    """A response read by :class:`DevServer`."""

    __test__ = False  # not a pytest test class

    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
        self.status = status
        self.headers = {k.lower(): v for k, v in headers}
        self.body = body

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding)

    def json(self) -> Any:
        return _json.loads(self.body)

    def __repr__(self) -> str:
        return f"<TestResponse {self.status} ({len(self.body)} bytes)>"


class DevServer:
    """``hoshiko dev`` on a free loopback port, for the length of a test."""

    def __init__(
        self,
        *projects: str | os.PathLike,
        data_dir: str | os.PathLike | None = None,
        env: Mapping[str, str] | None = None,
        reload: bool = False,
        http_workers: int = 1,
        executors: int = 1,
        startup_timeout: float = 60.0,
        log_path: str | os.PathLike | None = None,
    ):
        self.projects = [Path(p).resolve() for p in (projects or (".",))]
        self._tmp: tempfile.TemporaryDirectory | None = None
        if data_dir is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="hoshiko-test-")
            data_dir = self._tmp.name
        self.data_dir = Path(data_dir).resolve()
        self.env = dict(env or {})
        self.reload = reload
        self.http_workers = http_workers
        self.executors = executors
        self.startup_timeout = startup_timeout
        self.log_path = Path(log_path) if log_path else self.data_dir.parent / f"{self.data_dir.name}.log"
        self.proc: subprocess.Popen | None = None
        self.url = ""
        self.port = 0

    # ------------------------------------------------------------ lifecycle

    def start(self) -> "DevServer":
        if self.proc is not None:
            raise DevServerError("the server is already running")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        args = [sys.executable, "-m", "hoshiko", "dev", *map(str, self.projects), "--port", "0",
                "--data-dir", str(self.data_dir), "--http-workers", str(self.http_workers),
                "--executors", str(self.executors)]
        if not self.reload:
            args.append("--no-reload")
        env = dict(os.environ, **self.env)
        self._log = open(self.log_path, "ab")
        self.proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=self._log,
                                     start_new_session=True)
        found: list[str] = []

        def read() -> None:
            for raw in self.proc.stdout:
                line = raw.decode(errors="replace")
                if "listening on" in line:
                    found.append(line.strip().rsplit(" ", 1)[-1])
                    return

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(self.startup_timeout)
        if not found:
            self.stop()
            raise DevServerError(f"hoshiko dev did not start; log:\n{self.log()}")
        self.url = found[0]
        self.port = urlsplit(self.url).port or 0
        return self

    def stop(self, timeout: float = 30.0) -> int | None:
        if self.proc is None:
            return None
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        code = self.proc.returncode
        self.proc = None
        self._log.close()
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None
        return code

    def __enter__(self) -> "DevServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def log(self) -> str:
        try:
            return self.log_path.read_text(errors="replace")[-20000:]
        except FileNotFoundError:
            return ""

    # ------------------------------------------------------------ requests

    def fetch(self, method: str, path: str = "/", *, body: bytes | str | None = None, json: Any = None,
              headers: Mapping[str, str] | None = None, host: str | None = None,
              timeout: float = 60.0) -> TestResponse:
        """Send one request. ``host`` sets the Host header, to reach one of several apps."""
        if self.proc is None:
            raise DevServerError("the server is not running; call start() or use it as a context manager")
        hdrs = dict(headers or {})
        if json is not None:
            body = _json.dumps(json)
            hdrs.setdefault("content-type", "application/json")
        if isinstance(body, str):
            body = body.encode("utf-8")
        if host:
            hdrs["host"] = host
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            return TestResponse(resp.status, resp.getheaders(), resp.read())
        finally:
            conn.close()

    def get(self, path: str = "/", **kw) -> TestResponse:
        return self.fetch("GET", path, **kw)

    def post(self, path: str = "/", **kw) -> TestResponse:
        return self.fetch("POST", path, **kw)

    def put(self, path: str = "/", **kw) -> TestResponse:
        return self.fetch("PUT", path, **kw)

    def delete(self, path: str = "/", **kw) -> TestResponse:
        return self.fetch("DELETE", path, **kw)

    # ------------------------------------------------------------ management

    def manage(self, request: dict) -> dict:
        from .cli import ManagementClientError, management_request

        try:
            return management_request(self.data_dir, request)
        except ManagementClientError as exc:
            raise DevServerError(str(exc)) from None

    def trigger_scheduled(self, cron: str | None = None, *, app: str | None = None) -> dict:
        """Run the ``scheduled`` handler now; raises :class:`DevServerError` if it fails."""
        return self.manage({"op": "trigger_scheduled", "cron": cron, "app": app})

    def execute_sql(self, database: str, sql: str, *, app: str | None = None) -> list[dict]:
        """Run SQL against a database binding (like ``hoshiko d1 execute``) and return the results."""
        return self.manage({"op": "db_execute", "database": database, "sql": sql, "app": app})["results"]

    def status(self) -> dict:
        return self.manage({"op": "status"})
