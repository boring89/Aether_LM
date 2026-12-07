"""Component lifecycle (spec §39)."""

from __future__ import annotations

import threading
from enum import StrEnum
from typing import Callable


class LifecycleState(StrEnum):
    CREATED = "CREATED"
    INITIALIZING = "INITIALIZING"
    READY = "READY"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    ERROR = "ERROR"


S = LifecycleState

TRANSITIONS: dict[LifecycleState, frozenset[LifecycleState]] = {
    S.CREATED: frozenset({S.INITIALIZING, S.ERROR}),
    S.INITIALIZING: frozenset({S.READY, S.ERROR}),
    S.READY: frozenset({S.RUNNING, S.STOPPING, S.ERROR}),
    S.RUNNING: frozenset({S.PAUSED, S.STOPPING, S.ERROR}),
    S.PAUSED: frozenset({S.RUNNING, S.STOPPING, S.ERROR}),
    S.STOPPING: frozenset({S.STOPPED, S.ERROR}),
    S.STOPPED: frozenset({S.INITIALIZING}),
    S.ERROR: frozenset({S.INITIALIZING, S.STOPPING}),
}

ACTIVE = frozenset({S.RUNNING, S.PAUSED})


class LifecycleError(RuntimeError):
    pass


class Lifecycle:

    def __init__(self, on_change: Callable[[LifecycleState, LifecycleState], None] | None = None):
        self._state = S.CREATED
        self._lock = threading.Lock()
        self._on_change = on_change

    @property
    def state(self) -> LifecycleState:
        return self._state

    def can(self, target: LifecycleState) -> bool:
        return target in TRANSITIONS[self._state]

    def transition(self, target: LifecycleState) -> LifecycleState:
        with self._lock:
            previous = self._state
            if target not in TRANSITIONS[previous]:
                raise LifecycleError(f"cannot go from {previous} to {target}")
            self._state = target

        if self._on_change is not None:
            self._on_change(previous, target)

        return previous
