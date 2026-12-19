"""Spawning and talking to child processes from the supervisor."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import sys
from pathlib import Path
from typing import Awaitable, Callable

from . import _protocol as proto
from ._child import FDS_ENV
from ._log import event

log = logging.getLogger("hoshiko.supervisor")


class ChildStartError(RuntimeError):
    pass


class Liveness:
    """A pipe whose only writer is the supervisor. Children exit on EOF."""

    def __init__(self):
        self.read_fd, self.write_fd = os.pipe()  # both non-inheritable by default
        os.set_inheritable(self.read_fd, False)
        os.set_inheritable(self.write_fd, False)


def runtime_path(data_root: Path) -> Path:
    """A directory containing only the ``hoshiko`` package, for child PYTHONPATH."""
    pkg = Path(__file__).resolve().parent
    runtime = data_root / "runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    link = runtime / "hoshiko"
    tmp = runtime / f".hoshiko-{os.getpid()}"
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    tmp.symlink_to(pkg, target_is_directory=True)
    os.replace(tmp, link)
    return runtime


_output_tasks: set[asyncio.Task] = set()


async def _forward_output(stream: asyncio.StreamReader, label: str) -> None:
    """Relay a child's stdout/stderr (application prints included) to the log stream."""
    from ._log import forward_child_line

    while True:
        try:
            line = await stream.readline()
        except (ValueError, asyncio.LimitOverrunError):
            # A single line longer than the stream limit: read what is there.
            line = await stream.read(65536)
        except (ConnectionError, OSError):
            return
        if not line:
            return
        forward_child_line(line.decode("utf-8", "replace"), label)


class Child:
    """A running child with a framed socket channel."""

    def __init__(self, role: str, proc: asyncio.subprocess.Process, reader, writer):
        self.role = role
        self.proc = proc
        self.reader: asyncio.StreamReader = reader
        self.writer: asyncio.StreamWriter = writer
        self.pid = proc.pid
        self.alive = True
        self.reaped = asyncio.Event()

    def send(self, header: dict, body: bytes = b"") -> None:
        if not self.alive:
            raise ConnectionError(f"{self.role} {self.pid} is not running")
        proto.write_frame(self.writer, header, body)

    def kill(self) -> None:
        try:
            self.proc.kill()
        except ProcessLookupError:
            pass

    async def pump(self, on_frame: Callable[[dict, bytes], None]) -> None:
        """Deliver frames until EOF, then reap the process."""
        try:
            while True:
                frame = await proto.read_frame(self.reader)
                if frame is None:
                    break
                on_frame(*frame)
        except (proto.ProtocolError, ConnectionError, OSError) as exc:
            event(log, "child channel error", logging.WARNING, role=self.role, pid=self.pid, error=str(exc))
        finally:
            self.alive = False
            try:
                self.writer.close()
            except Exception:
                pass
            # Reap before anyone reassigns this child's objects.
            if self.proc.returncode is None:
                try:
                    await asyncio.wait_for(self.proc.wait(), 5)
                except asyncio.TimeoutError:
                    self.kill()
                    await self.proc.wait()
            self.reaped.set()

    async def shutdown(self, timeout: float = 10.0) -> None:
        if self.alive:
            try:
                self.send({"t": "shutdown"})
                await self.writer.drain()
            except (ConnectionError, OSError):
                pass
        try:
            await asyncio.wait_for(self.proc.wait(), timeout)
        except asyncio.TimeoutError:
            self.kill()
            await self.proc.wait()


async def spawn(
    role: str,
    module: str,
    *,
    python: str,
    runtime: Path,
    liveness: Liveness,
    config: dict,
    cwd: str | None = None,
    ready_timeout: float = 120.0,
    extra_env: dict | None = None,
) -> tuple[Child, dict]:
    parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    child_fd = child_sock.fileno()
    os.set_inheritable(child_fd, True)
    os.set_inheritable(liveness.read_fd, True)
    cfg = dict(config, sock_fd=child_fd, liveness_fd=liveness.read_fd)
    env = dict(os.environ)
    env[FDS_ENV] = json.dumps({"sock_fd": child_fd, "liveness_fd": liveness.read_fd})
    env["PYTHONPATH"] = str(runtime)
    env.pop("PYTHONHOME", None)
    env["PYTHONUNBUFFERED"] = "1"
    env.update(extra_env or {})
    extra_path = env.pop("HOSHIKO_EXTRA_PYTHONPATH", None)
    if extra_path:
        env["PYTHONPATH"] = str(runtime) + os.pathsep + extra_path
    try:
        proc = await asyncio.create_subprocess_exec(
            python,
            "-m",
            module,
            pass_fds=(child_fd, liveness.read_fd),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=cwd,
        )
        label = f"{role}[{proc.pid}]"
        for stream in (proc.stdout, proc.stderr):
            _output_tasks.add(t := asyncio.create_task(_forward_output(stream, label)))
            t.add_done_callback(_output_tasks.discard)
    finally:
        os.set_inheritable(liveness.read_fd, False)
        child_sock.close()
    reader, writer = await asyncio.open_connection(sock=parent_sock, limit=proto.MAX_HEADER)
    child = Child(role, proc, reader, writer)
    proto.write_frame(writer, {"t": "config"}, json.dumps(cfg).encode())
    await writer.drain()
    try:
        frame = await asyncio.wait_for(proto.read_frame(reader), ready_timeout)
    except (asyncio.TimeoutError, proto.ProtocolError) as exc:
        child.kill()
        await proc.wait()
        raise ChildStartError(f"{role} did not start: {exc!r}") from None
    if frame is None:
        await proc.wait()
        raise ChildStartError(f"{role} exited during start-up (status {proc.returncode})")
    header, _ = frame
    if header.get("t") != "ready" or not header.get("ok"):
        child.kill()
        await proc.wait()
        raise ChildStartError(f"{role} failed to start:\n{header.get('error', header)}")
    return child, header


def interpreter_for(deployment_dir: Path | None) -> str:
    if deployment_dir is None:
        return sys.executable
    return str(deployment_dir / "venv" / "bin" / "python")


AsyncCallback = Callable[..., Awaitable[None]]
