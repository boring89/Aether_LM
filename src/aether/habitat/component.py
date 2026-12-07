"""Habitat component: lifecycle, limits and snapshots of the sandboxed world (M4)."""

from __future__ import annotations

import time
from collections import deque

from ..core import AbstractComponent, ComponentError, Result, Schema
from ..security import Risk
from .host import Habitat, HabitatError


STATUS = "Habitat.Current.Status"
ALERT = "Habitat.Alert"


class HabitatComponent(AbstractComponent):
    name = "Habitat"
    tick_interval = 1.0

    def __init__(self, habitat: Habitat, max_restarts_per_hour: int = 3):
        super().__init__()
        self.habitat = habitat
        self.max_restarts_per_hour = max_restarts_per_hour
        self._restarts: deque[float] = deque()
        self._given_up = False

    def define(self, dmz):
        dmz.current(STATUS, Schema(dict), "State, pid, memory and disk use of the habitat")
        dmz.event(ALERT, Schema.struct(reason=str, action=str), "The habitat broke a limit or crashed")
        name = Schema(str, description="Snapshot name: letters, digits, - _ .")
        dmz.capability("Habitat.Snapshot", Schema.struct(name=name), "Save a snapshot of the whole habitat", Risk.MEDIUM)
        dmz.capability("Habitat.Snapshots", None, "List habitat snapshots", Risk.LOW)
        dmz.capability("Habitat.Restore", Schema.struct(name=name),
                       "Replace the whole habitat with a snapshot (discards later changes)", Risk.HIGH)
        dmz.capability("Habitat.Status", None, "Habitat state and resource use", Risk.LOW)

    def on_initialize(self):
        self.habitat.start()
        self._publish()

    def on_stop(self):
        self.habitat.stop()

    def tick(self):
        if self._given_up:
            return
        fault = self.habitat.check()
        if fault is not None:
            self._recover(fault)
        self._publish()

    def _recover(self, fault: str) -> None:
        now = time.monotonic()
        while self._restarts and now - self._restarts[0] > 3600:
            self._restarts.popleft()
        if len(self._restarts) >= self.max_restarts_per_hour:
            self._given_up = True
            self.habitat.stop()
            self.log.error("habitat keeps failing (%s); leaving it stopped", fault)
            self.push(ALERT, {"reason": fault, "action": "stopped"})
            return
        self._restarts.append(now)
        self.push(ALERT, {"reason": fault, "action": "restarted"})
        try:
            self.habitat.restart(fault)
        except HabitatError as exc:
            self._error_count += 1
            self.log.error("habitat restart failed: %s", exc)

    def status(self) -> dict:
        alive = self.habitat.alive()
        return {
            "state": "running" if alive else ("stopped" if self._given_up else "down"),
            "pid": self.habitat.pid if alive else None,
            "rss_mb": round(self.habitat.rss_mb() or 0, 1) if alive else 0,
            "disk_mb": round(self.habitat.disk_mb(), 2),
            "restarts": self.habitat.restarts,
            "last_fault": self.habitat.last_fault,
            "sandboxed": self.habitat.sandbox,
        }

    def _publish(self) -> None:
        self.push(STATUS, self.status())

    def on_request(self, name, params):
        try:
            if name == "Habitat.Status":
                return Result.completed(source=self.name, value=self.status())
            if name == "Habitat.Snapshots":
                return Result.completed(source=self.name, value=self.habitat.snapshots())
            if name == "Habitat.Snapshot":
                self.habitat.snapshot(params["name"])
                return Result.completed(source=self.name, message=f"saved snapshot {params['name']}")
            if name == "Habitat.Restore":
                self.habitat.restore(params["name"])
                self._given_up = False
                return Result.completed(source=self.name, message=f"restored snapshot {params['name']}")
        except HabitatError as exc:
            return self.reject(exc.code if exc.code != "NOT_FOUND" else ComponentError.NOT_FOUND, str(exc))
        return super().on_request(name, params)
