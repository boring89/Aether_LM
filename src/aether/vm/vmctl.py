#!/usr/bin/python3 -I
"""aether-vmctl: the G16 side of Aether's VM (12-13, docs/vm-g16-plan.md).

Installed as /srv/aether-vm/aether-vmctl and run by the unprivileged user ``aethervm`` as an ssh
forced command (``command="/srv/aether-vm/aether-vmctl",restrict,from="<Mac>"``). The command the
Mac asked for arrives in SSH_ORIGINAL_COMMAND; it is split with shlex and checked word by word,
never given to a shell. ``python3 vmctl.py <verb> ...`` works too (local use and tests).

Standard library only, and no imports from the aether package: this one file is all the G16 has.

12-13 (review): it runs isolated (``python3 -I``: no script dir on sys.path, no user site, no PYTHON*
variables) and, when run for real, refuses to work as root or when its own file, ROOT, images/ or the
golden image can be written by the user it runs as. So /srv/aether-vm and images/ are root-owned, and
only run/, work/ and snapshots/ (made by the admin, mode 0700) belong to aethervm: code escaped from
qemu as aethervm can then neither change this script nor the golden image every boot starts from.

Verbs (every one but ``bridge`` prints exactly one JSON line, exit status 0 or 1):
  info                          {"ok":true,"arch":...,"golden":bool,"version":1}
  start <name> [--fresh]        {"ok":true,"cid":int,"cpus":int,"memory_mb":int}
  stop <name>                   {"ok":true}
  status <name>                 {"ok":true,"alive":bool}
  console <name> [--tail N]     {"ok":true,"text":"..."}
  snapshot <name> <snap>        {"ok":true,"dropped":[...]}  (at most KEEP_SNAPSHOTS kept; a running
                                VM is frozen for the copy, crash-consistent like the Mac's clone)
  snapshots <name>              {"ok":true,"names":[...]}
  drop-snapshot <name> <snap>   {"ok":true}
  restore <name> <snap> [--check]  {"ok":true}  (--check: every refusal but RUNNING, nothing changed)
  bridge <name>                 raw bytes: stdin -> vsock(cid, 5000) -> stdout, until either side closes
Errors: {"ok":false,"code":"<CODE>","message":"..."}.

State under ROOT (/srv/aether-vm, or AETHER_VMCTL_ROOT):
  images/golden.qcow2           the provisioned image, read-only (every boot gets an overlay on it)
  work/<name>.qcow2             the VM's overlay; work/<name>.fresh marks one made by --fresh
  work/<name>.efi.vars          its EFI variable store
  run/<name>.pid .cid .log      the running qemu
  run/<name>.console            the console socket; run/<name>.console.log what it printed this boot
  snapshots/<name>/<snap>.qcow2 a copy of the stopped overlay, with <snap>.json {host, arch, made, backing}
"""

from __future__ import annotations

import fcntl
import json
import os
import platform
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

VERSION = 1
ROOT = Path("/srv/aether-vm")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
VSOCK_PORT = 5000
FIRST_CID = 100
CPUS, MEMORY_MB = 4, 4096
CORES = "12-19"  # the 185H's efficiency cores: the model server keeps the performance cores
KEEP_SNAPSHOTS = 5
MAX_TAIL = 2000
# 12-13 (review): the console log is capped (checked at every status, console and start) so a guest that
# writes to hvc0 without end cannot fill the disk the model server shares; the newest part is kept
CONSOLE_CAP = 4 * 1024 * 1024
CONSOLE_KEEP = 256 * 1024
# Ubuntu 24.04's ovmf package
OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.fd"
OVMF_VARS = "/usr/share/OVMF/OVMF_VARS_4M.fd"
SANDBOX = "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny"


class CtlError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ----------------------------------------------------------------------
# The qemu command line, and the guard that keeps the guest off any network
# ----------------------------------------------------------------------

