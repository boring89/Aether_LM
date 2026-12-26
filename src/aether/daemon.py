"""Aether as a long-running process (M18).

``python -m aether.daemon run`` starts Aether with no terminal attached, the
way launchd keeps it alive (see ``scripts/com.aether.daemon.plist``). It is
controlled through a UNIX socket that only this user can open
(``<data>/aether.sock``, mode 0600), with one JSON request per connection:

    python -m aether.daemon status
    python -m aether.daemon top              # a live view in the terminal, like htop (q quits)
    python -m aether.daemon say "what is on my todo list?"
    python -m aether.daemon inbox            # replies and notices since last asked
    python -m aether.daemon peek             # the same, without taking them
    python -m aether.daemon visit WHO TEXT   # someone else talks with Aether; prints its answer
    python -m aether.daemon approvals        # HIGH-risk requests waiting for you
    python -m aether.daemon approve 3 yes
    python -m aether.daemon stop
    python -m aether.daemon sleep [WHY]      # stop Aether and its model server: the computer is needed (M30)
    python -m aether.daemon wake             # start them again, the model server first
    python -m aether.daemon plist > ~/Library/LaunchAgents/com.aether.daemon.plist   # you install it

The launchd agent is not installed for you: printing it is all this does.

SIGTERM (launchd stopping it) stops Aether cleanly: the life log records
that it slept, and the stores are closed.
"""

from __future__ import annotations

import faulthandler
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
from collections import deque
from pathlib import Path

from aether.config import settings

SOCKET = settings.DATA_DIR / "aether.sock"
PIDFILE = settings.DATA_DIR / "aether.pid"


