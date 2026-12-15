"""Structured logging: one JSON object per line on stderr."""

from __future__ import annotations

import json
import logging
import sys
import time

_configured = False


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
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure(process_label: str, level: int = logging.INFO) -> None:
    global _configured
    root = logging.getLogger("hoshiko")
    if _configured:
        for h in root.handlers:
            h.setFormatter(_JsonFormatter(process_label))
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter(process_label))
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False
    _configured = True


def event(logger: logging.Logger, msg: str, level: int = logging.INFO, **fields) -> None:
    logger.log(level, msg, extra={"fields": fields})


def now_ms(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 3)
