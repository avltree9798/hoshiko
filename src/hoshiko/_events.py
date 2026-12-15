"""Event objects passed to ``scheduled`` and ``queue`` handlers."""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timezone
from typing import Any


class ExecutionContext:
    """``ctx`` for handlers: ``wait_until`` keeps background work running after the handler returns."""

    def __init__(self, tasks: set[asyncio.Task] | None = None):
        self._tasks = tasks if tasks is not None else set()

    def wait_until(self, awaitable) -> None:
        task = asyncio.ensure_future(awaitable)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


class ScheduledEvent:
    """A cron trigger firing. ``scheduled_time`` is in milliseconds since the epoch, as in Workers."""

    type = "scheduled"

    def __init__(self, cron: str, scheduled_time: float):
        self.cron = cron
        self.scheduled_time = scheduled_time

    @property
    def scheduled_at(self) -> datetime:
        return datetime.fromtimestamp(self.scheduled_time / 1000, timezone.utc)

    def __repr__(self) -> str:
        return f"<ScheduledEvent {self.cron!r} at {self.scheduled_at.isoformat()}>"


class Message:
    """One queue message. Call ``ack()`` or ``retry()``; otherwise the batch outcome decides."""

    def __init__(self, batch: "MessageBatch", id: str, body: Any, timestamp: float, attempts: int):
        self._batch = batch
        self.id = id
        self.body = body
        self.timestamp = datetime.fromtimestamp(timestamp, timezone.utc)
        self.attempts = attempts

    def ack(self) -> None:
        self._batch._decide(self.id, None)

    def retry(self, *, delay_seconds: float | None = None) -> None:
        self._batch._decide(self.id, delay_seconds if delay_seconds is not None else -1.0)

    def __repr__(self) -> str:
        return f"<Message {self.id} attempt {self.attempts}>"


class MessageBatch:
    """The messages delivered to a ``queue(batch, env)`` handler."""

    def __init__(self, queue: str, messages: list[dict], decode):
        self.queue = queue
        self.decisions: dict[str, float | None] = {}
        self.messages = [Message(self, m["id"], decode(m["body"], m["content_type"]), m["timestamp"], m["attempts"])
                         for m in messages]

    def _decide(self, message_id: str, retry_delay: float | None) -> None:
        self.decisions.setdefault(message_id, retry_delay)

    def ack_all(self) -> None:
        for m in self.messages:
            m.ack()

    def retry_all(self, *, delay_seconds: float | None = None) -> None:
        for m in self.messages:
            m.retry(delay_seconds=delay_seconds)

    def __len__(self) -> int:
        return len(self.messages)

    def __iter__(self):
        return iter(self.messages)


async def call_handler(fn, *args):
    """Call ``fn`` with as many of ``args`` as it accepts; await the result if needed."""
    try:
        params = inspect.signature(fn).parameters.values()
        if not any(p.kind == p.VAR_POSITIONAL for p in params):
            positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
            args = args[: len(positional)]
    except (TypeError, ValueError):
        pass
    result = fn(*args)
    if inspect.isawaitable(result):
        result = await result
    return result
