"""Supervision (M15): keep components alive without letting one failure spread.

What counts as failed (``Health.healthy`` is False): ERROR state, a dead
thread, a thread stuck in one message past its ``hang_timeout``, or an
error storm (many handler exceptions in a short window).

What happens: restart at once, then with exponential backoff (base, 2*base, ...), at
most ``max_restarts`` within ``window`` seconds. A component that keeps
failing past that budget is **quarantined**: stopped, its capabilities
hidden from everyone so callers (and the LLM's tool list) route around it.
Quarantine is probation, not death: after ``cooloff`` seconds (doubling each
time it is quarantined again, up to ``max_cooloff``) it is tried once more,
because many failures come from outside (a dependency, a full disk) and pass.
The user can restart it at any time. A component that stays healthy for
``stable`` seconds earns its restart budget back.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RestartPolicy:
    base: float = 0.5
    max_delay: float = 30.0
    max_restarts: int = 5
    window: float = 600.0
    stable: float = 300.0
    cooloff: float = 60.0
    max_cooloff: float = 3600.0

    def delay(self, attempt: int) -> float:
        """Wait before restart ``attempt`` (2, 3, ...) since the previous one: base, 2*base, 4*base..."""
        return min(self.max_delay, self.base * (2 ** max(0, attempt - 2)))


@dataclass
class _Record:
    restarts: deque = field(default_factory=deque)
    failing_since: float | None = None
    healthy_since: float | None = None
    last_restart: float = 0.0
    reason: str = ""
    quarantines: int = 0
    quarantined_at: float = 0.0


class Supervisor:

    def __init__(self, policy: RestartPolicy | None = None, clock=time.monotonic):
        self.policy = policy or RestartPolicy()
        self.clock = clock
        self._records: dict[str, _Record] = {}
        self.quarantined: dict[str, str] = {}
        self.history: deque = deque(maxlen=200)

    def _record(self, name: str) -> _Record:
        return self._records.setdefault(name, _Record())

    def healthy(self, name: str) -> None:
        record = self._record(name)
        now = self.clock()
        record.failing_since = None
        if record.healthy_since is None:
            record.healthy_since = now
        elif now - record.healthy_since >= self.policy.stable and record.restarts:
            record.restarts.clear()  # stable long enough: the budget is earned back

    def decide(self, name: str, reason: str) -> str:
        """For an unhealthy component: "restart", "wait" (backoff) or "quarantine"."""
        if name in self.quarantined:
            return "wait"
        record = self._record(name)
        now = self.clock()
        record.healthy_since = None
        record.reason = reason
        if record.failing_since is None:
            record.failing_since = now
        while record.restarts and now - record.restarts[0] > self.policy.window:
            record.restarts.popleft()
        attempt = len(record.restarts) + 1
        if attempt > self.policy.max_restarts:
            self.quarantined[name] = reason
            record.quarantines += 1
            record.quarantined_at = now
            self.history.append({"component": name, "action": "quarantined", "reason": reason, "at": now,
                                 "cooloff": self.cooloff(name)})
            return "quarantine"
        if record.restarts and now - record.last_restart < self.policy.delay(attempt):
            return "wait"
        record.restarts.append(now)
        record.last_restart = now
        self.history.append({"component": name, "action": "restart", "attempt": attempt, "reason": reason,
                             "at": now, "down_for": round(now - record.failing_since, 3)})
        return "restart"

    def cooloff(self, name: str) -> float:
        record = self._record(name)
        return min(self.policy.max_cooloff, self.policy.cooloff * 2 ** max(0, record.quarantines - 1))

    def probation_due(self) -> list[str]:
        """Quarantined components whose cool-off is over: to be tried once more."""
        now = self.clock()
        due = [n for n in self.quarantined if now - self._record(n).quarantined_at >= self.cooloff(n)]
        for name in due:
            record = self._record(name)
            self.quarantined.pop(name, None)
            record.restarts.clear()
            record.restarts.append(now)
            record.last_restart = now
            self.history.append({"component": name, "action": "probation", "at": now,
                                 "after": round(now - record.quarantined_at, 1)})
        return due

    def release(self, name: str) -> None:
        """The user restarted it: a fresh budget."""
        self.quarantined.pop(name, None)
        self._records.pop(name, None)

    def attempts(self, name: str) -> int:
        return len(self._record(name).restarts)

    def status(self) -> dict:
        return {"quarantined": dict(self.quarantined),
                "restarts": {n: len(r.restarts) for n, r in self._records.items() if r.restarts},
                "recent": list(self.history)[-10:]}
