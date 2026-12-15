"""Process-wide access to the deployment's ``env``."""

from __future__ import annotations

import os
from typing import Any

_env: Any = None


def get_env() -> Any:
    """Return the ``env`` of the running Hoshiko worker or Durable Object executor.

    Available from import time onwards inside a Hoshiko child process, so
    frameworks and libraries can resolve bindings without having ``env``
    passed to them (for example ``get_env().DB``).
    """
    if _env is None:
        raise RuntimeError("hoshiko.get_env() is only available inside a Hoshiko worker or executor")
    return _env


def set_env(env: Any) -> None:
    global _env
    _env = env


def storage_path(*parts: str) -> str:
    """A persistent, writable directory for this application (outside the immutable source)."""
    base = os.environ.get("HOSHIKO_STORAGE_DIR")
    if not base:
        raise RuntimeError("hoshiko.storage_path() is only available inside a Hoshiko worker or executor")
    return os.path.join(base, *parts)


def in_hoshiko() -> bool:
    return bool(os.environ.get("HOSHIKO_STORAGE_DIR"))