class Daemon:

    def __init__(self, app, path: Path = SOCKET):
        self.app = app
        self.path = Path(path)
        self.inbox: deque = deque(maxlen=200)
        self.inbox_path = self.path.with_name("inbox.json")  # kept across restarts: letters wait for the user
        try:
            self.inbox.extend(json.loads(self.inbox_path.read_text()))
        except (OSError, ValueError):
            pass
        self._notes_seen = 0.0
        self._visit_reply: list = []  # M30: a visitor's reply goes back to the visitor, not to the user's inbox
        self._visiting = threading.Event()
        self._visit_done = threading.Event()
        self.started = time.time()
        self._stop = threading.Event()
        self.exit_code = 0  # M43 S2: updates.RESTART after an update applied at sleep
        self.yielder = None  # M30: steps aside while something else keeps the GPU busy (aether.hosting)
        self.visitor = None  # 12-10: Claude comes by now and then (aether.visitor), if there is an API key
        self.last_user = 0.0  # when the user last talked with Aether or read its inbox
        self._late_visits = 0  # visits that gave up waiting: their answer still comes, and is not the user's
        self.yield_every = 60.0

    def _yield_loop(self) -> None:
        while not self._stop.wait(self.yield_every):
            try:
                self.yielder.step()
            except Exception:  # noqa: BLE001 - a failed sample must not end the watch
                logging.getLogger("aether.Daemon").warning("yield check failed", exc_info=True)

    def _visitor_loop(self) -> None:
        while not self._stop.wait(self.visitor.check_every):
            try:
                self.visitor.step()
            except Exception:  # noqa: BLE001 - a failed visit must not end the visits
                logging.getLogger("aether.Daemon").warning("visitor check failed", exc_info=True)

    def visitor_ready(self) -> str | None:
        """Why Claude should not visit now, or None. Never while the user may be waiting for a reply."""
        from aether.components.lm.meter import METER
        drives = self.app.drives
        if drives is None:
            return "no drives"
        if time.time() - self.last_user < self.visitor.quiet_after:
            return "the user was here lately"
        if drives.asleep():
            return "asleep"
        if getattr(drives, "held", None):
            return "stepped aside"
        if self._visiting.is_set() or METER.active(within=120.0) or hosting_vm_running(self.app):
            return "busy"
        return None

    def visit_as(self, who: str, text: str) -> str | None:
        """One message of a visit and Aether's answer. None ends the visit, and the visit ends as soon as the
        user talks: Aether answers in order, so a second visitor message could take the user's reply."""
        if time.time() - self.last_user < self.visitor.quiet_after:
            return None
        return self.handle({"op": "visit", "visitor": who, "text": text, "timeout": 300}).get("reply")

    def _save_inbox(self) -> None:
        try:
            tmp = self.inbox_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(list(self.inbox), ensure_ascii=False))
            tmp.replace(self.inbox_path)
        except OSError:
            pass

    def _collect(self) -> None:
        while not self._stop.is_set():
            reply = self.app.ui.wait_reply(0.5)
            if reply is not None and self._visiting.is_set():
                self._visit_reply.append(reply)
                self._visiting.clear()
                self._visit_done.set()
            elif reply is not None and self._late_visits:
                self._late_visits -= 1  # answers come in order: this one is the late answer to a visitor
                logging.getLogger("aether.Daemon").info("a late answer to a visitor, not for the inbox: %.80r", reply)
            elif reply is not None:
                self.inbox.append({"time": time.time(), "text": reply})
                self._save_inbox()
            drives = self.app.drives
            if drives is not None:  # M22: notes Aether left for when the user is back
                for note in [n for n in drives.notes if n["time"] > self._notes_seen]:
                    self.inbox.append({"time": note["time"], "text": note["text"], "from": "Drives"})
                    self._save_inbox()
                    self._notes_seen = note["time"]

    def _outlook(self) -> list[dict]:
        try:
            return self.app.drives.outlook() if self.app.drives is not None else []
        except Exception as exc:  # noqa: BLE001 - a status question must not fail on its newest line
            return [{"what": "outlook", "at": None, "due": False, "why": f"unknown: {exc}"}]

    def handle(self, request: dict) -> dict:
        op = request.get("op")
        if op == "status":
            health = {n: h.healthy for n, h in self.app.core.health().items()}
            report = self.app.maintenance.report if self.app.maintenance else {}
            return {"up_hours": round((time.time() - self.started) / 3600, 2), "healthy": health,
                    "quarantined": self.app.core.supervisor.quarantined, "inbox": len(self.inbox),
                    "deferred": len(self.app.lm.deferred), "resources": report.get("resources"),
                    "leaks": report.get("leaks", []),
                    "mood": dict(self.app.drives.mood) if self.app.drives is not None else None,
                    "asleep": self.app.drives.asleep() if self.app.drives is not None else None,
                    "goals": [g["text"] for g in self.app.drives.open_goals()] if self.app.drives is not None else [],
                    "outlook": self._outlook(), "model_use": _model_use(),
                    "subconscious": self.app.drives.subconscious_report() if self.app.drives is not None else None,
                    "yield": self.yielder.status() if self.yielder is not None else None,
                    "model": _model_where(self.app), "vm": _vm_state(self.app), "online": _online_state(self.app),
                    "visitor": self.visitor.status() if self.visitor is not None else None}
        if op == "wake":  # come back now from stepping aside; the model server takes a minute or two
            if self.yielder is None or not self.yielder.yielding:
                return {"awake": True}
            threading.Thread(target=self.yielder.resume, daemon=True).start()
            return {"awake": False, "note": "starting the model server; ask status in a minute or two"}
        if op == "say":
            self.last_user = time.time()
            result = self.app.ui.say(str(request.get("text", "")))
            return {"accepted": result.ok, "note": "the reply will be in the inbox"}
        if op == "inbox":
            items = list(self.inbox)
            if not request.get("peek"):  # peek: read without taking (a visitor must not take the user's letters)
                self.last_user = time.time()
                self.inbox.clear()
                self._save_inbox()
            return {"messages": items}
        if op == "visit":  # M30: someone other than the user talks with Aether and waits for the answer
            who = str(request.get("visitor") or "visitor")[:40]
            self._visit_reply.clear()
            self._visit_done.clear()
            self._visiting.set()
            result = self.app.ui.say(str(request.get("text", "")), visitor=who)
            if not result.ok:
                self._visiting.clear()
                return {"accepted": False}
            answered = self._visit_done.wait(float(request.get("timeout", 300)))
            if not answered:
                self._late_visits += 1
            self._visiting.clear()
            return {"accepted": True, "reply": self._visit_reply[0] if answered and self._visit_reply else None}
        if op == "approvals":
            pending = []
            while (item := self.app.ui.next_approval()) is not None:
                pending.append(item)
            self._pending = getattr(self, "_pending", {}) | {p["id"]: p for p in pending}
            return {"pending": list(self._pending.values())}
        if op == "approve":
            approval = int(request["id"])
            getattr(self, "_pending", {}).pop(approval, None)
            result = self.app.ui.approve(approval, bool(request.get("allow")))
            return {"ok": result.ok, "message": result.message}
        if op == "stop":
            self._stop.set()
            return {"stopping": True}
        return {"error": f"unknown op {op!r}"}

    def serve(self) -> None:
        self.path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)  # the socket is born 0600: only this user may talk to Aether
        try:
            server.bind(str(self.path))
        finally:
            os.umask(old)
        server.listen(4)
        server.settimeout(0.5)
        threading.Thread(target=self._collect, daemon=True).start()
        if self.yielder is not None:
            threading.Thread(target=self._yield_loop, daemon=True).start()
        if self.visitor is not None:
            threading.Thread(target=self._visitor_loop, daemon=True).start()
        if self.hot_updates is not None:
            threading.Thread(target=self._hot_loop, name="aether-updates", daemon=True).start()
        try:
            while not self._stop.is_set():
                try:
                    conn, _ = server.accept()
                except socket.timeout:
                    continue
                with conn:
                    conn.settimeout(10)
                    data = b""
                    while not data.endswith(b"\n"):
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    try:
                        reply = self.handle(json.loads(data or b"{}"))
                    except Exception as exc:
                        reply = {"error": str(exc)}
                    conn.sendall(json.dumps(reply, ensure_ascii=False, default=str).encode() + b"\n")
        finally:
            server.close()
            self.path.unlink(missing_ok=True)

    def stop(self, *_):
        self._stop.set()

    hot_updates = None  # M43 S4: set by run(); a staged update that needs no restart goes in within a minute

    def _hot_loop(self) -> None:
        while not self._stop.wait(60):
            try:
                self.hot_updates()
            except Exception:  # noqa: BLE001 - a failed check waits for the next minute, or for her sleep
                logging.getLogger("aether.Daemon").warning("hot update failed", exc_info=True)


