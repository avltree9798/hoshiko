"""pytest plugin: the ``hoshiko_dev`` fixture (registered automatically when Hoshiko is installed)."""

from __future__ import annotations

import pytest

from .testing import DevServer


@pytest.fixture
def hoshiko_dev(tmp_path):
    """Start ``hoshiko dev`` servers for a test: ``server = hoshiko_dev("path/to/project")``.

    Each server gets its own data directory under ``tmp_path`` and is stopped
    when the test ends. Keyword arguments go to :class:`hoshiko.testing.DevServer`.
    """
    started: list[DevServer] = []

    def start(*projects, **kwargs) -> DevServer:
        kwargs.setdefault("data_dir", tmp_path / f"hoshiko-data-{len(started)}")
        server = DevServer(*projects, **kwargs)
        started.append(server)
        return server.start()

    yield start
    for server in started:
        server.stop()
