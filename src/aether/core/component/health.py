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

    @property
    def restartable(self) -> bool:
        """A failure a restart can fix (M15), as opposed to a slow heartbeat that is only reported."""
        return not self.healthy and not self.reason.startswith("no heartbeat")

    def as_dict(self) -> dict:
        data = asdict(self)
        data["state"] = str(self.state)
        return data
