"""VM component: lifecycle, health and snapshots of the virtual machine world.

The VM is the pixel counterpart of the Habitat (M4/M8): a real Linux desktop
with no network device, reached only over vsock. ``VM.Checkpoint`` takes an
APFS clone of the disk before an Operator task acts in it, keeping the last
``keep_checkpoints``; ``VM.Restore`` (HIGH) brings one back, rebooting the VM.
Snapshots of a running VM are crash-consistent: what a program has not yet
written to disk is not in them.
"""

from __future__ import annotations

import base64
import re
import threading
import time
from collections import deque
from pathlib import Path

from ..core import AbstractComponent, ComponentError, Result, Schema
from ..security import Risk
from .backend import VMBackend
from .desktop import ACTIONS as DESK_ACTIONS, APPS as DESK_APPS, GAMES as DESK_GAMES, Desk, Reader, Refused
from .machine import VirtualMachine, VMError

STATUS = "VM.Current.Status"
ALERT = "VM.Alert"
WORKSHOP = "workshop"


class VMComponent(AbstractComponent):
    hang_timeout = None  # M15: its work can take minutes; the model and devices have their own timeouts
    name = "VM"
    tick_interval = 2.0
    status_name, alert_name = STATUS, ALERT  # M42: the online VM (vm/online.py) publishes its own
    # boot failures that booted nothing and so do not count against the restart budget (12-13: the G16 away)
    away_codes: tuple[str, ...] = ("VM_AWAY",)

    def __init__(self, vm: VMBackend, *, max_restarts_per_hour: int = 3, keep_checkpoints: int = 5,
                 boot_timeout: float = 240.0, open_apps: tuple[tuple[str, str | None], ...] = (("mousepad", "notes.txt"),),
                 fresh_from: VirtualMachine | None = None, on_demand: bool = False,
                 idle_stop_after: float = 600.0, reader: Reader | None = None, arcade: bool = False):
        """``open_apps``: (app, world file) pairs opened after each boot, so the world has something to work in.

        ``fresh_from``: boot every time from a new APFS clone of that VM's disk (M30). The workshop needs
        nothing to persist, and the long run showed a guest disk can be damaged when the host runs out of
        memory; with a fresh clone, damage lives only until the next boot and the original is never written.
        12-13: the backend makes the fresh disk (``vm.renew``): a clone on the Mac, a new overlay on the G16.

        ``on_demand``: boot only when a request needs the VM, and shut it down after ``idle_stop_after``
        seconds without one (M30). The workshop is used a few minutes every few hours, and the long run
        showed that a VM idling all day takes memory the model needs, so that both slow down.

        ``reader``: how ``VM.Desktop`` reads a screen, PNG bytes and size to OCR lines (M39; on-device OCR by
        default, a fake in tests)."""
        super().__init__()
        self.fresh_from = fresh_from
        self.open_apps = open_apps
        self.vm = vm
        self.keep_checkpoints = keep_checkpoints
        self.max_restarts_per_hour = max_restarts_per_hour
        self.boot_timeout = boot_timeout
        self._restarts: deque[float] = deque()
        self._given_up = False
        self._restoring = False
        self.restarts = 0
        self.booted_at: float | None = None
        self.on_demand = on_demand
        self.idle_stop_after = idle_stop_after
        self._up = False  # the VM is meant to be running (else, on demand, it is resting)
        self._last_used = time.monotonic()
        self.boots = 0
        self.desk = Desk(reader, arcade=arcade)  # M39 (M55: arcade, the games): the desktop as VM.Desktop uses it, reset at every boot
        self._programs_boot: int | None = None  # the boot in which a program last ran (VM.Run)

    def define(self, dmz):
        dmz.current(STATUS, Schema(dict), "State, uptime and snapshots of the virtual machine")
        dmz.event(ALERT, Schema.struct(reason=str, action=str), "The VM crashed or stopped answering")
        name = Schema(str, description="Snapshot name: letters, digits, - _ .")
        dmz.capability("VM.Snapshot", Schema.struct(name=name), "Save a snapshot of the VM's disk", Risk.MEDIUM)
        dmz.capability("VM.Snapshots", None, "List VM snapshots", Risk.LOW)
        dmz.capability("VM.Restore", Schema.struct(name=name),
                       "Replace the VM's disk with a snapshot and reboot it (discards later changes)", Risk.HIGH)
        dmz.capability("VM.Checkpoint", Schema.struct(task_id=int),
                       "Snapshot the VM as task-<id> before a task acts in it", Risk.LOW)
        dmz.capability("VM.Status", None, "VM state", Risk.LOW)
        dmz.capability("VM.Run", Schema.struct(
            name=Schema(str, description="File name in the workshop: letters, digits, - _, ending in .py"),
            code=Schema(str, description="The Python 3 program (standard library only)"),
            files=Schema(dict, optional=True, description="Other .py files to put beside it first (its own "
                                                           "modules, to import), name -> source")),
            "Write a Python program into the VM's workshop and run it there: no network, 20 s, 384 MB",
            Risk.MEDIUM)
        dmz.capability("VM.Story", Schema.struct(
            action=Schema(str, description="games, start, send, replay or stop"),
            game=Schema(str, optional=True), command=Schema(str, optional=True),
            seed=Schema(int, optional=True),
            commands=Schema(list, optional=True, description="replay: start the game and send these, in one go")),
            "Play a text adventure in the VM (dfrotz): list the games, start one, send a command", Risk.LOW)
        dmz.capability("VM.Chess", Schema.struct(
            moves=Schema(list, description="The game so far, in UCI (e2e4 ...)"),
            skill=Schema(int, minimum=0, maximum=20, optional=True),
            engine=Schema(bool, optional=True),
            judge=Schema(int, minimum=1, maximum=400, optional=True,
                         description="Instead of playing: a strong engine's score and best move for the "
                                     "last N positions of the game")),
            "Chess against Stockfish in the VM: the board, the legal moves, and the engine's reply", Risk.LOW)
        # M39 (12-13): MEDIUM like VM.Run and the HAL's input capabilities: it changes things in the VM, which a
        # fresh boot undoes. There is no x or y: a click names text that OCR finds on the screen.
        # 12-13: offered only by the fresh, on-demand workshop. On the Operator's body VM (AETHER_BODY=vm) it
        # would type into the user's world and quit its notes.txt on close, and that disk is not fresh, so the
        # terminal guard's premise (nothing earlier in the boot wrote a ~/.bashrc) would not hold there.
        if not self.desk_offered():
            return
        dmz.capability("VM.Desktop", Schema.struct(
            action=Schema(str, choices=DESK_ACTIONS, description="open, look, key, type, click, read, close or name"),
            app=Schema(str, choices=DESK_APPS + DESK_GAMES, optional=True,
                       description="open: mousepad or xterm (with the arcade on, a game too)"),
            file=Schema(str, optional=True, description="open: the file mousepad opens, desk/<name>.txt"),
            seed=Schema(dict, optional=True, description="open: files to put in place first, path -> text"),
            key=Schema(str, optional=True, description="key: Enter, Backspace, Tab, Escape, Ctrl+A/N/Q/S or "
                                                       "one character"),
            text=Schema(str, optional=True, description="type: the text (\\n presses Enter); click: the text "
                                                        "to click, as the screen shows it; name: the word"),
            occurrence=Schema(int, minimum=1, maximum=9, optional=True, description="click: which place it is "
                                                                                     "shown, 1 = first"),
            path=Schema(str, optional=True, description="read: desk/<name>.txt"),
            # M40 (12-13): the eyes number what is on the screen; a click or a name may point at one of them
            element=Schema(int, minimum=1, maximum=60, optional=True,
                           description="click or name: the number of a thing on a shown screen"),
            scene=Schema(int, minimum=1, optional=True, description="click or name: the screen it was shown on"),
            # 12-13 (review): a board's cell by name (an empty square has no number); the host finds its centre
            cell=Schema(str, optional=True, description="click: a cell of the board on that screen, as r4c4"),
            names=Schema(int, minimum=0, maximum=1, optional=True,
                         description="open: 1 lets her sight name one icon while she is alone"),
            # M55: her controller for the game in front
            code=Schema(str, optional=True, description="run: a controller, def act(frame, memory) -> keys"),
            seconds=Schema(int, minimum=1, maximum=20, optional=True, description="run: how long it plays")),
            "Use the VM's desktop like a person: open mousepad or xterm, look (the screen's text, read by OCR), "
            "press a key, type, click on text the screen shows, read a file back", Risk.MEDIUM)

    boot_retry_after = 120.0  # a boot reaches the agent in about 5 s (12-11); one this late is hung

    def _boot(self) -> None:
        """Boot, and boot once more if the agent has not answered in ``boot_retry_after``: three times in two
        days (12-10, 12-11) a boot never answered and the whole 480 s budget went on waiting. The console of a
        failed boot is kept in boot-failures.log beside the disk, so the next one shows why."""
        first = min(self.boot_retry_after, self.boot_timeout)
        for attempt, wait in enumerate((first, self.boot_timeout - first)):
            if self.fresh_from is not None:
                self.vm.renew(self.fresh_from)
            self.vm.start(network=False)  # never a network device after provisioning
            self._up = True
            try:
                self._wait_agent(wait)
                break
            except VMError as exc:
                self._keep_console(exc)
                if attempt or wait <= 0 or exc.code != "AGENT_TIMEOUT":
                    raise
                self.log.warning("the VM's agent did not answer in %.0fs; booting it again", wait)
                self.vm.stop()
        self.booted_at = time.time()
        self.boots += 1
        self.desk.reset(self.boots)
        self.desk.opened.update(app for app, _ in self.open_apps)  # M39: so a terminal waits for a fresh desktop
        self._open_apps()

    def _wait_agent(self, wait: float) -> dict:
        """The agent's first answer after a boot. 12-19: the wait runs on a helper thread while this component's
        own thread beats each second: a slow boot waited up to 120 s on this thread, and Core saw the VM as
        unhealthy (9 times on 12-18). The helper is the only user of ``self.vm`` meanwhile: this thread waits."""
        if threading.current_thread() is not self._thread:
            return self.vm.wait_agent(wait)
        out: dict = {}

        def run():
            try:
                out["value"] = self.vm.wait_agent(wait)
            except BaseException as exc:  # noqa: BLE001 - raised again on this thread
                out["error"] = exc
        helper = threading.Thread(target=run, name="aether-vm-wait-agent", daemon=True)
        helper.start()
        while helper.is_alive():
            helper.join(1.0)
            self._beat()
        if "error" in out:
            raise out["error"]
        return out.get("value")

    def _keep_console(self, exc: Exception) -> None:
        lines = [re.sub(r"\x1b\[[0-9;?!]*[A-Za-z]|\x1b", "", str(l)).strip()
                 for l in list(getattr(self.vm, "console", []) or [])[-150:]]
        try:
            path = Path(self.vm.dir) / "boot-failures.log"
            old = path.read_text()[-150_000:] if path.exists() else ""
            path.write_text(old + f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {exc}\n" + "\n".join(l for l in lines if l)
                            + "\n")
        except (OSError, TypeError, AttributeError):
            pass
        tail = " | ".join(l for l in lines if l)[-600:]
        self.log.warning("VM boot failed (%s); console ends: %s", exc, tail or "(nothing)")

    def _open_apps(self) -> None:
        if not self.open_apps:
            return
        present = set(e for e in self.vm.call("fs.list")["entries"])
        for app, file in self.open_apps:
            if file and file not in present:
                self.vm.call("fs.write", path=file, data="")
            self.vm.call("app.launch", app=app, **({"file": file} if file else {}))

    def _provisioned(self) -> bool:
        """12-13: a VM that may boot on the G16 knows itself whether it can boot; one only on this Mac,
        booted fresh, needs its golden disk."""
        if self.fresh_from is not None and getattr(self.vm, "host", "local") == "local":
            return self.fresh_from.provisioned()
        return self.vm.provisioned()

    def on_initialize(self):
        if not self._provisioned():
            raise VMError("NOT_PROVISIONED", "run `python -m aether.vm.provision` first")
        if not self.on_demand:
            self._boot()
        self._publish()

    def _ensure_up(self) -> None:
        """On demand: boot for a request. A failed boot counts against the restart budget, which also
        comes back after an hour, so one bad hour does not end the workshop for good."""
        self._last_used = time.monotonic()
        if not self.on_demand or self.vm.alive():
            return
        now = time.monotonic()
        while self._restarts and now - self._restarts[0] > 3600:
            self._restarts.popleft()
        if self._given_up and len(self._restarts) < self.max_restarts_per_hour:
            self._given_up = False
        if self._given_up:
            raise VMError("STOPPED", "the VM kept failing to boot; resting for a while")
        try:
            self._boot()
        except VMError as exc:
            self._up = False
            self.vm.stop()
            # 12-13 (review): VM_AWAY (the G16 away, AETHER_VM_FALLBACK=none) booted nothing, so it is not a
            # failed boot: a short outage must not rest the workshop for an hour after the G16 is back
            if exc.code not in self.away_codes:
                self._restarts.append(now)
                if len(self._restarts) >= self.max_restarts_per_hour:
                    self._given_up = True
            raise
        finally:
            self._last_used = time.monotonic()  # the boot itself is not idleness
            self._publish()

    def _rest(self) -> None:
        self.vm.stop()
        self._up = False
        self.log.info("VM idle for %.0fs: shut down until it is needed", self.idle_stop_after)

    def on_stop(self):
        self.vm.stop()

    def tick(self):
        if self.on_demand and self._given_up:
            self._publish()  # it may boot again on the next request, once the hour has passed
            return
        if self._given_up or self._restoring:
            return
        self._settle()
        if self.on_demand and not self._up:
            self._publish()
            return
        if self.on_demand and time.monotonic() - self._last_used > self.idle_stop_after:
            self._rest()
            self._publish()
            return
        fault = None
        if not self.vm.alive():
            fault = "the VM exited"
        else:
            try:
                self.vm.call("ping")
            except VMError as exc:
                fault = f"the agent stopped answering ({exc})"
        if fault:
            self._recover(fault)
        self._publish()

    def _settle(self) -> None:
        """12-13 (review): ask the G16 again for a stop it still owes (after a Wi-Fi drop, or left by an earlier
        daemon), at most once a minute and never for the VM in use there (``SelectingVM.settle``)."""
        settle = getattr(self.vm, "settle", None)
        if settle is None:
            return
        try:
            settle()
        except Exception:  # noqa: BLE001 - asked again later
            self.log.warning("could not settle the VM host", exc_info=True)

    def _recover(self, fault: str) -> None:
        now = time.monotonic()
        while self._restarts and now - self._restarts[0] > 3600:
            self._restarts.popleft()
        if len(self._restarts) >= self.max_restarts_per_hour:
            self._given_up = True
            self.vm.stop()
            self.log.error("VM keeps failing (%s); leaving it stopped", fault)
            self.push(self.alert_name, {"reason": fault, "action": "stopped"})
            return
        if not getattr(self.vm, "unreachable", False):
            # 12-13 (review): the G16 not answering is not a VM that keeps failing (as VM_AWAY in _ensure_up):
            # a Wi-Fi drop must not rest the workshop for an hour
            self._restarts.append(now)
        self.restarts += 1
        self.push(self.alert_name, {"reason": fault, "action": "restarted"})
        try:
            self.vm.stop()
            self._boot()
        except VMError as exc:
            self._error_count += 1
            self.log.error("VM restart failed: %s", exc)

    def status(self) -> dict:
        alive = self.vm.alive()
        return {
            "state": "running" if alive else ("stopped" if self._given_up else
                                               "resting" if self.on_demand and not self._up else "down"),
            "uptime_s": round(time.time() - self.booted_at) if alive and self.booted_at else 0,
            "cpus": self.vm.cpus,
            "memory_mb": self.vm.memory_mb,
            "network": False,
            "restarts": self.restarts,
            "boots": self.boots,
            "snapshots": len(self.vm.snapshots()),
            **self._where(),
        }

    def _where(self) -> dict:
        """12-13: which computer the VM runs on, only when it may be another than this Mac (so a local VM's
        status reads as before)."""
        if not getattr(self.vm, "remote", None):
            return {}
        return {"host": getattr(self.vm, "host", None) or "none"}

    def running(self) -> dict:
        """What the daemon reports to top and the dashboard (12-13: in place of looking for an aether-vm
        process, which a VM on the G16 does not have): cheap, no snapshot listing and no ssh."""
        known = getattr(self.vm, "known_alive", None)
        state = {"alive": bool(known() if known is not None else self.vm.alive()),
                 "host": getattr(self.vm, "host", "local") or "none"}
        if getattr(self.vm, "stop_owed", False):  # 12-13 (review): it may still run on the G16
            state["stop_owed"] = True
        return state

    def _publish(self) -> None:
        self.push(self.status_name, self.status())

    SYNC_PROGRAM = ".aether-sync.py"

    def _sync_guest(self) -> None:
        """Have the guest write what it holds in memory to its disk before a snapshot.

        12-13 (step 8 on the G16; the Mac's clones too): a snapshot copies the disk as it is, and files the guest
        wrote in the last half minute were still only in its page cache, so a restore lost them (measured: a
        file written just before the snapshot was missing after the restore, and present with a sync first).
        Images provisioned before 12-13 have no ``fs.sync``: a two-line program does the same there."""
        try:
            self.vm.call("fs.sync")
            return
        except VMError as exc:
            if exc.code != "UNKNOWN_OP":
                self.log.warning("could not sync the VM's disk before a snapshot: %s", exc)
                return
        try:
            program = base64.b64encode(b"import os\nos.sync()\n").decode()
            self.vm.call("fs.write", path=self.SYNC_PROGRAM, data=program)
            self.vm.call("py.run", path=self.SYNC_PROGRAM, timeout=20)
        except VMError as exc:
            self.log.warning("could not sync the VM's disk before a snapshot: %s", exc)

    def _checkpoint(self, task_id: int) -> Result:
        name = f"task-{task_id}"
        self._sync_guest()
        self.vm.snapshot(name)
        ours = sorted((n for n in self.vm.snapshots() if n.startswith("task-") and n[5:].isdigit()),
                      key=lambda n: int(n[5:]))
        for old in ours[: max(0, len(ours) - self.keep_checkpoints)]:
            self.vm.drop_snapshot(old)
        return Result.completed(source=self.name, message=f"checkpoint {name}", value={"snapshot": name})

    def _program_refusal(self, name: str, code: str, files: dict) -> Result | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.py", name) or len(code) > 20000:
            return self.reject("INVALID_PARAMS", "a short .py name and at most 20000 characters")
        if len(files) > 80 or sum(len(str(v)) for v in files.values()) > 600_000 or not all(
                re.fullmatch(r"[a-z][a-z0-9_]{0,40}\.py", str(k)) for k in files):
            return self.reject("INVALID_PARAMS", "at most 80 files like word_count.py, 600 kB in all")
        return None

    def _put_program(self, folder: str, name: str, code: str, files: dict) -> None:
        self.vm.call("fs.mkdir", path=folder)
        for other, source in files.items():  # its own modules (the toolbox): the VM forgets them at every boot
            if other != name:
                self.vm.call("fs.write", path=f"{folder}/{other}",
                             data=base64.b64encode(str(source).encode()).decode("ascii"))
        self.vm.call("fs.write", path=f"{folder}/{name}", data=base64.b64encode(code.encode()).decode("ascii"))

    def _run_program(self, name: str, code: str, files: dict | None = None) -> Result:
        files = files or {}
        refused = self._program_refusal(name, code, files)
        if refused is not None:
            return refused
        self._put_program(WORKSHOP, name, code, files)
        self._programs_boot = self.boots  # M39: a program may have written anywhere aether can, so no terminal now
        value = self.vm.call("py.run", path=f"{WORKSHOP}/{name}")
        return Result.completed(source=self.name, message=f"ran {name}: exit {value.get('code')}", value=value)

    def desk_offered(self) -> bool:
        """VM.Desktop is for the workshop only: booted on demand from a fresh disk (12-13)."""
        return self.on_demand and self.fresh_from is not None

    def _desktop(self, params) -> Result:
        """M39: one action on the desktop (``vm/desktop.py``). Only ``open`` boots the VM: the workshop's disk is
        fresh at every boot, so any other action on a VM that has stopped meanwhile would act on, or read from,
        a desktop that is gone (``DESKTOP_GONE``); booting for it would only hold up play and making."""
        if not self.desk_offered():  # 12-13: never registered there; this only backs that up
            return self.reject("NOT_ALLOWED", "the desktop is only the workshop's, booted fresh on demand")
        action = params["action"]
        try:
            if action == "open":
                if params.get("app") not in self.desk.apps():
                    return self.reject("INVALID_PARAMS", f"app must be one of {', '.join(self.desk.apps())}")
                self._ensure_up()
                if self.desk.boots != self.boots:
                    self.desk.reset(self.boots)
                if self.desk.needs_fresh(params.get("app"), self._programs_boot == self.boots):
                    self._fresh_desktop()
            else:
                self._last_used = time.monotonic()
                if not self.vm.alive():
                    if action == "close":
                        return Result.completed(source=self.name, value={"boots": self.boots})
                    return self.reject("DESKTOP_GONE", "the VM stopped since the desktop was opened; open it again")
                if self.desk.boots != self.boots:
                    self.desk.reset(self.boots)
            value = self.desk.serve(self.vm, action, params)
        except Refused as exc:
            return self.reject(exc.code, str(exc))
        finally:
            self._last_used = time.monotonic()
        value["boots"] = self.boots
        return Result.completed(source=self.name, value=value)

    def _fresh_desktop(self) -> None:
        """A terminal only on a desktop where nothing else ran in this boot (a program or a save dialog could have
        left a ~/.bashrc for its shell), and nothing after one: boot the workshop afresh. A VM that is not booted
        from a fresh disk cannot be made fresh, so there it is refused."""
        if not (self.on_demand and self.fresh_from is not None):
            raise Refused("NOT_ALLOWED", "the terminal needs a fresh desktop, and this VM is not booted fresh")
        self.log.info("a fresh desktop for VM.Desktop: booting the workshop again")
        self.vm.stop()
        self._up = False
        self._ensure_up()

    def on_request(self, name, params):
        try:
            return self._serve(name, params)
        except VMError as exc:
            if not ("Input/output error" in str(exc) or "Read-only file system" in str(exc)):
                return self._refuse(exc)
            # the guest's disk failed: boot again (from a fresh clone, if so made) and try once more. The long
            # run showed these pass: reads that stall while the host is short of memory (12-09)
            self._recover(f"the guest's disk failed: {exc}")
            self._last_used = time.monotonic()
            # M39: never VM.Desktop again: after the reboot it would act on a fresh, empty desktop
            if not self.vm.alive() or name in ("VM.Restore", "VM.Snapshot", "VM.Checkpoint", "VM.Desktop"):
                return self._refuse(exc)
            try:
                return self._serve(name, params)
            except VMError as again:
                return self._refuse(again)
            finally:
                self._last_used = time.monotonic()

    def _refuse(self, exc: VMError) -> Result:
        return self.reject(ComponentError.NOT_FOUND if exc.code == "NOT_FOUND" else exc.code, str(exc))

    def _serve(self, name, params):
        if name == "VM.Status":
            return Result.completed(source=self.name, value=self.status())
        if name in ("VM.Run", "VM.Story", "VM.Chess", "VM.Snapshot", "VM.Checkpoint"):
            self._ensure_up()
        if name == "VM.Snapshots":
            return Result.completed(source=self.name, value=self.vm.snapshots())
        if name == "VM.Snapshot":
            self._sync_guest()
            self.vm.snapshot(params["name"])
            return Result.completed(source=self.name, message=f"saved snapshot {params['name']}")
        if name == "VM.Run":
            return self._run_program(params["name"], params["code"], params.get("files") or {})
        if name == "VM.Story":
            action = params["action"]
            if action == "games":
                value = self.vm.call("if.games")
            elif action == "start":
                value = self.vm.call("if.start", game=params["game"], seed=params.get("seed", 1))
            elif action == "send":
                value = self.vm.call("if.send", command=params["command"])
            elif action == "replay":  # 12-11: a lost game back in one request, not one per old command
                value = self.vm.call("if.start", game=params["game"], seed=params.get("seed", 1))
                for command in params.get("commands") or []:
                    value = self.vm.call("if.send", command=str(command))
            elif action == "stop":
                value = self.vm.call("if.stop")
            else:
                return self.reject("INVALID_PARAMS", f"unknown action {action!r}")
            return Result.completed(source=self.name, value=value)
        if name == "VM.Chess" and params.get("judge"):
            value = self.vm.call("chess.review", moves=[str(m) for m in params["moves"]], last=params["judge"])
            return Result.completed(source=self.name, value=value)
        if name == "VM.Chess":
            value = self.vm.call("chess.play", moves=[str(m) for m in params["moves"]],
                                 skill=params.get("skill", 0), engine=params.get("engine", True))
            return Result.completed(source=self.name, value=value)
        if name == "VM.Desktop":
            return self._desktop(params)
        if name == "VM.Checkpoint":
            return self._checkpoint(params["task_id"])
        if name == "VM.Restore":
            self._restoring = True
            try:
                self.vm.restore(params["name"])
            finally:
                self._restoring = False
            self.booted_at = time.time()
            self.desk.reset(self.boots)
            self.desk.opened.add("restore")  # M39: an older disk may hold anything for a shell: no terminal on it
            if self.vm.alive():
                self._open_apps()
            self._given_up = False
            return Result.completed(source=self.name, message=f"restored snapshot {params['name']}")
        return super().on_request(name, params)
