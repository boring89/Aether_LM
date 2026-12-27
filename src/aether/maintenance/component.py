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

import os
import resource
import subprocess
import threading
import time
import urllib.request
from collections import deque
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
                 boot: dict | None = None, upkeep: dict[str, Callable[[], object]] | None = None,
                 upkeep_every: float = 86400.0, clock=time.time):
        super().__init__()
        self.keeper = keeper
        self.snapshot_every = snapshot_every
        self.check_every = check_every
        self.supervisor_status = supervisor_status
        self.model_url = model_url
        self.verify_life = verify_life
        self.record = record
        self.boot = boot or {}
        self.upkeep_jobs = upkeep or {}
        self.upkeep_every = upkeep_every
        self._last_upkeep = clock()  # not right at start: the first day's work comes first
        self.samples: deque = deque(maxlen=2000)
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
        dmz.capability("Maintenance.Upkeep", None,
                       "Run housekeeping now: prune undo history, rotate logs, optimize databases", Risk.LOW)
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

    model_away: str | None = None  # set while Aether has stepped aside and stopped its model on purpose

    def _model_ok(self) -> bool | None:
        """None when there is no model to check, or when it is down on purpose (12-11: a step-aside for the
        user's GPU counted twice as "the model server does not answer", and its mood said something inside
        was not right while nothing was)."""
        if not self.model_url or self.model_away:
            return None
        try:
            base = self.model_url.split("/v1/")[0]
            with urllib.request.urlopen(f"{base}/health", timeout=2) as response:
                return response.status == 200
        except Exception:
            return False

    # ------------------------------------------------------------------
    # M18: resources over a long life
    # ------------------------------------------------------------------

    @staticmethod
    def rss_mb() -> float:
        try:
            out = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True,
                                 text=True, timeout=5).stdout.strip()
            return round(int(out) / 1024, 1)
        except (OSError, ValueError, subprocess.SubprocessError):
            return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1)

    def sample(self) -> dict:
        try:
            fds = len(os.listdir("/dev/fd"))
        except OSError:
            fds = -1
        sample = {"t": self.clock(), "rss_mb": self.rss_mb(), "threads": threading.active_count(), "fds": fds}
        self.samples.append(sample)
        return sample

    def trend(self, key: str, hours: float = 24.0) -> float | None:
        """Least-squares growth of ``key`` per hour over the last ``hours`` (None with too few samples)."""
        now = self.clock()
        points = [(s["t"], s[key]) for s in self.samples if now - s["t"] <= hours * 3600]
        if len(points) < 6 or points[-1][0] - points[0][0] < 60:
            return None
        n = len(points)
        mean_t = sum(t for t, _ in points) / n
        mean_v = sum(v for _, v in points) / n
        var = sum((t - mean_t) ** 2 for t, _ in points)
        return sum((t - mean_t) * (v - mean_v) for t, v in points) / var * 3600 if var else 0.0

    leak_min_hours = 6.0  # 12-28: 4 h after a restart one arcade session read as "+156 MB/day", three times

    def leaks(self) -> list[str]:
        found = []
        last = self.samples[-1] if self.samples else None
        if last is None or last["t"] - self.samples[0]["t"] < self.leak_min_hours * 3600:
            return found
        for key, per_day, floor in (("rss_mb", 0.25, 300.0), ("threads", 0.5, 64), ("fds", 0.5, 200)):
            slope = self.trend(key)
            if last is None or slope is None:
                continue
            if last[key] > floor and slope * 24 > per_day * last[key]:
                found.append(f"{key} grows {slope * 24:+.0f}/day (now {last[key]})")
        return found

    def do_upkeep(self) -> dict:
        self._last_upkeep = self.clock()
        done = {}
        for name, job in self.upkeep_jobs.items():
            try:
                done[name] = job()
            except Exception as exc:
                done[name] = f"failed: {exc}"
                self.push(PROBLEM, {"kind": "upkeep", "detail": f"{name}: {exc}"})
        self._record("upkeep", {k: v if isinstance(v, (int, float, str, bool)) else str(v)[:200]
                                for k, v in done.items()})
        return done

    def check(self) -> dict:
        self._last_check = self.clock()
        files = self.keeper.check(self.verify_life)
        components = self.supervisor_status() if self.supervisor_status else {}
        report = {"time": round(self.clock()), "files": files, "components": components,
                  "model_server": self._model_ok(), "boot": self.boot,
                  "resources": self.samples[-1] if self.samples else self.sample()}
        leaks = self.leaks()
        if leaks:
            report["leaks"] = leaks
            for leak in leaks:
                self.push(PROBLEM, {"kind": "leak", "detail": leak})
        report["ok"] = files["ok"] and not components.get("quarantined") and report["model_server"] is not False
        for name, problem in files["problems"].items():
            # 12-19: said in the log too. Damage was found every 10 minutes for an hour, and nothing said what
            self.log.warning("damage found in %s: %s", name, problem)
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
        self.sample()
        if self.upkeep_jobs and now - self._last_upkeep >= self.upkeep_every:
            self.do_upkeep()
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
        if name == "Maintenance.Upkeep":
            return Result.completed(source=self.name, value=self.do_upkeep())
        if name == "Maintenance.Restore":
            staged = self.keeper.stage_restore(params["snapshot"])
            self._record("rollback_staged", staged)
            return Result.completed(source=self.name, value=staged)
        return super().on_request(name, params)