# 12-13: the guest has no network structurally; any of these in the argv is refused
FORBIDDEN = ("netdev", "virtfs", "hostfwd", "guestfwd", "-vnc", "-spice", "user,", "tap,", "bridge,",
             "-readconfig", "tcp:", "udp:", "telnet", "host=", "port=",
             "virtio-net", "e1000", "rtl8139", "usb-net", "vmxnet", "ne2k", "pcnet", "i8255")


def check_no_network(argv: list[str]) -> list[str]:
    """Raise unless argv is a qemu command with no way to the network: -nodefaults, exactly
    ``-nic none``, and none of the FORBIDDEN forms. Returns argv unchanged."""
    words = [str(a) for a in argv]
    for i, word in enumerate(words):
        low = word.lower()
        if low.startswith("--"):  # qemu takes --option as -option
            low = low[1:]
        for bad in FORBIDDEN:
            if bad in low:
                raise CtlError("NETWORK_REFUSED", f"{word!r} could give the guest a network ({bad})")
        if low == "-net":
            raise CtlError("NETWORK_REFUSED", f"{word!r} could give the guest a network")
        if low == "-nic" and (i + 1 >= len(words) or words[i + 1] != "none"):
            raise CtlError("NETWORK_REFUSED", "-nic must be 'none'")
    if "-nodefaults" not in words:
        raise CtlError("NETWORK_REFUSED", "-nodefaults is missing (qemu would add a default NIC)")
    if not any(w == "-nic" and words[i + 1] == "none" for i, w in enumerate(words[:-1])):
        raise CtlError("NETWORK_REFUSED", "-nic none is missing")
    check_only_known(words)
    return argv


# 12-13 (review): a denylist misses what nobody thought of (a client chardev to a host socket, fd=,
# vhost-user, -object, NIC models like igb). On top of it: only these options, these devices, the drives
# as files, and the one console chardev as a server socket in run/; anything else is refused.
_PATH = re.compile(r"/[A-Za-z0-9._/-]+")


def _pairs(value: str, keys: tuple[str, ...]) -> dict | None:
    """``k=v,k=v`` with only these keys, or None."""
    found = {}
    for part in value.split(","):
        key, eq, val = part.partition("=")
        if not eq or key not in keys or key in found:
            return None
        found[key] = val
    return found


def _drive_ok(value: str) -> bool:
    found = _pairs(value, ("if", "format", "readonly", "file", "cache"))
    return (found is not None and found.get("if") in ("pflash", "virtio")
            and bool(_PATH.fullmatch(found.get("file", ""))))


def _device_ok(value: str) -> bool:
    driver, _, rest = value.partition(",")
    return driver in DEVICES and (not rest or _pairs(rest, ("guest-cid", "chardev")) is not None)


def _chardev_ok(value: str) -> bool:
    kind, _, rest = value.partition(",")
    found = _pairs(rest, ("id", "path", "server", "wait", "logfile", "logappend"))
    if kind != "socket" or found is None or found.get("server") != "on" or "path" not in found:
        return False
    return all(_PATH.fullmatch(found[k]) and Path(found[k]).parent.name == "run"
               for k in ("path", "logfile") if k in found)


FLAGS = ("-nodefaults", "-no-user-config")
DEVICES = ("vhost-vsock-pci", "virtio-rng-pci", "virtio-serial-pci", "virtconsole")
VALUES = {
    "-name": lambda v: bool(re.fullmatch(r"aether-[a-z0-9][a-z0-9_-]{0,31}", v)),
    "-machine": lambda v: v == "q35,accel=kvm",
    "-cpu": lambda v: v == "host",
    "-smp": lambda v: bool(re.fullmatch(r"[0-9]{1,3}", v)),
    "-m": lambda v: bool(re.fullmatch(r"[0-9]{1,6}", v)),
    "-nic": lambda v: v == "none",
    "-display": lambda v: v == "none",
    "-vga": lambda v: v == "none",
    "-sandbox": lambda v: v == SANDBOX,
    "-drive": _drive_ok,
    "-device": _device_ok,
    "-chardev": _chardev_ok,
}


