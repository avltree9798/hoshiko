"""Test harness: run real Hoshiko supervisors as subprocesses."""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
APPS = Path(__file__).resolve().parent / "apps"
EXAMPLES = ROOT / "examples"

sys.path.insert(0, str(SRC))


def hoshiko_env(extra: dict | None = None, faults: dict | None = None) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("HOSHIKO_TEST_FAULTS", None)
    if faults:
        env["HOSHIKO_TEST_FAULTS"] = json.dumps(faults)
    if extra:
        env.update(extra)
    return env


def run_cli(*args: str, timeout: float = 180, faults: dict | None = None, input: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "hoshiko", *args],
        env=hoshiko_env(faults=faults),
        capture_output=True,
        text=True,
        timeout=timeout,
        input=input,
    )


class Server:
    """A ``hoshiko dev`` or ``hoshiko serve`` process."""

    def __init__(self, args: list[str], log_path: Path, faults: dict | None = None, cwd: Path | None = None):
        self.args = args
        self.log_path = log_path
        self.faults = faults
        self.cwd = cwd
        self.proc: subprocess.Popen | None = None
        self.url = ""
        self.port = 0
        self.admin_url = ""

    def start(self, timeout: float = 60) -> "Server":
        self.log_fh = open(self.log_path, "ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "hoshiko", *self.args, "--port", "0"],
            env=hoshiko_env(faults=self.faults),
            stdout=subprocess.PIPE,
            stderr=self.log_fh,
            cwd=self.cwd,
            start_new_session=True,
        )
        result: list[str] = []

        want_admin = "--admin" in self.args

        def reader():
            for raw in self.proc.stdout:
                line = raw.decode()
                if "admin dashboard on" in line:
                    self.admin_url = line.strip().rsplit(" ", 1)[-1]
                elif "listening on" in line:
                    result.append(line.strip().rsplit(" ", 1)[-1])
                if result and (self.admin_url or not want_admin):
                    break

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        t.join(timeout)
        if not result:
            self.proc.kill()
            self.proc.wait()
            raise RuntimeError(f"server did not start; log:\n{self.log()}")
        self.url = result[0]
        self.port = urlsplit(self.url).port
        return self

    def log(self) -> str:
        try:
            return self.log_path.read_text(errors="replace")[-20000:]
        except FileNotFoundError:
            return ""

    def stop(self, timeout: float = 30) -> int:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.log_fh.close()
        return self.proc.returncode

    def kill(self) -> None:
        """SIGKILL the supervisor only (children must notice and exit)."""
        self.proc.kill()
        self.proc.wait()
        self.log_fh.close()

    def request(self, method: str, path: str, body: bytes | None = None, timeout: float = 60, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        finally:
            conn.close()

    def json(self, method: str, path: str, **kw):
        status, headers, data = self.request(method, path, **kw)
        try:
            return status, headers, json.loads(data)
        except ValueError:
            return status, headers, data.decode(errors="replace")


async def raw_request(port: int, method: str, path: str, timeout: float = 120) -> tuple[int, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(f"{method} {path} HTTP/1.1\r\nHost: test\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), timeout)
    finally:
        writer.close()
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    return status, body


def copy_app(name: str, dest: Path) -> Path:
    src = APPS / name if (APPS / name).exists() else EXAMPLES / name
    shutil.copytree(src, dest)
    return dest


@pytest.fixture
def servers(tmp_path):
    started: list[Server] = []

    def make(args: list[str], faults: dict | None = None, name: str = "server") -> Server:
        s = Server(args, tmp_path / f"{name}-{len(started)}.log", faults=faults)
        started.append(s)
        return s

    yield make
    for s in started:
        if s.proc and s.proc.poll() is None:
            s.stop()


def wait_for(predicate, timeout: float = 20, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met in time")
