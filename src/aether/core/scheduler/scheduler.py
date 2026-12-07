"""Scheduler: delayed and periodic tasks run by the Core runtime loop."""

from __future__ import annotations

import heapq
import itertools
import threading
from dataclasses import dataclass
from typing import Callable

from ...infrastructure.logging import get_logger
from ..runtime.clock import Clock


@dataclass(eq=False)
class ScheduledTask:
    fn: Callable[[], object]
    due_ns: int
    interval_ns: int | None = None
    cancelled: bool = False

    def cancel(self) -> None:
        self.cancelled = True


class Scheduler:

    def __init__(self):
        self._heap: list[tuple[int, int, ScheduledTask]] = []
        self._lock = threading.Lock()
        self._sequence = itertools.count()
        self.log = get_logger("Scheduler")

    def call_later(self, delay: float, fn: Callable[[], object]) -> ScheduledTask:
        task = ScheduledTask(fn, Clock.get_current_time_nanosecond() + int(delay * 1e9))
        self._push(task)
        return task

    def call_every(self, interval: float, fn: Callable[[], object], *, immediately: bool = False) -> ScheduledTask:
        if interval <= 0:
            raise ValueError("interval must be greater than zero")

        interval_ns = int(interval * 1e9)
        due = Clock.get_current_time_nanosecond() + (0 if immediately else interval_ns)
        task = ScheduledTask(fn, due, interval_ns)
        self._push(task)
        return task

    def _push(self, task: ScheduledTask) -> None:
        with self._lock:
            heapq.heappush(self._heap, (task.due_ns, next(self._sequence), task))

    def run_due(self, now_ns: int | None = None) -> int:
        now = Clock.get_current_time_nanosecond() if now_ns is None else now_ns
        ran = 0

        while True:
            with self._lock:
                if not self._heap or self._heap[0][0] > now:
                    break
                _, _, task = heapq.heappop(self._heap)

            if task.cancelled:
                continue

            try:
                task.fn()
            except Exception as exc:
                self.log.error("scheduled task failed: %s", exc, exc_info=exc)

            ran += 1

            if task.interval_ns is not None and not task.cancelled:
                task.due_ns += task.interval_ns
                if task.due_ns <= now:
                    task.due_ns = now + task.interval_ns
                self._push(task)

        return ran

    def __len__(self) -> int:
        with self._lock:
            return sum(1 for _, _, task in self._heap if not task.cancelled)
