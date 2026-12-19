"""Structured logging: one JSON object per line on stderr."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time

_configured = False

# ---------------------------------------------------------------- tail
#
# The supervisor publishes every log entry (its own and its children's) to the
# queues of connected `hoshiko tail` clients. Slow clients lose entries rather
# than slowing the server down.

_subscribers: set[asyncio.Queue] = set()


def subscribe(maxsize: int = 10_000) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize)
    _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue) -> None:
    _subscribers.discard(q)


def publish(entry: dict) -> None:
    for q in list(_subscribers):
        try:
            q.put_nowait(entry)
        except asyncio.QueueFull:
            pass


def forward_child_line(line: str, label: str) -> None:
    """Pass one line of a child's output to stderr and to tail clients."""
    line = line.rstrip("\n")
    if not line:
        return
    try:
        entry = json.loads(line)
        if not isinstance(entry, dict):
            raise ValueError
    except ValueError:
        entry = {"ts": round(time.time(), 6), "level": "info", "proc": label, "logger": "app", "msg": line}
        line = json.dumps(entry, ensure_ascii=False)
    sys.stderr.write(line + "\n")
    sys.stderr.flush()
    if _subscribers:
        publish(entry)


class _TailHandler(logging.Handler):
    def __init__(self, formatter: "_JsonFormatter"):
        super().__init__()
        self.setFormatter(formatter)

    def emit(self, record: logging.LogRecord) -> None:
        if _subscribers:
            try:
                publish(json.loads(self.format(record)))
            except Exception:  # noqa: BLE001
                pass


class _JsonFormatter(logging.Formatter):
    def __init__(self, process_label: str):
        super().__init__()
        self.process_label = process_label

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": round(record.created, 6),
            "level": record.levelname.lower(),
            "proc": self.process_label,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if fields:
            entry.update(fields)
        from ._trace_context import TRACE,APP,REQUEST,VERSION
        if APP.get():entry.setdefault('app',APP.get())
        if REQUEST.get():entry.setdefault('request_id',REQUEST.get())
        if VERSION.get():entry.setdefault('version',VERSION.get())
        context=TRACE.get()
        if context:
            entry.setdefault('trace_id',context.get('trace_id'));entry.setdefault('span_id',context.get('span_id'))
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure(process_label: str, level: int = logging.INFO, *, tail: bool = False) -> None:
    global _configured
    root = logging.getLogger("hoshiko")
    if _configured:
        for h in root.handlers:
            h.setFormatter(_JsonFormatter(process_label))
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter(process_label))
    root.addHandler(handler)
    if tail:
        root.addHandler(_TailHandler(_JsonFormatter(process_label)))
    root.setLevel(level)
    root.propagate = False
    _configured = True


def event(logger: logging.Logger, msg: str, level: int = logging.INFO, **fields) -> None:
    logger.log(level, msg, extra={"fields": fields})


def now_ms(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 3)