def check_only_known(words: list[str]) -> None:
    """Raise unless every word after the qemu binary is a known option with a value of the known shape."""
    start = next((i for i, w in enumerate(words) if w.startswith("qemu-system-")), None)
    if start is None:
        raise CtlError("NETWORK_REFUSED", "no qemu-system binary in the command")
    prefix = words[:start]
    if prefix and not (len(prefix) == 3 and prefix[:2] == ["taskset", "-c"]
                       and re.fullmatch(r"[0-9,-]+", prefix[2])):
        raise CtlError("NETWORK_REFUSED", f"unexpected words before qemu: {prefix}")
    i = start + 1
    while i < len(words):
        option = words[i][1:] if words[i].startswith("--") else words[i]
        if option in FLAGS:
            i += 1
            continue
        if option not in VALUES or i + 1 >= len(words) or not VALUES[option](words[i + 1]):
            shown = " ".join(words[i:i + 2])
            raise CtlError("NETWORK_REFUSED", f"{shown!r} is not part of the VM's fixed command")
        i += 2


def qemu_command(name: str, cid: int, cpus: int = CPUS, memory_mb: int = MEMORY_MB, *, overlay: Path,
                 efi_vars: Path, console: Path, console_log: Path, ovmf_code: str = OVMF_CODE,
                 cores: str = CORES) -> list[str]:
    command = [
        "taskset", "-c", cores, "qemu-system-x86_64",
        "-name", f"aether-{check_name(name)}",
        "-machine", "q35,accel=kvm", "-cpu", "host",
        "-smp", str(int(cpus)), "-m", str(int(memory_mb)),
        "-nodefaults", "-no-user-config", "-nic", "none",
        "-display", "none", "-vga", "none",
        "-sandbox", SANDBOX,
        "-drive", f"if=pflash,format=raw,readonly=on,file={ovmf_code}",
        "-drive", f"if=pflash,format=raw,file={efi_vars}",
        "-drive", f"file={overlay},if=virtio,format=qcow2,cache=none",
        "-device", f"vhost-vsock-pci,guest-cid={int(cid)}",
        "-device", "virtio-rng-pci",
        "-device", "virtio-serial-pci",
        # 12-13: logfile keeps what the guest printed even while nobody is connected to the socket;
        # logappend=on (O_APPEND) so cap_console can cut it while qemu writes; start removes the old one
        "-chardev", f"socket,id=con,path={console},server=on,wait=off,logfile={console_log},logappend=on",
        "-device", "virtconsole,chardev=con",
    ]
    return check_no_network(command)


def check_name(name: str) -> str:
    # 12-13 (review): fullmatch, as "$" would also let a trailing newline through
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise CtlError("INVALID_NAME", f"invalid name {name!r}")
    return name


# ----------------------------------------------------------------------
# Processes: everything that starts or signals a process goes through Runner (tests fake it)
# ----------------------------------------------------------------------

class Runner:
    def run(self, argv: list[str]) -> str:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise CtlError("COMMAND_FAILED", f"{argv[0]} exited {done.returncode}: {done.stderr.strip()[-300:]}")
        return done.stdout

    def spawn(self, argv: list[str], log: Path) -> int:
        """Start qemu detached from this ssh session; fail if it dies within a second."""
        with open(log, "wb") as out:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                       start_new_session=True, close_fds=True)
        try:
            process.wait(1.0)
        except subprocess.TimeoutExpired:
            return process.pid  # taskset execs qemu, so this is qemu's pid
        tail = log.read_text(errors="replace")[-400:] if log.exists() else ""
        raise CtlError("QEMU_FAILED", f"qemu exited {process.returncode}: {tail}")

    def alive(self, pid: int, name: str) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return False  # not ours: a reused pid
        cmdline = Path(f"/proc/{pid}/cmdline")
        if cmdline.exists():  # Linux: make sure the pid is still this VM's qemu
            return f"aether-{name}".encode() in cmdline.read_bytes().split(b"\0")
        return True

    def kill(self, pid: int, sig: int) -> None:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


# ----------------------------------------------------------------------
# The control script
# ----------------------------------------------------------------------

