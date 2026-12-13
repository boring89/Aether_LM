"""Sharing the computer (M30): Aether steps aside when its person needs the machine.

Aether lives on a laptop with 16 GB that its user also works on. Its language model holds about 5.5 GB of
memory and the GPU. Two ways to give them back:

- **By hand.** ``python -m aether.daemon sleep`` stops Aether and its model server (both launchd agents);
  ``wake`` starts the model server, waits for it, then starts Aether. For Aether it is a night's sleep: the
  life log says "slept" and "awoke", and memories, goals and mood are kept. A note in ``data/paused.json``
  tells ``scripts/longrun_check.py`` that this is the user's wish and not a fault.
- **By itself.** ``Yielder`` runs inside the daemon and looks once a minute at how busy the GPU is (the
  mean of a few readings). When someone else has kept it busy for five minutes (the GPU is in use while
  Aether's own model server is idle), the drives are held and the model server is stopped; the daemon
  itself stays (about 20 MB). When the GPU has been free for ten minutes, the model server is started
  again and the drives go on. Messages that arrive meanwhile wait, as they do whenever the model is
  offline (M18).

The rule looks only at the GPU. Memory pressure is left out on purpose: Aether's own model and workshop
VM lower free memory, and a rule that reacted to it would stop and start itself.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable

from .config import settings

DAEMON, SERVER = "com.aether.daemon", "com.aether.llama-server"
AGENTS = Path.home() / "Library" / "LaunchAgents"
PAUSED = settings.DATA_DIR / "paused.json"
YIELDED = settings.DATA_DIR / "yielded.json"
HEALTH = "http://127.0.0.1:8080/health"


def _run(*command: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


def loaded(label: str) -> bool:
    return _run("launchctl", "print", f"gui/{os.getuid()}/{label}").returncode == 0


def unload(label: str, wait: float = 90.0) -> bool:
    """Stop a launchd agent and wait until it is gone. True if it is not loaded afterwards."""
    if loaded(label):
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{label}")
        deadline = time.monotonic() + wait
        while loaded(label) and time.monotonic() < deadline:
            time.sleep(1.0)
    return not loaded(label)


def load(label: str) -> bool:
    """Start a launchd agent from its plist. launchd sometimes answers "Input/output error" right after a
    bootout, so it is tried a few times."""
    plist = AGENTS / f"{label}.plist"
    if loaded(label):
        return True
    if not plist.exists():
        return False
    for _ in range(4):
        if _run("launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)).returncode == 0 or loaded(label):
            return True
        time.sleep(3.0)
    return False


def model_ready(timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=timeout) as reply:
            return json.loads(reply.read() or b"{}").get("status") == "ok"
    except (OSError, ValueError):
        return False


def wait_for(ready: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ready():
            return True
        time.sleep(2.0)
    return ready()


def pause(reason: str = "") -> dict:
    """Stop Aether, then its model server. Aether first, so that it sleeps with its model still there."""
    PAUSED.write_text(json.dumps({"since": time.time(), "reason": reason}, ensure_ascii=False))
    return {"aether stopped": unload(DAEMON), "model server stopped": unload(SERVER)}


def resume(ask: Callable[[], dict] | None = None) -> dict:
    """Start the model server, wait until it can answer, then start Aether."""
    YIELDED.unlink(missing_ok=True)
    result = {"model server started": load(SERVER)}
    result["model ready"] = result["model server started"] and wait_for(model_ready, 240)
    result["aether started"] = load(DAEMON)
    if ask is not None and result["aether started"]:
        def answers() -> bool:
            try:
                return bool(ask())
            except (OSError, ValueError):
                return False
        result["aether answers"] = wait_for(answers, 120)
    PAUSED.unlink(missing_ok=True)
    return result


def paused() -> dict | None:
    try:
        return json.loads(PAUSED.read_text())
    except (OSError, ValueError):
        return None


# ----------------------------------------------------------------------
# By itself
# ----------------------------------------------------------------------

def gpu_busy_percent() -> float | None:
    """How busy the GPU is, 0..100, from IOKit; None if it cannot be read (no such counter here)."""
    try:
        out = _run("ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator", timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.findall(r'"Device Utilization %"=(\d+)', out)
    return max(float(v) for v in found) if found else None


def gpu_busy_average(readings: int = 6, apart: float = 2.0) -> float | None:
    """The mean of a few readings. One reading is a single instant and jumps about: an idle desktop gave
    0 to 31 within a minute, with a moment at 76 (measured 12-09), so no single one is acted on."""
    values = []
    for index in range(readings):
        value = gpu_busy_percent()
        if value is not None:
            values.append(value)
        if index + 1 < readings:
            time.sleep(apart)
    return sum(values) / len(values) if values else None


def server_cpu_percent() -> float:
    """CPU of Aether's own model server (0 if it is not running): busy means the GPU work is Aether's."""
    try:
        out = _run("ps", "-axo", "pcpu=,comm=", timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    return sum(float(line.split(None, 1)[0]) for line in out.splitlines()
               if line.strip().endswith("llama-server"))


class Yielder:
    """Decides, sample by sample, when Aether steps aside and when it comes back.

    ``sample()`` returns ``(gpu percent or None, CPU percent of the model server)``. ``hold(reason)`` and
    ``release()`` stop and restart the drives; ``stop_server()`` and ``start_server()`` do the same for the
    model server, each returning True on success. All of them are passed in, so the rule can be tested
    without a GPU or launchd.
    """

    busy_gpu = 60.0        # percent: at or above, with the model server idle, someone else is using the GPU
    free_gpu = 30.0        # percent: below, the GPU counts as free
    own_cpu = 25.0         # percent: above, the model server is working and the GPU load may be Aether's
    busy_samples = 5       # in a row (once a minute) before stepping aside
    free_samples = 10      # in a row before coming back
    settle = 20 * 60.0     # after coming back, not again for this long

    def __init__(self, sample, hold, release, stop_server, start_server, record=None,
                 clock: Callable[[], float] = time.time, state: Path | None = None):
        self.sample, self.hold, self.release = sample, hold, release
        self.stop_server, self.start_server = stop_server, start_server
        self.record, self.clock, self.state = record, clock, state
        self.busy = self.free = 0
        self.since: float | None = None
        self.back_at = 0.0
        self.last: dict = {}
        if state is not None and state.exists():  # the daemon was restarted while it had stepped aside
            try:
                self.since = float(json.loads(state.read_text())["since"])
                self.hold("the computer is busy")
            except (OSError, ValueError, KeyError, TypeError):
                state.unlink(missing_ok=True)

    @property
    def yielding(self) -> bool:
        return self.since is not None

    def step(self) -> str | None:
        """One sample. Returns "yielded" or "resumed" when the state changed."""
        gpu, own = self.sample()
        self.last = {"gpu": gpu, "model_server_cpu": own}
        if gpu is None:
            return None
        if not self.yielding:
            others = gpu >= self.busy_gpu and own < self.own_cpu
            self.busy = self.busy + 1 if others else 0
            if self.busy >= self.busy_samples and self.clock() - self.back_at >= self.settle:
                return self._yield(gpu)
            return None
        self.free = self.free + 1 if gpu < self.free_gpu else 0
        if self.free >= self.free_samples:
            return self.resume()
        return None

    def _yield(self, gpu: float) -> str | None:
        self.hold(f"the computer is busy (GPU {gpu:.0f}%)")
        if not self.stop_server():
            self.release()
            self.busy = 0
            return None
        self.since, self.busy, self.free = self.clock(), 0, 0
        if self.state is not None:
            self.state.write_text(json.dumps({"since": self.since, "gpu": gpu}))
        if self.record:
            self.record("yielded", {"gpu": gpu})
        return "yielded"

    def resume(self) -> str | None:
        """Come back now (also when the user asks for it)."""
        if not self.yielding:
            return None
        if not self.start_server():
            self.free = 0  # try again after another quiet stretch
            return None
        away = self.clock() - self.since
        self.since, self.free, self.back_at = None, 0, self.clock()
        if self.state is not None:
            self.state.unlink(missing_ok=True)
        self.release()
        if self.record:
            self.record("resumed", {"after_s": round(away)})
        return "resumed"

    def status(self) -> dict:
        return {"yielding": self.yielding, "since": self.since, **self.last}


# ----------------------------------------------------------------------
# M37: the model on another machine
# ----------------------------------------------------------------------

def remote_ready(url: str, key: str | None, timeout: float = 4.0) -> bool:
    """True if the llama-server behind ``url`` (a chat-completions URL) lists its model for our key.

    Not /health: it answers anyone (12-12, the G16 said "ok" to a wrong key), and a server that refuses the
    key must count as away, or the stand-in would be stopped while every request is refused."""
    base = url.split("/v1/")[0]
    request = urllib.request.Request(f"{base}/v1/models")
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return bool(json.loads(reply.read() or b"{}").get("data"))
    except (OSError, ValueError):
        return False


class Standby:
    """While the model runs on another machine, this computer's own model server is only a stand-in.

    Once a minute: when the other machine has answered ``up_samples`` times in a row, the local server is
    stopped (its memory and GPU go back to the user); when it has failed ``down_samples`` times in a row (the
    lid shut, the Wi-Fi gone), the local server is started, unless something else is using this GPU, and then
    the drives wait instead. Requests themselves switch at once (``FallbackModel``); this only decides whether
    the stand-in is running. Everything is passed in, so the rule is tested without launchd or a network.
    """

    up_samples = 2
    down_samples = 2

    def __init__(self, remote_up, local_loaded, start_local, stop_local, gpu_busy, hold, release, record=None,
                 moved=None):
        self.remote_up, self.local_loaded = remote_up, local_loaded
        self.moved = moved  # 12-13: told where the model went (the daemon slows Aether down on this computer)
        self.start_local, self.stop_local, self.gpu_busy = start_local, stop_local, gpu_busy
        self.hold, self.release, self.record = hold, release, record
        self.up = self.down = 0
        self.held = False
        self.where: str | None = None  # "remote" or "local", once known

    def step(self) -> str | None:
        """One sample. Returns "remote", "local" or "held" when the state changed."""
        if self.remote_up():
            self.up, self.down = self.up + 1, 0
        else:
            self.up, self.down = 0, self.down + 1
        if self.up >= self.up_samples:
            changed = None
            if self.local_loaded():
                self.stop_local()
            if self.held:
                self.held = False
                self.release()
            if self.where != "remote":
                changed = self._moved("remote")
            return changed
        if self.down >= self.down_samples:
            if self.local_loaded():
                if self.held:
                    self.held = False
                    self.release()
                return self._moved("local") if self.where != "local" else None
            if self.gpu_busy():
                if not self.held:
                    self.held = True
                    self.hold("the model machine is away and this computer's GPU is busy")
                    if self.record:
                        self.record("model_away", {})
                    return "held"
                return None
            if self.start_local():
                if self.held:
                    self.held = False
                    self.release()
                return self._moved("local")
        return None

    def _moved(self, where: str) -> str:
        self.where = where
        if self.record:
            self.record("model_moved", {"to": where})
        if self.moved:
            self.moved(where)
        return where

    def status(self) -> dict:
        return {"model_at": self.where, "held": self.held, "remote_up_in_row": self.up, "remote_down_in_row": self.down}