def run() -> int:
    from aether.app.application import Application
    from aether.habitat import sandbox_available
    from aether.infrastructure.logging import configure
    import logging

    configure(logging.WARNING)
    habitat = settings.HABITAT and sandbox_available()
    app = Application(autonomy=True, habitat=habitat, network=settings.NETWORK, body=settings.BODY,
                      selfmod=settings.SELFMOD, rehearse=settings.REHEARSE, workshop=settings.WORKSHOP)
    if app.drives is not None:  # 12-10: the long run's pace, not the tests'; 12-13: by group (settings.PACES)
        if settings.DRIVES_LANES >= 2:  # 12-13: a background lane next to the foreground one (drives.lanes)
            app.drives.enable_lanes()
        app.drives.desktop_on = settings.DESKTOP  # M39: using the VM's desktop, in the daemon only
        app.drives.reflex_on = settings.REFLEX  # M43: reflex games, in the daemon only
        app.drives.arcade_on = settings.VM_ARCADE  # M55: the real-time games, in the daemon only
        app.drives.chess_practice = settings.CHESS_PRACTICE  # 12-19: chess learned at sleep, daemon only
        _pace(app, "local" if settings.is_local_url(settings.MODEL_URL) else "remote")
    _attach_eyes(app)  # M40: the eyes on the workshop's desktop, in the daemon only
    daemon = Daemon(app)
    daemon.yielder = _standby(app) if not settings.is_local_url(settings.MODEL_URL) else _yielder(app)
    daemon.visitor = _visitor(daemon)
    if app.drives is not None:  # M43 S2: staged updates go in at her next sleep
        app.drives.update_hook = _update_hook(daemon)
    daemon.hot_updates = _hot_updates(daemon)  # M43 S4: or at once, when they need no restart
    try:  # 12-18: which commit runs, for staging and the hot path (updates.mark_running)
        from aether import updates
        updates.mark_running(settings.PROJECT_ROOT, settings.DATA_DIR)
    except Exception as exc:  # noqa: BLE001 - not a git checkout: staging falls back to HEAD
        logging.getLogger("aether.Daemon").warning("could not record the running commit: %s", exc)
    signal.signal(signal.SIGTERM, daemon.stop)
    signal.signal(signal.SIGINT, daemon.stop)
    PIDFILE.write_text(str(os.getpid()))
    app.start()
    try:
        daemon.serve()
    finally:
        app.stop()
        PIDFILE.unlink(missing_ok=True)
    return daemon.exit_code


def _model_use() -> dict:
    from aether.components.lm.meter import METER
    return METER.report()