class Ctl:
    def __init__(self, root: Path | None = None, runner: Runner | None = None, *, host: str | None = None,
                 arch: str | None = None, ovmf_code: str = OVMF_CODE, ovmf_vars: str = OVMF_VARS):
        self.root = Path(root or os.environ.get("AETHER_VMCTL_ROOT") or ROOT)
        self.runner = runner or Runner()
        self.host = host or socket.gethostname()
        self.arch = arch or platform.machine()
        self.ovmf_code, self.ovmf_vars = ovmf_code, ovmf_vars
        self.golden = self.root / "images" / "golden.qcow2"
        self.run_dir = self.root / "run"
        self.work = self.root / "work"
        self.snap_root = self.root / "snapshots"

    # paths ------------------------------------------------------------

    def overlay(self, name: str) -> Path:
        return self.work / f"{name}.qcow2"

    def _run_file(self, name: str, suffix: str) -> Path:
        return self.run_dir / f"{name}{suffix}"

    def _snap(self, name: str, snap: str) -> tuple[Path, Path]:
        folder = self.snap_root / check_name(name)
        return folder / f"{check_name(snap)}.qcow2", folder / f"{snap}.json"

    def _dirs(self) -> None:
        for folder in (self.run_dir, self.work, self.snap_root):
            folder.mkdir(parents=True, exist_ok=True)
            os.chmod(folder, 0o700)

    @contextmanager
    def _locked(self, name: str):
        """One verb at a time per VM: two starts at once would boot two qemus on one overlay."""
        self._dirs()
        fd = os.open(self._run_file(name, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    # state ------------------------------------------------------------

    def _pid(self, name: str) -> int | None:
        try:
            return int(self._run_file(name, ".pid").read_text().strip())
        except (OSError, ValueError):
            return None

    def alive(self, name: str) -> bool:
        pid = self._pid(name)
        return pid is not None and self.runner.alive(pid, name)

    def _cid(self, name: str) -> int | None:
        try:
            return int(self._run_file(name, ".cid").read_text().strip())
        except (OSError, ValueError):
            return None

    def _free_cid(self) -> int:
        used = set()
        for path in self.run_dir.glob("*.cid") if self.run_dir.exists() else ():
            other = path.name[:-len(".cid")]
            if NAME.fullmatch(other) and self.alive(other):
                used.add(self._cid(other))
        cid = FIRST_CID
        while cid in used:
            cid += 1
        return cid

    def _backing_id(self) -> str:
        """Which golden image an overlay sits on (a snapshot is useless on another one)."""
        try:
            stat = self.golden.stat()
        except OSError:
            return ""
        return f"{stat.st_size}:{stat.st_mtime_ns}"

    # verbs ------------------------------------------------------------

    def info(self) -> dict:
        return {"arch": self.arch, "golden": self.golden.is_file(), "version": VERSION}

    def start(self, name: str, fresh: bool = False) -> dict:
        with self._locked(name):
            if self.alive(name):
                raise CtlError("RUNNING", f"{name} is already running")
            if not self.golden.is_file():
                raise CtlError("NO_GOLDEN", f"{self.golden} does not exist (provision it first)")
            overlay, marker = self.overlay(name), self.work / f"{name}.fresh"
            efi_vars = self.work / f"{name}.efi.vars"
            if fresh or not overlay.exists():
                overlay.unlink(missing_ok=True)
                self.runner.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", str(self.golden), "-F", "qcow2",
                                 str(overlay)])
                efi_vars.unlink(missing_ok=True)
            if fresh:
                marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S\n"))
            else:
                marker.unlink(missing_ok=True)
            if not efi_vars.exists():
                shutil.copyfile(self.ovmf_vars, efi_vars)
            console = self._run_file(name, ".console")
            console.unlink(missing_ok=True)
            self._run_file(name, ".console.log").unlink(missing_ok=True)  # this boot's output only
            cid = self._free_cid()
            argv = qemu_command(name, cid, overlay=overlay, efi_vars=efi_vars, console=console,
                                console_log=self._run_file(name, ".console.log"), ovmf_code=self.ovmf_code)
            pid = self.runner.spawn(argv, self._run_file(name, ".log"))
            self._run_file(name, ".pid").write_text(f"{pid}\n")
            self._run_file(name, ".cid").write_text(f"{cid}\n")
            return {"cid": cid, "cpus": CPUS, "memory_mb": MEMORY_MB}

    def stop(self, name: str, timeout: float = 20.0) -> dict:
        with self._locked(name):
            pid = self._pid(name)
            if pid is not None and self.runner.alive(pid, name):
                # SIGTERM: qemu quits at once (no guest shutdown); the workshop's overlay is thrown away
                self.runner.kill(pid, signal.SIGTERM)
                waited = 0.0
                while self.runner.alive(pid, name) and waited < timeout:
                    self.runner.sleep(0.2)
                    waited += 0.2
                if self.runner.alive(pid, name):
                    self.runner.kill(pid, signal.SIGKILL)
            for suffix in (".pid", ".cid", ".console"):
                self._run_file(name, suffix).unlink(missing_ok=True)
            marker = self.work / f"{name}.fresh"
            if marker.exists():  # a fresh boot leaves nothing behind
                self.overlay(name).unlink(missing_ok=True)
                (self.work / f"{name}.efi.vars").unlink(missing_ok=True)
                marker.unlink()
            return {}

    def status(self, name: str) -> dict:
        self.cap_console(name)  # the Mac asks every 10 s while the VM runs
        return {"alive": self.alive(name)}

    def cap_console(self, name: str) -> None:
        """Past CONSOLE_CAP, keep only the last CONSOLE_KEEP bytes (qemu appends, so it carries on at the new
        end; a line written during the cut may be lost)."""
        log = self._run_file(name, ".console.log")
        try:
            if log.stat().st_size <= CONSOLE_CAP:
                return
            with open(log, "r+b") as fh:
                fh.seek(-CONSOLE_KEEP, os.SEEK_END)
                tail = fh.read()
                fh.seek(0)
                fh.write(tail)
                fh.truncate()
        except OSError:
            pass

    def console(self, name: str, tail: int = 50) -> dict:
        self.cap_console(name)
        log = self._run_file(name, ".console.log")
        if not log.exists():
            return {"text": ""}
        with open(log, "rb") as fh:  # only the end: the log can be large
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 256 * 1024))
            text = fh.read().decode("utf-8", "replace")
        return {"text": "\n".join(text.splitlines()[-tail:])}

    def snapshot(self, name: str, snap: str) -> dict:
        image, meta = self._snap(name, snap)
        with self._locked(name):
            overlay = self.overlay(name)
            if not overlay.exists():
                raise CtlError("NO_DISK", f"{name} has no disk to snapshot")
            image.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(image.parent, 0o700)
            with self._frozen(name):
                shutil.copyfile(overlay, image)
            meta.write_text(json.dumps({"host": self.host, "arch": self.arch, "backing": self._backing_id(),
                                        "made": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "at": time.time()}) + "\n")
            return {"dropped": self._prune(name)}

    @contextmanager
    def _frozen(self, name: str):
        """12-13 (review): the workshop boots fresh, and a fresh overlay is gone once the VM stops, so a
        snapshot must be taken while it runs (as the Mac's APFS clone of a running disk is). qemu is held
        with SIGSTOP for the copy: no write lands half-way, and qcow2 keeps its file consistent for a power
        cut, which is what the copy then is. SIGHUP is ignored meanwhile so a dropped ssh session cannot
        leave qemu stopped; if vmctl dies anyway, the Mac's next stop ends it with SIGKILL."""
        pid = self._pid(name)
        if pid is None or not self.runner.alive(pid, name):
            yield
            return
        try:
            hup = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        except ValueError:  # not the main thread (tests)
            hup = None
        self.runner.kill(pid, signal.SIGSTOP)
        try:
            yield
        finally:
            self.runner.kill(pid, signal.SIGCONT)
            if hup is not None:
                signal.signal(signal.SIGHUP, hup)

    def _prune(self, name: str) -> list[str]:
        """Keep the newest KEEP_SNAPSHOTS; return the names dropped."""
        folder = self.snap_root / name

        def made(snap: str) -> float:
            try:
                return float(json.loads((folder / f"{snap}.json").read_text()).get("at", 0))
            except (OSError, ValueError):
                return 0.0

        names = sorted(self._snapshot_names(name), key=made, reverse=True)
        dropped = names[KEEP_SNAPSHOTS:]
        for snap in dropped:
            self.drop_snapshot(name, snap)
        return sorted(dropped)

    def _snapshot_names(self, name: str) -> list[str]:
        folder = self.snap_root / check_name(name)
        if not folder.exists():
            return []
        return sorted(p.stem for p in folder.glob("*.qcow2") if NAME.fullmatch(p.stem))

    def snapshots(self, name: str) -> dict:
        return {"names": self._snapshot_names(name)}

    def drop_snapshot(self, name: str, snap: str) -> dict:
        for path in self._snap(name, snap):
            path.unlink(missing_ok=True)
        return {}

    def restore(self, name: str, snap: str, check: bool = False) -> dict:
        """``check``: only say whether it would be refused for any reason but RUNNING (12-13 review: so the
        Mac can stop the VM for a restore only once it knows the restore will happen)."""
        image, meta = self._snap(name, snap)
        with self._locked(name):
            if not image.exists():
                raise CtlError("NOT_FOUND", f"no snapshot {snap} of {name}")
            try:
                made = json.loads(meta.read_text())
            except (OSError, ValueError):
                raise CtlError("WRONG_HOST", f"snapshot {snap} has no record of where it was made") from None
            if made.get("host") != self.host or made.get("arch") != self.arch:
                raise CtlError("WRONG_HOST", f"snapshot {snap} was made on {made.get('host')} "
                                             f"({made.get('arch')}), this is {self.host} ({self.arch})")
            if made.get("backing") != self._backing_id():
                raise CtlError("GOLDEN_CHANGED", f"snapshot {snap} sits on an older golden image")
            if check:
                return {}
            if self.alive(name):
                raise CtlError("RUNNING", f"stop {name} before restoring")
            shutil.copyfile(image, self.overlay(name))
            (self.work / f"{name}.fresh").unlink(missing_ok=True)  # a restored disk is kept on stop
            return {}

    def bridge(self, name: str, stdin=None, stdout=None) -> None:
        """Pump raw bytes between the ssh channel and the guest agent until either side closes."""
        cid = self._cid(name)
        if cid is None or not self.alive(name):
            raise CtlError("NOT_RUNNING", f"{name} is not running")
        family = getattr(socket, "AF_VSOCK", None)
        if family is None:
            raise CtlError("NO_VSOCK", "this host has no AF_VSOCK")
        conn = socket.socket(family, socket.SOCK_STREAM)
        try:
            conn.connect((cid, VSOCK_PORT))
        except OSError as exc:
            conn.close()
            raise CtlError("AGENT_UNAVAILABLE", f"vsock {cid}:{VSOCK_PORT}: {exc}") from exc
        with conn:
            pump(stdin if stdin is not None else sys.stdin.fileno(),
                 stdout if stdout is not None else sys.stdout.fileno(), conn)


