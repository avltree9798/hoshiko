"""Shared start-up code for child processes (HTTP workers, executors, database service)."""

from __future__ import annotations

import importlib
import json
import logging
import os
import signal
import sys
import threading
import time

CONFIG_ENV = "HOSHIKO_CHILD_CONFIG"
FDS_ENV = "HOSHIKO_CHILD_FDS"
FAULTS_ENV = "HOSHIKO_TEST_FAULTS"


def load_config() -> dict:
    raw = os.environ.pop(CONFIG_ENV, None)
    if not raw:
        raise SystemExit("hoshiko child started without configuration")
    return json.loads(raw)


def load_fds() -> dict:
    """The inherited socket and liveness descriptors (no secrets)."""
    raw = os.environ.pop(FDS_ENV, None)
    if not raw:
        raise SystemExit("hoshiko child started without descriptors")
    return json.loads(raw)


def read_config(sock) -> dict:
    """Read the child configuration over the private channel; secrets never enter the environment."""
    from . import _protocol as proto

    frame = proto.recv_frame(sock)
    if frame is None or frame[0].get("t") != "config":
        raise SystemExit("hoshiko child started without configuration")
    return json.loads(frame[1])


def faults() -> dict:
    """Fault-injection settings used by the acceptance tests only."""
    raw = os.environ.get(FAULTS_ENV)
    return json.loads(raw) if raw else {}


def setup_logging(role: str) -> logging.Logger:
    from ._log import configure

    configure(f"{role}[{os.getpid()}]")
    return logging.getLogger(f"hoshiko.{role}")


def watch_liveness(fd: int, log: logging.Logger) -> None:
    """Exit when the supervisor's liveness pipe closes (supervisor death)."""

    def run():
        while True:
            try:
                data = os.read(fd, 64)
            except InterruptedError:
                continue
            except OSError:
                data = b""
            if not data:
                break
        delay = float(faults().get("slow_exit_seconds", 0))
        log.warning("supervisor liveness pipe closed; exiting", extra={"fields": {"delay": delay}})
        if delay:
            time.sleep(delay)
        os._exit(70)

    threading.Thread(target=run, name="hoshiko-liveness", daemon=True).start()


def prepare_source(source_dir: str) -> None:
    if source_dir not in sys.path:
        sys.path.insert(0, source_dir)
    importlib.invalidate_caches()


def import_target(target: str):
    module_name, _, attr = target.partition(":")
    module = importlib.import_module(module_name)
    try:
        return getattr(module, attr)
    except AttributeError:
        raise ImportError(f"{module_name!r} has no attribute {attr!r}") from None


def ignore_interrupts() -> None:
    # The supervisor manages shutdown; Ctrl-C in a terminal reaches the whole
    # process group and must not kill children mid-commit.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