def _vm_state(app) -> dict | None:
    """The VM component's own word on its VM (12-13): up or not, and on which computer. None without one."""
    vm = getattr(app, "vm", None)
    if vm is None:
        return None
    try:
        return vm.running()
    except Exception as exc:  # noqa: BLE001 - a status question must not fail on the VM
        return {"alive": False, "host": "unknown", "error": str(exc)[:120]}


def _online_state(app) -> dict:
    """M42: the online VM and its proxy as the component last saw them (no ssh here): enabled, state (on, off,
    cut, absent, unknown), today's numbers, the cut, and when it was asked. Without the component, only whether
    AETHER_VM_NET is on (on with no component: AETHER_VM_HOST does not name the G16)."""
    online = getattr(app, "online", None)
    if online is None:
        return {"enabled": bool(settings.VM_NET), "registered": False}
    try:
        return {**online.report(), "registered": True}
    except Exception as exc:  # noqa: BLE001 - a status question must not fail on the online VM
        return {"enabled": True, "registered": True, "state": "unknown", "error": str(exc)[:120]}


def hosting_vm_running(app=None) -> bool:
    """Is the workshop VM up (Aether is making or playing something)? 12-13: the VM component is asked first,
    since a VM on the G16 is no aether-vm process here; then, as before, any aether-vm process on this Mac
    (one the component does not own, from an earlier daemon or a provision run, still counts)."""
    import subprocess
    state = _vm_state(app) if app is not None else None
    if state is not None and state.get("alive"):
        return True
    try:
        return subprocess.run(["pgrep", "-q", "aether-vm"], timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _model_busy() -> bool:
    """Whether the model server is answering something now (its /slots; a local stand-in counts as idle)."""
    import requests
    url = settings.MODEL_URL
    if settings.is_local_url(url):
        return False
    try:
        base = url.split("/v1/")[0]
        slots = requests.get(base + "/slots", headers={"Authorization": "Bearer " + settings.model_key()},
                             timeout=5).json()
        return any(s.get("is_processing") for s in slots)
    except Exception:  # noqa: BLE001 - unknown is busy: the update waits
        return True


def _update_hook(daemon, root: Path | None = None):
    """M43 S2: the drives' last sleep step. Applies a staged update when the restart rules hold, records it in
    the life log, and stops the daemon with ``updates.RESTART`` so launchd starts the new version."""
    from aether import updates
    app = daemon.app
    root = root or settings.PROJECT_ROOT

    def vms_alive() -> bool:
        vm, online = getattr(app, "vm", None), getattr(app, "online", None)
        if vm is not None and (vm.running().get("alive") or vm.running().get("stop_owed")):
            return True
        return online is not None and bool(online.vm.known_alive())

    def hook() -> str:
        reason = updates.why_not(settings.DATA_DIR, settings.DATA_DIR / "conversation.db", vms_alive, _model_busy)
        if reason:
            return f"waits: {reason}"
        done = updates.apply(root, settings.DATA_DIR)
        if app.drives is not None and app.drives.record:
            app.drives.record("updated", {"from": done["base"][:10], "to": done["commit"][:10],
                                          "what": done["what"][:200]})
        daemon.exit_code = updates.RESTART
        daemon._stop.set()
        return f"applied {done['commit'][:10]}; restarting"

    return hook


def _hot_updates(daemon, root: Path | None = None):
    """M43 S4: once a minute, a staged update that touches only swappable packages (or nothing that runs) goes in
    at once, without a restart; anything else waits for her sleep (``_update_hook``)."""
    from aether import updates
    app = daemon.app
    root = root or settings.PROJECT_ROOT

    def replaced(old, new) -> None:  # the application's own references follow the swap
        for key, value in list(vars(app).items()):
            if value is old:
                setattr(app, key, new)

    def check() -> dict | None:
        done = updates.apply_hot(root, settings.DATA_DIR, app.core, replaced)
        if done is not None and app.drives is not None and app.drives.record:
            app.drives.record("updated", {"from": done["base"][:10], "to": done["commit"][:10],
                                          "what": done["what"][:200], "hot": done["hot"],
                                          "swapped": done.get("swapped", []),
                                          **({"refused": done["refused"]} if done.get("refused") else {})})
        return done

    return check


def _visitor(daemon):
    """Claude's visits, or None: switched off, no drives, or no API key."""
    from aether import visitor

    if not settings.VISITOR or daemon.app.drives is None or not visitor.load_key():
        return None
    api = visitor.ClaudeAPI(key=visitor.load_key, model=settings.VISITOR_MODEL)
    lifelog = settings.DATA_DIR / "identity" / "lifelog.jsonl"
    found = visitor.Visitor(api, visit=lambda text: daemon.visit_as("Claude", text), ready=daemon.visitor_ready,
                            recent=lambda: visitor.recent_life(lifelog), readings=lambda: visitor.all_readings(lifelog),
                            state=settings.DATA_DIR / "visitor.json",
                            transcripts=settings.DATA_DIR / "visits", per_day=settings.VISITOR_PER_DAY,
                            daily_usd=settings.VISITOR_DAILY_USD, total_usd=settings.VISITOR_TOTAL_USD)
    found.turns = settings.VISITOR_TURNS
    logging.getLogger("aether.Daemon").warning("Claude visits are on (%s, %d a day, up to %d turns, $%.2f a day, %s in all)",
                                               settings.VISITOR_MODEL, found.per_day, found.turns, found.daily_usd,
                                               "no cap" if found.total_usd is None else f"${found.total_usd:.2f}")
    return found


def _away(app, reason: str | None) -> None:
    """Aether steps aside for the user's GPU (or comes back): its drives wait, and maintenance does not take the
    stopped model for a fault."""
    app.drives.held = reason
    if getattr(app, "maintenance", None) is not None:
        app.maintenance.model_away = reason


def _attach_eyes(app) -> None:
    """M40 (12-13): give the workshop desk its eyes (AETHER_EYES, on by default). The helper compiles in a
    background thread, so no open waits on it; until it is built, and if the build fails, the desk reads lines
    as in M39. Any trouble here leaves the eyes off, never the daemon down."""
    if not settings.EYES or getattr(app, "vm", None) is None:
        return
    try:
        if not app.vm.desk_offered():
            return
        from .perception.eyes import Eyes, EyesKit
        from .perception.eyes.namer import Namer
        from .perception.eyes.vocab import Vocabulary

        eyes = Eyes(EyesKit(), Vocabulary(settings.DATA_DIR / "mind" / "eyes.json"), Namer(timeout=30.0),
                    settings.EYES_NAMES_PER_DAY)
        app.vm.desk.eyes = eyes
        eyes.start()
    except Exception as exc:  # noqa: BLE001 - the desk keeps its M39 lines
        logging.getLogger(__name__).warning("the eyes were not attached: %s", exc)


def _pace(app, where: str | None) -> None:
    """12-13: the long run's pace by group; back to 1 while the model is on this computer, where every activity
    took ~3.5x the model time and the Mac shares its 16 GB with the user's Freqtrade."""
    from aether.drives.component import apply_paces
    if getattr(app, "drives", None) is not None:
        apply_paces(app.drives, settings.LOCAL_PACES if where == "local" else settings.PACES)
        # 12-13: one lane while the model is on this computer: the stand-in serves one request at a time
        app.drives.background_paused = "the model is on this computer" if where == "local" else None


def _model_where(app) -> dict | None:
    """M37: which model answered last and which are up (only with more than one model)."""
    model = getattr(app.lm, "model", None)
    model = getattr(model, "backend", model)
    if not hasattr(model, "status"):
        return None
    return {"current": getattr(model, "current", None), "models": model.status()}


def _standby(app):
    """M37: the model runs on another machine and this computer's server is its stand-in (aether.hosting)."""
    from aether import hosting

    identity = getattr(app, "identity", None)
    standby = hosting.Standby(
        remote_up=lambda: hosting.remote_ready(settings.MODEL_URL, settings.model_key()),
        local_loaded=lambda: hosting.loaded(hosting.SERVER),
        start_local=lambda: hosting.load(hosting.SERVER) and hosting.wait_for(hosting.model_ready, 240),
        stop_local=lambda: hosting.unload(hosting.SERVER),
        gpu_busy=lambda: (hosting.gpu_busy_average() or 0.0) >= hosting.Yielder.busy_gpu,
        hold=lambda reason: _away(app, reason),
        release=lambda: _away(app, None),
        record=(lambda kind, data: identity.log.append(kind, data)) if identity is not None else None,
        moved=lambda where: _pace(app, where))
    # it answers the daemon's yield loop and the status op like the Yielder does
    standby.yielding = False
    standby.resume = lambda: None
    return standby


def _yielder(app):
    """The watch that lets Aether step aside for other GPU work; None where it cannot work (no launchd
    agent for the model server, no GPU counter, no drives, or switched off with AETHER_YIELD=0)."""
    from aether.components.lm.meter import METER
    from aether import hosting

    if (not settings.YIELD or app.drives is None or not (hosting.AGENTS / f"{hosting.SERVER}.plist").exists()
            or not (hosting.loaded(hosting.SERVER) or hosting.YIELDED.exists())
            or hosting.gpu_busy_percent() is None):
        return None
    identity = getattr(app, "identity", None)
    return hosting.Yielder(
        # the GPU load is Aether's own while it is calling its model (Metal leaves the server's CPU low)
        sample=lambda: (hosting.gpu_busy_average(), 100.0 if METER.active() else hosting.server_cpu_percent()),
        hold=lambda reason: _away(app, reason),
        release=lambda: _away(app, None),
        stop_server=lambda: hosting.unload(hosting.SERVER),
        start_server=lambda: hosting.load(hosting.SERVER) and hosting.wait_for(hosting.model_ready, 240),
        record=(lambda kind, data: identity.log.append(kind, data)) if identity is not None else None,
        state=hosting.YIELDED)


PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>com.aether.daemon</string>
    <key>ProgramArguments</key>
    <array><string>{python}</string><string>-m</string><string>aether.daemon</string><string>run</string></array>
    <key>EnvironmentVariables</key><dict><key>PYTHONPATH</key><string>{src}</string></dict>
    <key>WorkingDirectory</key><string>{root}</string>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
    <key>ThrottleInterval</key><integer>30</integer>
    <key>ProcessType</key><string>Background</string>
    <key>StandardOutPath</key><string>{log}</string>
    <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>"""


def call(request: dict, path: Path = SOCKET, timeout: float = 30) -> dict:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    client.connect(str(path))
    with client:
        client.sendall(json.dumps(request).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = client.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data)


def listen_for_stack_dump() -> bool:
    """`kill -USR1 <pid>` writes every thread's Python stack to stderr (data/daemon.log under launchd).
    12-12: AetherLM stopped beating for half an hour with the model idle and no way to see where it was."""
    if not hasattr(signal, "SIGUSR1"):
        return False
    faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True, chain=False)
    return True


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "run":
        listen_for_stack_dump()
        return run()
    if argv[0] == "top":  # a live view in the terminal, like htop
        from aether.top import main as top
        return top(argv[1:])
    if argv[0] == "plist":
        print(PLIST.format(python=sys.executable, src=settings.PROJECT_ROOT / "src", root=settings.PROJECT_ROOT,
                           log=settings.DATA_DIR / "daemon.log"))
        return 0
    if argv[0] == "sleep":
        from aether import hosting
        print(json.dumps(hosting.pause(" ".join(argv[1:])), ensure_ascii=False, indent=1))
        return 0
    if argv[0] == "wake":
        from aether import hosting
        try:
            reply = call({"op": "wake"})  # it is running: it may only have stepped aside
        except (OSError, ValueError):
            reply = hosting.resume(ask=lambda: call({"op": "status"}))
        hosting.PAUSED.unlink(missing_ok=True)
        print(json.dumps(reply, ensure_ascii=False, indent=1))
        return 0
    ops = {"status": {}, "inbox": {}, "approvals": {}, "stop": {}}
    if argv[0] == "say" and len(argv) > 1:
        request = {"op": "say", "text": " ".join(argv[1:])}
    elif argv[0] == "visit" and len(argv) > 2:  # visit <who> <text>
        request = {"op": "visit", "visitor": argv[1], "text": " ".join(argv[2:])}
    elif argv[0] == "peek":
        request = {"op": "inbox", "peek": True}
    elif argv[0] == "approve" and len(argv) > 2:
        request = {"op": "approve", "id": argv[1], "allow": argv[2].lower() in ("yes", "y", "allow", "1")}
    elif argv[0] in ops:
        request = {"op": argv[0]}
    else:
        print(__doc__)
        return 2
    try:
        print(json.dumps(call(request), ensure_ascii=False, indent=1))
    except (FileNotFoundError, ConnectionRefusedError):
        print("Aether is not running (python -m aether.daemon run)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
