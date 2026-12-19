"""Supervisor-side support for Hoshiko Console, the dashboard.

The console is a Kitsune application (``hoshiko/console``) that the supervisor
deploys as the reserved hoshi ``hoshiko-console`` when ``serve --admin`` is
on. It is served only on the admin port, keeps its users in its own D1
database, and drives the server through the management socket: the same
operations the ``hoshiko`` command uses, plus the background jobs and the log
buffer defined here, which suit a request/response web application better than
long-lived streams.
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import importlib.util
import itertools
import logging
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from ._log import event
from ._log import subscribe as log_subscribe

log = logging.getLogger("hoshiko.console")

CONSOLE_APP = "hoshiko-console"
SOCKET_VAR = "HOSHIKO_MANAGEMENT_SOCKET"
JOB_TTL = 3600.0


def console_source() -> Path:
    return Path(str(resources.files("hoshiko").joinpath("console")))


def console_digest() -> str:
    """Digest of the bundled console source, to redeploy it when Hoshiko is upgraded."""
    root = console_source()
    h = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def kitsune_missing() -> str | None:
    """Why the console cannot run in this interpreter, or None."""
    for module, package in (("kitsune", "kitsune-framework>=0.3"), ("pyloquent.hoshiko", "pyloquent>=0.7")):
        try:
            found = importlib.util.find_spec(module) is not None
        except ModuleNotFoundError:
            found = False
        if not found:
            return (f"the dashboard needs {package} in the Python that runs `hoshiko serve` "
                    "(pip install 'hoshiko[console]')")
    return old_kitsune()


KITSUNE_MIN = (0, 3, 0)


def old_kitsune() -> str | None:
    """Why the installed Kitsune is too old for Hoshiko, or None."""
    from importlib import metadata

    try:
        version = metadata.version("kitsune-framework")
    except metadata.PackageNotFoundError:
        return None  # a source checkout on PYTHONPATH: assume it is current
    parts = []
    for piece in version.split(".")[:3]:
        digits = "".join(itertools.takewhile(str.isdigit, piece))
        parts.append(int(digits or 0))
    if tuple(parts) >= KITSUNE_MIN:
        return None
    return (f"Kitsune {version} is installed, but Hoshiko needs kitsune-framework>=0.3.0: "
            "pip install -U 'kitsune-framework>=0.3.0' (or pip install -e '.[console]' in the Hoshiko clone)")


def host_site_paths() -> list[str]:
    """Where this interpreter finds its installed packages (Kitsune among them), for the console's venv."""
    import sysconfig

    # The standard library comes with the venv, and the working directory is not an install location.
    skip = {os.path.realpath(sysconfig.get_path(k)) for k in ("stdlib", "platstdlib")} | {os.path.realpath(os.getcwd())}
    out: list[str] = []
    for entry in sys.path:
        if not entry or not os.path.isdir(entry):
            continue
        real = os.path.realpath(entry)
        if real in skip or real.endswith("lib-dynload") or real.endswith(".zip") or real in out:
            continue
        out.append(real)
    return out


# ---------------------------------------------------------------- log buffer


class LogRing:
    """The most recent log entries, numbered, for the dashboard to poll."""

    def __init__(self, size: int = 5000):
        self.entries: collections.deque[tuple[int, dict]] = collections.deque(maxlen=size)
        self.seq = itertools.count(1)
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        if self.task is None:
            self.task = asyncio.create_task(self._collect())

    async def _collect(self) -> None:
        queue = log_subscribe(maxsize=50_000)
        while True:
            entry = await queue.get()
            self.entries.append((next(self.seq), entry))

    def since(self, after: int, app: str | None, limit: int = 500, *, strict_app: bool = False) -> dict:
        """Entries numbered after ``after``. ``after`` 0 means "just opened": the newest ``limit`` entries."""

        def wanted(entry: dict) -> bool:
            if app:
                return entry.get("app", None if strict_app else app) == app
            return entry.get("app") != CONSOLE_APP  # the console's own requests would drown everything else

        if not self.entries:
            return {"entries": [], "last": after}
        if after <= 0:
            recent = [(seq, e) for seq, e in self.entries if wanted(e)][-limit:]
            return {"entries": [dict(e, seq=seq) for seq, e in recent], "last": self.entries[-1][0]}
        out = []
        last = after
        for seq, entry in self.entries:
            if seq <= after:
                continue
            last = seq
            if wanted(entry):
                out.append(dict(entry, seq=seq))
                if len(out) >= limit:
                    break
        return {"entries": out, "last": last}


# ---------------------------------------------------------------- jobs


@dataclass
class Job:
    id: str
    kind: str
    created: float = field(default_factory=time.time)
    messages: list[str] = field(default_factory=list)
    done: bool = False
    ok: bool | None = None
    result: dict | None = None
    error: str | None = None

    def view(self, after: int) -> dict:
        return {"id": self.id, "kind": self.kind, "messages": self.messages[after:], "count": len(self.messages),
                "done": self.done, "ok": self.ok, "result": self.result, "error": self.error}


class Jobs:
    def __init__(self):
        self.jobs: dict[str, Job] = {}

    def start(self, kind: str, coro_factory, on_done=None) -> Job:
        now = time.time()
        for jid in [j for j, job in self.jobs.items() if job.done and now - job.created > JOB_TTL]:
            del self.jobs[jid]
        job = Job(uuid.uuid4().hex, kind)
        self.jobs[job.id] = job

        async def run():
            from ._supervisor import MANAGEMENT_ERRORS

            try:
                job.result = await coro_factory(job.messages.append)
                job.ok = True
            except MANAGEMENT_ERRORS as exc:
                job.ok, job.error = False, str(exc)
            except Exception as exc:  # noqa: BLE001
                log.exception("background job failed")
                job.ok, job.error = False, f"internal error: {exc!r}"
            finally:
                job.done = True
                if on_done is not None:
                    try:
                        on_done(job)
                    except Exception:  # noqa: BLE001
                        log.exception("job cleanup failed")

        asyncio.create_task(run())
        return job

    def get(self, jid: str) -> Job | None:
        return self.jobs.get(jid)


def new_secret_key() -> str:
    import base64

    return "base64:" + base64.b64encode(os.urandom(32)).decode()


def log_console_problem(message: str) -> None:
    event(log, "dashboard unavailable", logging.ERROR, reason=message)
