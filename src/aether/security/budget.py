"""Budgets: per-identity rate limits on capability use (M3).

Going over a budget is a denial (RATE_LIMITED), not a queue: a runaway loop
should stop, not wait.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from fnmatch import fnmatchcase


@dataclass(frozen=True)
class BudgetRule:
    component: str      # fnmatch pattern
    capability: str     # fnmatch pattern
    limit: int
    window: float       # seconds

    def applies(self, component: str, capability: str) -> bool:
        return fnmatchcase(component, self.component) and fnmatchcase(capability, self.capability)


DEFAULT_BUDGETS = (
    BudgetRule("*", "*", 30, 60),                        # any capability: 30 per minute per identity
    BudgetRule("*", "FileSystem.WriteFile", 60, 3600),
    BudgetRule("*", "FileSystem.DeleteFile", 10, 3600),
    BudgetRule("*", "Memory.Store", 60, 3600),
)


class Budgets:

    def __init__(self, rules: tuple[BudgetRule, ...] = DEFAULT_BUDGETS, clock=time.monotonic):
        self.rules = tuple(rules)
        self._clock = clock
        self._uses: dict[tuple[int, str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def consume(self, component: str, capability: str) -> tuple[bool, str, float]:
        """Record one use. Returns (allowed, reason, highest fraction of a budget used)."""

        now = self._clock()
        with self._lock:
            windows = []
            for index, rule in enumerate(self.rules):
                if not rule.applies(component, capability):
                    continue
                key = (index, component, capability)
                uses = self._uses.setdefault(key, deque())
                while uses and now - uses[0] >= rule.window:
                    uses.popleft()
                if len(uses) >= rule.limit:
                    return False, f"{rule.limit} per {rule.window:g}s for {capability}", 1.0
                windows.append((uses, rule))

            pressure = 0.0
            for uses, rule in windows:
                uses.append(now)
                pressure = max(pressure, len(uses) / rule.limit)
            return True, "", pressure
