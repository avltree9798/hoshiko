"""Object call admission, per-identity ordering and executor ownership."""

from __future__ import annotations

import asyncio
import collections
import itertools
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from ._limits import Limits
from ._log import event
from ._procs import Child

log = logging.getLogger("hoshiko.supervisor")


@dataclass
class Call:
    key: str
    binding: str
    namespace_id: str
    name: str
    request: dict
    body: bytes
    request_id: str | None
    future: asyncio.Future
    admitted: float = field(default_factory=time.monotonic)
    dispatched: float | None = None
    call_id: str = ""
    kind: str = "fetch"  # or "alarm"


class ObjectQueue:
    __slots__ = ("key", "pending", "running", "owner", "last_used", "paused", "idle_event")

    def __init__(self, key: str):
        self.key = key
        self.pending: collections.deque[Call] = collections.deque()
        self.running: Call | None = None
        self.owner: "ExecutorSlot | None" = None
        self.last_used = time.monotonic()
        self.paused = False
        self.idle_event = asyncio.Event()
        self.idle_event.set()


class ExecutorSlot:
    def __init__(self, index: int, child: Child):
        self.index = index
        self.child = child
        self.current: Call | None = None
        self.committing = False
        self.cached: collections.OrderedDict[str, None] = collections.OrderedDict()
        self.ready: collections.deque[str] = collections.deque()
        self.timer: asyncio.TimerHandle | None = None
        self.timed_out = False

    @property
    def idle(self) -> bool:
        return self.child.alive and self.current is None


