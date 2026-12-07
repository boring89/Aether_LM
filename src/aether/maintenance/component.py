"""Maintenance component (M15): Aether looks after itself.

Every tick it checks itself: the components (from the Supervisor), its files
(``StateKeeper.check``), the disk and the model server. On a schedule, and
before risky moments on request, it snapshots its state and signs the
snapshot into the life log (M14), so a later rollback can be traced. What it
finds is published as ``Maintenance.Current.Report`` and problems as
``Maintenance.Problem`` events.

Quarantined components are retried by the core's Supervisor (probation);
Maintenance reports them. Files are repaired at the next start (``preflight``); a damaged file found
while running triggers a fresh snapshot of everything *else*, so the repair
has the newest good copies to work from.
"""

from __future__ import annotations

import time
import urllib.request
from typing import Callable

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .state import StateKeeper

REPORT = "Maintenance.Current.Report"
PROBLEM = "Maintenance.Problem"


class Maintenance(AbstractComponent):
    name = "Maintenance"
    tick_interval = 30.0
    hang_timeout = 600.0  # a snapshot of a large memory can take a while

    def __init__(self, keeper: StateKeeper, *, snapshot_every: float = 6 * 3600, check_every: float = 600.0,
                 supervisor_status: Callable[[], dict] | None = None, model_url: str | None = None,
                 verify_life: Callable[[], tuple] | None = None, record: Callable[[str, dict], None] | None = None,
                 boot: dict | None = None, clock=time.time):
        super().__init__()
        self.keeper = keeper
        self.snapshot_every = snapshot_every
        self.check_every = check_every
        self.supervisor_status = supervisor_status
        self.model_url = model_url
        self.verify_life = verify_life
        self.record = record
        self.boot = boot or {}
        self.clock = clock
        self._last_snapshot = 0.0
        self._last_check = 0.0
        self.report: dict = {}

    def define(self, dmz):
        dmz.current(REPORT, Schema(dict), "Aether's latest self-check")
        dmz.event(PROBLEM, Schema.struct(kind=str, detail=str), "Self-maintenance found a problem")
        dmz.capability("Maintenance.Status", None, "Aether's health: components, files, disk, model, snapshots",
                       Risk.LOW)
        dmz.capability("Maintenance.Check", None, "Run a full self-check now", Risk.LOW)
        dmz.capability("Maintenance.Snapshot", Schema.struct(label=Schema(str, optional=True)),
                       "Snapshot Aether's whole state (memory, learned modules, identity, tasks)", Risk.LOW)
        dmz.capability("Maintenance.Restore", Schema.struct(snapshot=Schema(str, description="Snapshot name")),
                       "Roll Aether's state back to a snapshot at the next start (memories since are lost)",
                       Risk.HIGH)

    def on_initialize(self):
        if self.keeper.snapshots():
            self._last_snapshot = self.clock()  # one exists; wait a full period before the next
        if self.boot.get("repaired") or self.boot.get("lost") or self.boot.get("rolled_back_to"):
            self._record("repaired", self.boot)

    def _record(self, kind: str, data: dict) -> None:
        if self.record is not None:
            try:
                self.record(kind, data)
            except Exception as exc:
                self.log.warning("could not record %s: %s", kind, exc)

    def _model_ok(self) -> bool | None:
        if not self.model_url:
            return None
        try:
            base = self.model_url.split("/v1/")[0]
            with urllib.request.urlopen(f"{base}/health", timeout=2) as response:
                return response.status == 200
        except Exception:
            return False

    def check(self) -> dict:
        self._last_check = self.clock()
        files = self.keeper.check(self.verify_life)
        components = self.supervisor_status() if self.supervisor_status else {}
        report = {"time": round(self.clock()), "files": files, "components": components,
                  "model_server": self._model_ok(), "boot": self.boot}
        report["ok"] = files["ok"] and not components.get("quarantined") and report["model_server"] is not False
        for name, problem in files["problems"].items():
            self.push(PROBLEM, {"kind": "file", "detail": f"{name}: {problem}"})
        if files.get("low_disk"):
            self.push(PROBLEM, {"kind": "disk", "detail": f"{files['free_mb']} MB free"})
        if report["model_server"] is False:
            self.push(PROBLEM, {"kind": "model", "detail": "the model server does not answer"})
        for name, reason in components.get("quarantined", {}).items():
            self.push(PROBLEM, {"kind": "component", "detail": f"{name} quarantined: {reason}"})
        if files["problems"]:
            # keep the newest good copies of everything else; the damaged file is repaired at the next start
            self.snapshot("after damage found")
        self.report = report
        self.push(REPORT, report)
        return report

    def snapshot(self, label: str = "scheduled") -> dict:
        self._last_snapshot = self.clock()
        result = self.keeper.snapshot(label)
        self._record("state_snapshot", {**result, "label": label})
        return result

    def tick(self):
        now = self.clock()
        if now - self._last_check >= self.check_every:
            self.check()
        if now - self._last_snapshot >= self.snapshot_every:
            self.snapshot()

    def on_request(self, name, params):
        if name == "Maintenance.Status":
            return Result.completed(source=self.name, value=self.report or self.check())
        if name == "Maintenance.Check":
            return Result.completed(source=self.name, value=self.check())
        if name == "Maintenance.Snapshot":
            return Result.completed(source=self.name, value=self.snapshot((params or {}).get("label") or "asked"))
        if name == "Maintenance.Restore":
            staged = self.keeper.stage_restore(params["snapshot"])
            self._record("rollback_staged", staged)
            return Result.completed(source=self.name, value=staged)
        return super().on_request(name, params)
