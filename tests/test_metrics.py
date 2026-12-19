"""Persistent, version-filtered, credential-free HTTP metrics."""
import asyncio

import pytest

from hoshiko._metrics import MetricsStore


def test_rollups_filtering_percentiles_and_restart(tmp_path, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr("hoshiko._metrics.time.time", lambda: now)
    path = tmp_path / "metrics.sqlite3"
    store = MetricsStore(path)
    for _ in range(99):
        store.record("app", 1, 200, 10)
    store.record("app", 2, 503, 195)
    store.record("other", 1, 200, 900)
    result = asyncio.run(store.snapshot("app", "1h"))
    assert result["requests"] == 100 and result["errors"] == 1
    assert result["error_rate"] == 1
    assert result["p99_ms"] == 10
    assert result["statuses"] == {"200": 99, "503": 1}
    assert result["by_version"] == {"1": 99, "2": 1}
    assert sum(p["requests"] for p in result["timeline"]) == 100
    assert sum(p["errors"] for p in result["timeline"]) == 1
    filtered = asyncio.run(store.snapshot("app", "1h", version=2))
    assert filtered["requests"] == 1 and filtered["p99_ms"] == 195
    store.close()
    store = MetricsStore(path)
    try:
        assert asyncio.run(store.snapshot("app", "1h"))["requests"] == 100
        monkeypatch.setattr("hoshiko._metrics.time.time", lambda: now + 86460)
        result = asyncio.run(store.snapshot("app"))
        assert result["requests"] == 0 and result["p99_ms"] is None and result["error_rate"] is None
        assert store.conn.execute("SELECT count(*) FROM http_metrics").fetchone()[0] == 0
        for window, version in (("forever",None),("1h",-1),("1h",True)):
            with pytest.raises(ValueError):
                asyncio.run(store.snapshot("app",window,version))
    finally:
        store.close()


def test_flush_retry_does_not_lose_counts(tmp_path, monkeypatch):
    store = MetricsStore(tmp_path / "metrics.sqlite3")
    store.record("app",1,200,2)
    original = asyncio.to_thread
    async def fail(*args, **kwargs):
        raise OSError("disk unavailable")
    monkeypatch.setattr(asyncio,"to_thread",fail)
    with pytest.raises(OSError):
        asyncio.run(store.flush())
    monkeypatch.setattr(asyncio,"to_thread",original)
    try:
        store.record("app",1,200,3)
        assert asyncio.run(store.snapshot("app"))["requests"] == 2
    finally:
        store.close()