class Scheduler:
    """Runs object invocations in admission order per identity.

    Distinct identities may run concurrently on different executors. An
    identity stays with one executor while that executor caches it; it moves
    only after eviction or after the old executor has been reaped.
    """

    def __init__(self, limits: Limits, version: int, spawn_executor: Callable,
                 on_phase: Callable[[Call, dict], None] | None = None):
        self.limits = limits
        self.on_phase = on_phase
        self.version = version
        self.spawn_executor = spawn_executor
        self.queues: dict[str, ObjectQueue] = {}
        self.executors: list[ExecutorSlot] = []
        self.global_ready: collections.deque[str] = collections.deque()
        self.queued = 0
        self.ids = itertools.count(1)
        self.closing = False
        self.idle = asyncio.Event()
        self.idle.set()
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ executors

    def add_executor(self, index: int, child: Child) -> ExecutorSlot:
        slot = ExecutorSlot(index, child)
        if index < len(self.executors):
            self.executors[index] = slot
        else:
            self.executors.append(slot)
        task = asyncio.create_task(self._pump(slot))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self._on_idle(slot)
        return slot

    async def _pump(self, slot: ExecutorSlot) -> None:
        await slot.child.pump(lambda h, b: self._on_frame(slot, h, b))
        await self._on_exit(slot)

    def _on_frame(self, slot: ExecutorSlot, h: dict, body: bytes) -> None:
        kind = h["t"]
        if kind == "phase":
            if slot.current and slot.current.call_id == h["id"]:
                slot.committing = True
                if "alarm" in h:
                    # The executor waits for this answer before it commits.
                    ok, error = True, None
                    try:
                        if self.on_phase is not None:
                            self.on_phase(slot.current, h)
                    except Exception as exc:  # noqa: BLE001
                        ok, error = False, f"could not record the alarm: {exc}"
                        slot.committing = False
                    try:
                        slot.child.send({"t": "phase_ack", "id": h["id"], "ok": ok, "error": error})
                    except ConnectionError:
                        pass
        elif kind == "result":
            call = slot.current
            if call is None or call.call_id != h["id"]:
                return
            self._finish(slot, call, h, body)
        elif kind == "evicted":
            pass

    async def _on_exit(self, slot: ExecutorSlot) -> None:
        # The child has been reaped by Child.pump before we get here.
        if slot.timer:
            slot.timer.cancel()
        call = slot.current
        if call is not None:
            if slot.committing:
                outcome = "unknown"
                msg = "executor exited after starting to commit; the outcome is unknown and will not be replayed"
            else:
                outcome = "rolled_back"
                msg = "executor exited before commit; the transaction was rolled back"
            if slot.timed_out:
                msg = "invocation deadline exceeded; " + msg
            self._finish(slot, call, {"outcome": outcome, "error": msg}, b"", exited=True)
        event(log, "executor exited", logging.WARNING if not self.closing else logging.INFO,
              pid=slot.child.pid, status=slot.child.proc.returncode, version=self.version)
        # Ownership of everything it cached is released only now, after reaping.
        for key in list(slot.cached):
            q = self.queues.get(key)
            if q is not None and q.owner is slot:
                q.owner = None
                if q.pending and not q.paused:
                    self.global_ready.append(key)
        slot.cached.clear()
        slot.ready.clear()
        if self.closing:
            return
        try:
            child = await self.spawn_executor()
        except Exception as exc:
            event(log, "failed to replace executor", logging.ERROR, error=str(exc))
            self._fail_all_waiting("no executor is available")
            return
        self.add_executor(slot.index, child)
        for other in self.executors:
            if other.idle:
                self._on_idle(other)

    def _fail_all_waiting(self, why: str) -> None:
        if any(e.child.alive for e in self.executors):
            return
        for q in self.queues.values():
            while q.pending:
                c = q.pending.popleft()
                self.queued -= 1
                self._resolve(c, {"outcome": "rejected", "error": why})
            q.idle_event.set()
        self._update_idle()

    # ------------------------------------------------------------ admission

    def admit(self, call: Call) -> None:
        if self.closing:
            self._resolve(call, {"outcome": "rejected", "error": "deployment is shutting down"})
            return
        q = self.queues.get(call.key)
        if q is None:
            q = self.queues[call.key] = ObjectQueue(call.key)
        if len(q.pending) >= self.limits.max_object_queue or self.queued >= self.limits.max_global_object_queue:
            event(log, "object queue rejected call", logging.WARNING, request_id=call.request_id,
                  namespace=call.namespace_id, object=call.key[:16], queued=self.queued)
            self._resolve(call, {"outcome": "rejected", "error": "object queue is full"})
            return
        call.call_id = f"i{next(self.ids)}"
        q.pending.append(call)
        q.idle_event.clear()
        self.queued += 1
        self.idle.clear()
        self._kick(q)

    def _runnable(self, q: ObjectQueue) -> bool:
        return bool(q.pending) and q.running is None and not q.paused

    def _kick(self, q: ObjectQueue) -> None:
        if not self._runnable(q):
            return
        if q.owner is not None:
            if q.owner.idle:
                self._dispatch(q.owner, q)
            elif q.key not in q.owner.ready:
                q.owner.ready.append(q.key)
            return
        for e in self._idle_executors():
            self._assign(e, q)
            self._dispatch(e, q)
            return
        if q.key not in self.global_ready:
            self.global_ready.append(q.key)

    def _idle_executors(self) -> list[ExecutorSlot]:
        idle = [e for e in self.executors if e.idle]
        idle.sort(key=lambda e: len(e.cached))
        return idle

    def _on_idle(self, e: ExecutorSlot) -> None:
        while e.idle and e.ready:
            q = self.queues.get(e.ready.popleft())
            if q is not None and q.owner is e and self._runnable(q):
                self._dispatch(e, q)
        while e.idle and self.global_ready:
            q = self.queues.get(self.global_ready.popleft())
            if q is None or not self._runnable(q):
                continue
            if q.owner is not None:
                if q.owner.idle:
                    self._dispatch(q.owner, q)
                elif q.key not in q.owner.ready:
                    q.owner.ready.append(q.key)
                continue
            self._assign(e, q)
            self._dispatch(e, q)

    def _assign(self, e: ExecutorSlot, q: ObjectQueue) -> None:
        if len(e.cached) >= self.limits.max_cached_objects_per_executor:
            for key in list(e.cached):
                other = self.queues.get(key)
                if other is not None and (other.running or other.pending):
                    continue
                self.evict(e, key)
                break
        q.owner = e
        e.cached[q.key] = None

    def evict(self, e: ExecutorSlot, key: str) -> None:
        e.cached.pop(key, None)
        q = self.queues.get(key)
        if q is not None and q.owner is e:
            q.owner = None
        if e.child.alive:
            try:
                e.child.send({"t": "evict", "key": key})
            except ConnectionError:
                pass
        if q is not None and not q.pending and q.running is None and not q.paused:
            self.queues.pop(key, None)

    def _dispatch(self, e: ExecutorSlot, q: ObjectQueue) -> None:
        now = time.monotonic()
        while q.pending:
            call = q.pending.popleft()
            self.queued -= 1
            if now - call.admitted > self.limits.queue_deadline:
                self._resolve(call, {"outcome": "rejected", "error": "queue deadline exceeded"})
                continue
            break
        else:
            q.idle_event.set()
            self._update_idle()
            return
        call.dispatched = now
        q.running = call
        e.current = call
        e.committing = False
        e.timed_out = False
        e.cached.move_to_end(q.key)
        try:
            e.child.send(
                {
                    "t": "invoke",
                    "id": call.call_id,
                    "key": call.key,
                    "binding": call.binding,
                    "namespace_id": call.namespace_id,
                    "name": call.name,
                    "request_id": call.request_id,
                    "request": call.request,
                    "kind": call.kind,
                },
                call.body,
            )
        except ConnectionError:
            # The exit handler will resolve this call as a confirmed rollback:
            # the frame never reached the executor.
            return
        e.timer = asyncio.get_running_loop().call_later(self.limits.invocation_deadline, self._timeout, e, call)

    def _timeout(self, e: ExecutorSlot, call: Call) -> None:
        if e.current is call:
            event(log, "invocation deadline exceeded; terminating executor", logging.ERROR,
                  request_id=call.request_id, object=call.key[:16], pid=e.child.pid)
            e.timed_out = True
            e.child.kill()

    def _finish(self, e: ExecutorSlot, call: Call, h: dict, body: bytes, *, exited: bool = False) -> None:
        if e.timer:
            e.timer.cancel()
            e.timer = None
        e.current = None
        e.committing = False
        q = self.queues.get(call.key)
        now = time.monotonic()
        event(
            log,
            "object invocation",
            request_id=call.request_id,
            version=self.version,
            namespace=call.namespace_id,
            object=call.key[:16],
            queue_ms=round(((call.dispatched or now) - call.admitted) * 1000, 3),
            exec_ms=round((now - (call.dispatched or now)) * 1000, 3),
            outcome=h["outcome"],
            **({"error": h.get("error")} if h.get("error") else {}),
        )
        self._resolve(call, h, body)
        if q is not None:
            q.running = None
            q.last_used = now
            if q.pending:
                if not exited and q.owner is e:
                    e.ready.append(q.key)
                elif q.owner is None and not q.paused:
                    self.global_ready.append(q.key)
            else:
                q.idle_event.set()
        if not exited:
            self._on_idle(e)
        self._update_idle()

    def _resolve(self, call: Call, h: dict, body: bytes = b"") -> None:
        if not call.future.done():
            call.future.set_result((h, body))

    def _update_idle(self) -> None:
        if self.queued == 0 and all(e.current is None for e in self.executors):
            self.idle.set()

    # ------------------------------------------------------------ maintenance

    def evict_idle(self) -> None:
        now = time.monotonic()
        for e in self.executors:
            if not e.child.alive:
                continue
            for key in list(e.cached):
                q = self.queues.get(key)
                if q is None or (not q.pending and q.running is None and now - q.last_used > self.limits.idle_eviction):
                    self.evict(e, key)

    async def pause_object(self, key: str) -> ObjectQueue:
        """Stop dispatch for one identity, wait for it to go idle and evict it."""
        q = self.queues.get(key)
        if q is None:
            q = self.queues[key] = ObjectQueue(key)
        q.paused = True
        while q.running is not None:
            await asyncio.sleep(0.01)
        if q.owner is not None:
            self.evict(q.owner, key)
            # Keep the (paused) queue: evict() may have removed it.
            self.queues[key] = q
        return q

    def resume_object(self, key: str) -> None:
        q = self.queues.get(key)
        if q is None:
            return
        q.paused = False
        self._kick(q)

    async def close(self, timeout: float = 10.0) -> None:
        """Stop executors: they close instances and connections and release locks."""
        self.closing = True
        for q in self.queues.values():
            while q.pending:
                c = q.pending.popleft()
                self.queued -= 1
                self._resolve(c, {"outcome": "rejected", "error": "deployment is shutting down"})
        await asyncio.gather(*(e.child.shutdown(timeout) for e in self.executors), return_exceptions=True)
        await asyncio.gather(*(e.child.reaped.wait() for e in self.executors), return_exceptions=True)
        for t in list(self._tasks):
            await asyncio.gather(t, return_exceptions=True)

    def usable(self) -> bool:
        return any(e.child.alive for e in self.executors)
