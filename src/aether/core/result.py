"""Uniform result model shared by every Core API (spec §42–43)."""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .runtime.clock import Clock


CORE = "AetherCore"
SECURITY = "SecurityCore"


class Status(StrEnum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMEOUT = "TIMEOUT"


OK_STATUSES = frozenset({Status.ACCEPTED, Status.RUNNING, Status.COMPLETED})


class CoreError(StrEnum):
    """Structural rejections, decided by AetherCore or SecurityCore."""

    INVALID_TYPE = "INVALID_TYPE"
    INVALID_RANGE = "INVALID_RANGE"
    UNKNOWN_DATA = "UNKNOWN_DATA"
    NO_PERMISSION = "NO_PERMISSION"
    INVALID_CAPABILITY = "INVALID_CAPABILITY"
    NOT_WRITABLE = "NOT_WRITABLE"
    NOT_OWNER = "NOT_OWNER"
    NOT_AVAILABLE = "NOT_AVAILABLE"
    COMPONENT_UNAVAILABLE = "COMPONENT_UNAVAILABLE"
    TIMEOUT = "TIMEOUT"


class ComponentError(StrEnum):
    """Runtime rejections, decided by the component that owns the data.

    Components may also use their own code strings.
    """

    BUSY = "BUSY"
    UNAVAILABLE = "UNAVAILABLE"
    UNSAFE = "UNSAFE"
    HARDWARE_ERROR = "HARDWARE_ERROR"
    OVERHEAT = "OVERHEAT"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL_ERROR = "INTERNAL_ERROR"


@dataclass(frozen=True)
class Result:
    status: Status
    code: str | None = None
    message: str = ""
    source: str = CORE
    timestamp: int = field(default_factory=Clock.get_current_time_nanosecond)
    value: Any = None

    @property
    def ok(self) -> bool:
        return self.status in OK_STATUSES

    @classmethod
    def accepted(cls, source: str = CORE, value: Any = None, message: str = "") -> Result:
        return cls(Status.ACCEPTED, None, message, source, value=value)

    @classmethod
    def completed(cls, source: str = CORE, value: Any = None, message: str = "") -> Result:
        return cls(Status.COMPLETED, None, message, source, value=value)

    @classmethod
    def rejected(cls, code: str, message: str = "", source: str = CORE) -> Result:
        return cls(Status.REJECTED, code, message, source)

    @classmethod
    def failed(cls, code: str, message: str = "", source: str = CORE) -> Result:
        return cls(Status.FAILED, code, message, source)


_ticket_ids = itertools.count(1)


class Ticket:
    """Handle for an asynchronous request (set / capability request).

    ``result`` is the immediate, Core-level answer (stage 1).
    ``wait()`` returns the component's final answer (stage 2).
    """

    def __init__(self, result: Result):
        self.id = next(_ticket_ids)
        self.result = result
        self._final: Result | None = None
        self._done = threading.Event()

        if not result.ok:
            self.resolve(result)

    @property
    def ok(self) -> bool:
        return self.result.ok

    def done(self) -> bool:
        return self._done.is_set()

    def resolve(self, result: Result) -> None:
        if self._done.is_set():
            return

        self._final = result
        self._done.set()

    def wait(self, timeout: float | None = None) -> Result:
        if not self._done.wait(timeout):
            return Result(Status.TIMEOUT, CoreError.TIMEOUT, "no final result within timeout")

        assert self._final is not None
        return self._final

    def __repr__(self) -> str:
        return f"Ticket(id={self.id}, result={self.result.status}, done={self.done()})"
