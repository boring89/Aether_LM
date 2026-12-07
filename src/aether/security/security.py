"""SecurityCore: system-level permission enforcement (spec §47–50).

AetherCore asks SecurityCore before any cross-component get / set /
request / delivery. A component always has full access to its own DMZ.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass

from ..infrastructure.logging import get_logger
from .permission import Operation
from .policy import Policy


@dataclass(frozen=True)
class Decision:
    component: str
    operation: Operation
    target: str
    allowed: bool
    timestamp: int


class SecurityCore:
    NAME = "SecurityCore"

    def __init__(self, policy: Policy | None = None, audit_size: int = 1000):
        self.policy = policy if policy is not None else Policy()
        self._denials: deque[Decision] = deque(maxlen=audit_size)
        self._lock = threading.Lock()
        self.denied_count = 0
        self.log = get_logger(self.NAME)

    def is_allowed(self, component: str, operation: Operation | str, target: str) -> bool:
        """Check without recording (used for discovery)."""
        return self.policy.is_allowed(component, operation, target)

    def authorize(self, component: str, operation: Operation | str, target: str) -> bool:
        op = Operation(operation)
        allowed = self.policy.is_allowed(component, op, target)

        if not allowed:
            decision = Decision(component, op, target, False, time.monotonic_ns())
            with self._lock:
                self._denials.append(decision)
                self.denied_count += 1
            self.log.debug("DENY %s %s %s", component, op, target)

        return allowed

    def denials(self) -> list[Decision]:
        with self._lock:
            return list(self._denials)
