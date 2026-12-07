"""Component health (spec §41). First version: state, heartbeat, error_count."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .lifecycle import LifecycleState


@dataclass(frozen=True)
class Health:
    component: str
    state: LifecycleState
    healthy: bool
    heartbeat_age: float | None
    uptime: float | None
    error_count: int
    pending: int
    reason: str = ""

    def as_dict(self) -> dict:
        data = asdict(self)
        data["state"] = str(self.state)
        return data