def pump(in_fd: int, out_fd: int, conn: socket.socket) -> None:
    """in_fd -> conn and conn -> out_fd until either side reaches EOF."""
    while True:
        ready, _, _ = select.select([in_fd, conn], [], [])
        if in_fd in ready:
            data = os.read(in_fd, 65536)
            if not data:
                return
            conn.sendall(data)
        if conn in ready:
            data = conn.recv(65536)
            if not data:
                return
            view = memoryview(data)
            while view:
                view = view[os.write(out_fd, view):]


# ----------------------------------------------------------------------
# The command line: a fixed grammar, word by word
# ----------------------------------------------------------------------

def parse(words: list[str]) -> tuple[str, tuple, dict]:
    """(verb, positional args, options) or CtlError("BAD_COMMAND"). Every word is checked: a word
    that is not exactly what the verb takes (``;``, ``&&``, ``$(...)``, a path) is an error."""
    if not words:
        raise CtlError("BAD_COMMAND", "no verb")
    verb, rest = words[0], list(words[1:])
    if verb == "info" and not rest:
        return verb, (), {}
    if verb in ("stop", "status", "snapshots", "bridge") and len(rest) == 1:
        return verb, (check_name(rest[0]),), {}
    if verb == "start" and len(rest) in (1, 2) and (len(rest) == 1 or rest[1] == "--fresh"):
        return verb, (check_name(rest[0]),), {"fresh": len(rest) == 2}
    if verb in ("snapshot", "drop-snapshot", "restore") and len(rest) == 2:
        return verb, (check_name(rest[0]), check_name(rest[1])), {}
    if verb == "restore" and len(rest) == 3 and rest[2] == "--check":
        return verb, (check_name(rest[0]), check_name(rest[1])), {"check": True}
    if verb == "console" and len(rest) in (1, 3) and (len(rest) == 1 or rest[1] == "--tail"):
        options = {}
        if len(rest) == 3:
            if not re.fullmatch(r"[0-9]{1,4}", rest[2]) or not 1 <= int(rest[2]) <= MAX_TAIL:
                raise CtlError("BAD_COMMAND", f"--tail takes 1..{MAX_TAIL}")
            options["tail"] = int(rest[2])
        return verb, (check_name(rest[0]),), options
    raise CtlError("BAD_COMMAND", f"not a command: {shlex.join(words)[:200]}")


