"""Minute rollups for HTTP metrics. No URLs, headers, bodies or credentials are collected."""
from __future__ import annotations

import asyncio
import bisect
import json
import math
import sqlite3
import threading
import time
from pathlib import Path

BOUNDS = (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 30000, 60000, 120000)
WINDOWS = {"1h": 3600, "6h": 21600, "24h": 86400}


def empty():
    return {"count": 0, "total_ms": 0.0, "max_ms": 0.0, "histogram": [0] * (len(BOUNDS) + 1)}


def merge(into, value):
    into["count"] += value["count"]
    into["total_ms"] += value["total_ms"]
    into["max_ms"] = max(into["max_ms"], value["max_ms"])
    into["histogram"] = [a + b for a, b in zip(into["histogram"], value["histogram"])]


class MetricsStore:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("CREATE TABLE IF NOT EXISTS http_metrics (app TEXT, minute INTEGER, version INTEGER, status INTEGER, data TEXT, PRIMARY KEY(app,minute,version,status)) WITHOUT ROWID")
        self.conn.execute("CREATE INDEX IF NOT EXISTS http_metrics_time ON http_metrics(minute)")
        self.conn.commit()
        self.pending = {}
        self.lock = threading.Lock()
        self.flushing = asyncio.Lock()

    def record(self, app: str, version: int, status: int, duration_ms: float):
        key = (app, int(time.time()) // 60 * 60, version, status)
        value = self.pending.setdefault(key, empty())
        value["count"] += 1
        value["total_ms"] += duration_ms
        value["max_ms"] = max(value["max_ms"], duration_ms)
        value["histogram"][bisect.bisect_left(BOUNDS, duration_ms)] += 1

    async def flush(self):
        async with self.flushing:
            pending, self.pending = self.pending, {}
            def write():
                with self.lock, self.conn:
                    for key, value in pending.items():
                        old = self.conn.execute("SELECT data FROM http_metrics WHERE app=? AND minute=? AND version=? AND status=?", key).fetchone()
                        data = json.loads(old[0]) if old else empty()
                        merge(data, value)
                        self.conn.execute("INSERT OR REPLACE INTO http_metrics VALUES (?,?,?,?,?)", (*key, json.dumps(data)))
                    self.conn.execute("DELETE FROM http_metrics WHERE minute<?", (int(time.time()) - 86400,))
            try:
                await asyncio.to_thread(write)
            except Exception:
                for key, value in pending.items():
                    merge(self.pending.setdefault(key, empty()), value)
                raise

    async def snapshot(self, app: str, window="24h", version=None):
        if window not in WINDOWS or (version is not None and (type(version) is not int or version < 1)):
            raise ValueError("metrics range must be 1h, 6h or 24h; version must be a positive integer")
        await self.flush()
        end = int(time.time()) // 60 * 60
        start = end - WINDOWS[window] + 60
        def read():
            with self.lock:
                return self.conn.execute("SELECT minute,version,status,data FROM http_metrics WHERE app=? AND minute>=? AND minute<=? ORDER BY minute", (app, start, end)).fetchall()
        rows = await asyncio.to_thread(read)
        versions = sorted({row[1] for row in rows}, reverse=True)
        total = empty()
        statuses, by_version = {}, {}
        # Keep charts small while preserving all request counts in the selected range.
        step = max(60, WINDOWS[window] // 60)
        timeline = [{"time": stamp, "requests": 0, "errors": 0} for stamp in range(start, end + 1, step)]
        errors = 0
        for minute, ver, status, raw in rows:
            if version is not None and ver != version:
                continue
            value = json.loads(raw)
            merge(total, value)
            statuses[str(status)] = statuses.get(str(status), 0) + value["count"]
            by_version[str(ver)] = by_version.get(str(ver), 0) + value["count"]
            bucket = timeline[min((minute - start) // step, len(timeline) - 1)]
            bucket["requests"] += value["count"]
            if status >= 500:
                errors += value["count"]
                bucket["errors"] += value["count"]
        p99 = None
        if total["count"]:
            threshold, running = math.ceil(total["count"] * .99), 0
            for index, count in enumerate(total["histogram"]):
                running += count
                if running >= threshold:
                    p99 = min(BOUNDS[index], total["max_ms"]) if index < len(BOUNDS) else total["max_ms"]
                    break
        return {"window": window, "start": start, "end": end + 60, "requests": total["count"], "errors": errors,
                "error_rate": errors / total["count"] * 100 if total["count"] else None,
                "mean_ms": total["total_ms"] / total["count"] if total["count"] else None,
                "p99_ms": p99, "timeline": timeline, "statuses": statuses, "by_version": by_version,
                "versions": versions, "retention_hours": 24}

    def close(self):
        with self.lock:
            self.conn.close()
