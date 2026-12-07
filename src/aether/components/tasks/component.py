"""Tasks component: the internal task lifecycle (M2).

QUEUED ─> RUNNING ─> COMPLETED
   │         ├─────> FAILED      (executor error, timeout, interrupted)
   └─────────┴─────> CANCELLED

A proposal that Tasks rejects (duplicate, queue full, too deep) never becomes
a task. Tasks dispatches one task at a time, in priority order, to an
executor capability (``Cognition.RunTask``), and only when the conversation
is idle: user input always comes first. Internal tasks are also capped per
hour; the cap delays them, it does not drop them.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any

from ...core import AbstractComponent, ComponentError, CoreError, DataHandle, Result, Schema, Ticket
from ...security import Risk
from .store import OPEN, TaskRecord, TaskStatus, TaskStore


PROPOSE = "Tasks.Propose"
CANCEL = "Tasks.Cancel"
LIST = "Tasks.List"

CREATED = "Tasks.Created"
STARTED = "Tasks.Started"
COMPLETED = "Tasks.Completed"
FAILED = "Tasks.Failed"
CANCELLED = "Tasks.Cancelled"
QUEUE = "Tasks.Current.Queue"

TASK_EVENT = Schema.struct(
    id=int, goal=str, source=str, status=str,
    result=Schema(str, optional=True),
)

_EVENT_FOR = {
    TaskStatus.COMPLETED: COMPLETED,
    TaskStatus.FAILED: FAILED,
    TaskStatus.CANCELLED: CANCELLED,
}


class Tasks(AbstractComponent):
    name = "Tasks"
    tick_interval = 0.25

    def __init__(
        self,
        store: TaskStore | None = None,
        *,
        executor: str = "Cognition.RunTask",
        busy_status: str = "AetherLM.Current.Status",
        user_input: str = "User.Input",
        user_requesters: tuple[str, ...] = ("User",),
        max_internal_per_hour: int = 6,
        max_queued: int = 50,
        max_depth: int = 2,
        task_timeout: float = 180.0,
        quiet_seconds: float = 2.0,
        retry_seconds: float = 5.0,
    ):
        super().__init__()
        self.store = store
        self.executor = executor
        self.busy_status = busy_status
        self.user_input = user_input
        self.user_requesters = user_requesters
        self.max_internal_per_hour = max_internal_per_hour
        self.max_queued = max_queued
        self.max_depth = max_depth
        self.task_timeout = task_timeout
        self.quiet_seconds = quiet_seconds
        self.retry_seconds = retry_seconds

        self._busy_value: Any = None
        self._last_user = 0.0
        self._running: tuple[TaskRecord, Ticket, float] | None = None
        self._internal_starts: deque[float] = deque()
        self._not_before = 0.0

    # ------------------------------------------------------------------
    # DMZ
    # ------------------------------------------------------------------

    def define(self, dmz):
        dmz.capability(
            PROPOSE,
            Schema.struct(
                goal=Schema(str, description="What the task should achieve, self-contained"),
                source=Schema(str, optional=True, description="What caused this task"),
                priority=Schema(int, minimum=0, maximum=10, optional=True, description="0-10, default 5"),
                context=Schema(str, optional=True, description="Extra information for the executor"),
                parent=Schema(int, optional=True, description="Id of the task this one is part of"),
            ),
            "Propose an internal task for Aether to run in the background",
        )
        dmz.capability(CANCEL, Schema.struct(id=int), "Cancel a queued or running task", Risk.MEDIUM)
        dmz.capability(
            LIST,
            Schema.struct(
                status=Schema(str, choices=tuple(TaskStatus), optional=True),
                limit=Schema(int, minimum=1, maximum=100, optional=True),
            ),
            "List recent internal tasks",
            Risk.LOW,
        )
        for name, description in (
            (CREATED, "A task was queued"),
            (STARTED, "A task started running"),
            (COMPLETED, "A task finished successfully"),
            (FAILED, "A task failed"),
            (CANCELLED, "A task was cancelled"),
        ):
            dmz.event(name, TASK_EVENT, description)
        dmz.current(QUEUE, Schema(list), "Open tasks: id, goal, status")
        dmz.subscribe(self.busy_status, self.user_input)

    def on_initialize(self):
        if self.store is None:
            self.store = TaskStore()
        for record in self.store.list((TaskStatus.RUNNING,), limit=1000):
            self.store.update(record.id, status=TaskStatus.FAILED, finished=time.time(),
                              result="interrupted: Aether stopped while the task was running")
        self._publish_queue()

    def on_stop(self):
        if self._running is not None:
            record, _, _ = self._running
            self._finish(record, TaskStatus.FAILED, "interrupted: Aether stopped")

    # ------------------------------------------------------------------
    # Inputs
    # ------------------------------------------------------------------

    def on_data(self, handle: DataHandle):
        if handle.name == self.busy_status:
            self._busy_value = handle.value
        elif handle.name == self.user_input:
            self._last_user = time.monotonic()

    def on_request(self, name, params):
        if name == PROPOSE:
            return self._propose(params)
        if name == CANCEL:
            return self._cancel(params["id"])
        if name == LIST:
            statuses = (params["status"],) if "status" in params else None
            records = self.store.list(statuses, limit=params.get("limit", 20))
            return Result.completed(source=self.name, value=[_brief(r) for r in records])
        return super().on_request(name, params)

    def _propose(self, params) -> Result:
        goal = params["goal"].strip()
        if not goal:
            return self.reject(CoreError.INVALID_TYPE, "goal is empty")

        existing = self.store.find_open(goal)
        if existing is not None:
            return Result.completed(source=self.name, message="already queued",
                                    value={"id": existing.id, "duplicate": True})

        open_count = sum(self.store.count(status) for status in OPEN)
        if open_count >= self.max_queued:
            return self.reject(ComponentError.BUSY, f"{open_count} tasks already open")

        depth = 0
        parent = params.get("parent")
        if parent is not None:
            parent_record = self.store.get(parent)
            if parent_record is None:
                return self.reject(ComponentError.NOT_FOUND, f"no task {parent}")
            depth = parent_record.depth + 1
            if depth > self.max_depth:
                return self.reject("TOO_DEEP", f"subtasks may nest at most {self.max_depth} deep")

        requester = self.requester or "unknown"
        record = self.store.create(
            goal,
            source=params.get("source", requester),
            requester=requester,
            priority=params.get("priority", 5),
            context=params.get("context", ""),
            parent=parent,
            depth=depth,
        )
        self.log.info("task %d queued from %s: %s", record.id, record.source, _short(goal))
        self._emit(CREATED, record)
        self._publish_queue()
        return Result.completed(source=self.name, value={"id": record.id, "duplicate": False})

    def _cancel(self, task_id: int) -> Result:
        record = self.store.get(task_id)
        if record is None:
            return self.reject(ComponentError.NOT_FOUND, f"no task {task_id}")
        if record.status not in OPEN:
            return self.reject(CoreError.INVALID_RANGE, f"task {task_id} is already {record.status}")

        if self._running is not None and self._running[0].id == task_id:
            # The executor finishes at its own deadline; its result is ignored.
            self._running = None
        self._finish(record, TaskStatus.CANCELLED, f"cancelled by {self.requester}")
        return Result.completed(source=self.name, value={"id": task_id})

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def tick(self):
        now = time.monotonic()
        if self._running is not None:
            self._check_running(now)
        if self._running is None and self._may_dispatch(now):
            self._dispatch_next(now)

    def _may_dispatch(self, now: float) -> bool:
        if now < self._not_before:
            return False
        if self._busy_value not in (None, "idle", "error"):
            return False
        return now - self._last_user >= self.quiet_seconds or self._last_user == 0.0

    def _capped(self, now: float) -> bool:
        while self._internal_starts and now - self._internal_starts[0] > 3600:
            self._internal_starts.popleft()
        return len(self._internal_starts) >= self.max_internal_per_hour

    def _dispatch_next(self, now: float) -> None:
        if self._capped(now):
            queued = self.store.list((TaskStatus.QUEUED,), limit=self.max_queued)
            candidates = [r for r in queued if r.requester in self.user_requesters]
            record = max(candidates, key=lambda r: (r.priority, -r.id), default=None)
        else:
            record = self.store.next_queued()
        if record is None:
            return

        ticket = self.request(self.executor, {
            "task_id": record.id,
            "goal": record.goal,
            "context": record.context,
            "deadline": self.task_timeout,
        })
        if not ticket.ok:
            code = ticket.result.code
            if code in (CoreError.COMPONENT_UNAVAILABLE, CoreError.INVALID_CAPABILITY):
                self._not_before = now + self.retry_seconds
                return
            self._finish(record, TaskStatus.FAILED, f"{code}: {ticket.result.message}")
            return

        if record.requester not in self.user_requesters:
            self._internal_starts.append(now)
        record.status = TaskStatus.RUNNING
        record.started = time.time()
        self.store.update(record.id, status=TaskStatus.RUNNING, started=record.started)
        self._running = (record, ticket, now)
        self.log.info("task %d started", record.id)
        self._emit(STARTED, record)
        self._publish_queue()

    def _check_running(self, now: float) -> None:
        record, ticket, started = self._running
        if ticket.done():
            self._running = None
            result = ticket.wait(0)
            value = result.value if isinstance(result.value, dict) else {}
            summary = str(value.get("summary", result.message or ""))
            if result.ok and value.get("ok", True):
                self._finish(record, TaskStatus.COMPLETED, summary)
            else:
                reason = summary or f"{result.code}: {result.message}"
                self._finish(record, TaskStatus.FAILED, reason)
        elif now - started > self.task_timeout + 30:
            self._running = None
            self._finish(record, TaskStatus.FAILED, f"timeout after {self.task_timeout:.0f}s")

    def _finish(self, record: TaskRecord, status: TaskStatus, result: str) -> None:
        record.status = status
        record.result = result
        record.finished = time.time()
        self.store.update(record.id, status=status, result=result, finished=record.finished)
        level = self.log.info if status == TaskStatus.COMPLETED else self.log.warning
        level("task %d %s: %s", record.id, status.lower(), _short(result))
        self._emit(_EVENT_FOR[status], record)
        self._publish_queue()

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------

    def _emit(self, name: str, record: TaskRecord) -> None:
        payload = {"id": record.id, "goal": record.goal, "source": record.source, "status": str(record.status)}
        if record.result:
            payload["result"] = record.result
        self.push(name, payload)

    def _publish_queue(self) -> None:
        open_tasks = self.store.list(OPEN, limit=self.max_queued)
        self.push(QUEUE, [_brief(r) for r in reversed(open_tasks)])


def _brief(record: TaskRecord) -> dict:
    data = {"id": record.id, "goal": record.goal, "status": str(record.status), "source": record.source}
    if record.result:
        data["result"] = record.result
    return data


def _short(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