def check_install(ctl: Ctl, script: Path | None = None) -> None:
    """12-13 (review): refuse to run as root, or when what every boot trusts can be changed by the user this
    runs as: this script, its folder, ROOT, images/ and the golden image (see the module docstring)."""
    if os.geteuid() == 0:
        raise CtlError("INSECURE_INSTALL", "aether-vmctl never runs as root")
    script = Path(script or __file__).resolve()
    for path in (script, script.parent, ctl.root, ctl.golden.parent, ctl.golden):
        if path.exists() and os.access(path, os.W_OK):
            raise CtlError("INSECURE_INSTALL", f"{path} can be written by this user; it must belong to root")


def command_words(argv: list[str], environ=None) -> list[str]:
    """The forced command's request (SSH_ORIGINAL_COMMAND) wins over argv; split, never a shell."""
    environ = os.environ if environ is None else environ
    if "SSH_ORIGINAL_COMMAND" in environ:
        try:
            return shlex.split(environ["SSH_ORIGINAL_COMMAND"])
        except ValueError as exc:
            raise CtlError("BAD_COMMAND", f"cannot split the command: {exc}") from exc
    return list(argv)


def main(argv: list[str] | None = None, environ=None, ctl: Ctl | None = None, out=None) -> int:
    out = out or sys.stdout
    words: list[str] = []
    try:
        words = command_words(sys.argv[1:] if argv is None else argv, environ)
        verb, args, options = parse(words)
        if ctl is None:  # run for real (tests pass their own Ctl on a temporary root)
            ctl = Ctl()
            check_install(ctl)
        if verb == "bridge":
            ctl.bridge(*args)
            return 0
        reply = {"ok": True, **getattr(ctl, verb.replace("-", "_"))(*args, **options)}
    except CtlError as exc:
        reply = {"ok": False, "code": exc.code, "message": str(exc)}
    except OSError as exc:
        reply = {"ok": False, "code": "OS_ERROR", "message": str(exc)[:300]}
    except Exception as exc:  # one JSON line whatever happens
        reply = {"ok": False, "code": "INTERNAL", "message": f"{type(exc).__name__}: {exc}"[:300]}
    if words[:1] == ["bridge"]:  # the bridge's stdout is the agent's byte stream: errors go to stderr
        print(f"aether-vmctl: {reply['code']}: {reply['message']}", file=sys.stderr)
        return 1
    out.write(json.dumps(reply) + "\n")
    out.flush()
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
