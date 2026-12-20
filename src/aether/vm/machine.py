"""The VM from the host's side (M8 VM): build, start, talk to, snapshot, stop.

Files (under ``data/vm`` by default):
- ``disk.raw``    the provisioned Debian disk (an APFS clone of the image, so
                  copies are instant and take no space until they diverge);
- ``efi.vars``    the EFI variable store;
- ``vm.sock``     the Unix socket bridged to the guest agent (vsock port 5000);
- ``snapshots/``  APFS clones of disk.raw.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

SOURCE = Path(__file__).with_name("host.swift")
ENTITLEMENTS = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>com.apple.security.virtualization</key><true/></dict></plist>
"""
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class VMError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def vm_dir() -> Path:
    from aether.config.settings import DATA_DIR
    return Path(os.environ.get("AETHER_VM_DIR", DATA_DIR / "vm"))


def build_host(binary: Path | None = None) -> Path:
    """Compile and ad-hoc sign aether-vm (with the virtualization entitlement) if needed."""
    from aether.config.settings import DATA_DIR

    binary = Path(binary or DATA_DIR / "bin" / "aether-vm")
    if binary.exists() and binary.stat().st_mtime >= SOURCE.stat().st_mtime:
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    built = subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(binary)], capture_output=True, text=True,
                           timeout=900)
    if built.returncode != 0:
        raise VMError("BUILD_FAILED", built.stderr.strip()[-500:])
    plist = binary.with_suffix(".entitlements")
    plist.write_text(ENTITLEMENTS)
    signed = subprocess.run(["codesign", "--force", "--entitlements", str(plist), "-s", "-", str(binary)],
                            capture_output=True, text=True)
    if signed.returncode != 0:
        raise VMError("SIGN_FAILED", signed.stderr.strip())
    return binary


def clone(source: Path, target: Path) -> None:
    """APFS copy-on-write clone (cp -c): instant, no extra space until blocks change.
    12-13: on Linux (the G16) GNU cp, reflinked where the filesystem can and sparse otherwise, so a 3 GB
    image that is mostly holes stays small."""
    if target.exists():
        target.unlink()
    flags = ["-c"] if sys.platform == "darwin" else ["--reflink=auto", "--sparse=always"]
    done = subprocess.run(["cp", *flags, str(source), str(target)], capture_output=True, text=True)
    if done.returncode != 0:
        shutil.copyfile(source, target)  # not APFS: a plain copy still works


class ConsoleMatch:
    """A match in the console text with absolute positions (counted from the start of the boot)."""

    def __init__(self, match: re.Match, base: int):
        self._match, self._base = match, base

    def start(self, group: int = 0) -> int:
        return self._base + self._match.start(group)

    def end(self, group: int = 0) -> int:
        return self._base + self._match.end(group)

    def group(self, *groups):
        return self._match.group(*groups)


class VirtualMachine:
    host = "local"  # 12-13: the VM on this Mac (a RemoteVirtualMachine names the G16; see backend.VMBackend)

    def __init__(self, directory: Path | None = None, *, cpus: int = 2, memory_mb: int = 2048,
                 call_timeout: float = 30.0):
        self.dir = Path(directory or vm_dir())
        self.disk = self.dir / "disk.raw"
        self.efi = self.dir / "efi.vars"
        self.socket_path = self.dir / "vm.sock"
        self.snapshot_dir = self.dir / "snapshots"
        self.cpus, self.memory_mb, self.call_timeout = cpus, memory_mb, call_timeout
        self.process: subprocess.Popen | None = None
        self.console: deque[str] = deque(maxlen=2000)
        self._console_text = ""
        self._console_dropped = 0  # characters cut from the front of _console_text (offsets stay absolute)
        self._console_lock = threading.Condition()
        self._conn: socket.socket | None = None
        self._stream = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._disk_lock: int | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def provisioned(self) -> bool:
        return self.disk.exists() and (self.dir / "provisioned").exists()

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def renew(self, golden: "VirtualMachine") -> None:
        """Replace this VM's disk with a new APFS clone of ``golden``'s (M30: the workshop boots fresh each time).
        12-13: moved here from VMComponent, so the component asks its backend for a fresh boot instead of
        touching files on this Mac (a VM on the G16 makes its own fresh overlay)."""
        if not golden.provisioned():
            raise VMError("NOT_PROVISIONED", f"{golden.disk} is not provisioned; run aether.vm.provision first")
        self.stop()
        self.dir.mkdir(parents=True, exist_ok=True)
        clone(golden.disk, self.disk)
        shutil.copy(golden.efi, self.efi)
        (self.dir / "provisioned").write_text(f"a fresh clone of {golden.disk}\n")

    def start(self, network: bool = False) -> None:
        if self.alive():
            return
        if not self.disk.exists():
            raise VMError("NO_DISK", f"{self.disk} does not exist; run aether.vm.provision first")
        self._claim_disk()
        try:
            command = self.host_command(network)
        except BaseException:
            self._release_disk()
            raise
        # the host inherits the disk lock: it stays held while any VM runs on this disk, even one
        # whose parent was killed, so a second VM never boots on the same disk
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, bufsize=0, pass_fds=(self._disk_lock,))
        (self.dir / "vm.pid").write_text(str(self.process.pid))
        with self._console_lock:  # 12-20: positions count from the start of this boot, never an earlier one's
            self._console_text, self._console_dropped = "", 0
        threading.Thread(target=self._read_console, args=(self.process.stdout,), daemon=True).start()
        threading.Thread(target=self._read_console, args=(self.process.stderr, "[host] "), daemon=True).start()

    def host_command(self, network: bool) -> list[str]:
        """The process that runs the VM; its stdin/stdout are the guest's console (12-13: a QemuVM on the
        G16 gives qemu's instead)."""
        binary = build_host()
        command = [str(binary), "--disk", str(self.disk), "--efi", str(self.efi), "--socket", str(self.socket_path),
                   "--cpus", str(self.cpus), "--memory-mb", str(self.memory_mb)]
        if network:
            command.append("--net")
        return command

    def _read_console(self, pipe, prefix: str = "") -> None:
        for raw in iter(lambda: pipe.read(4096), b""):
            self._append_console(raw.decode("utf-8", "replace"), prefix)

    CONSOLE_KEEP = 200_000

    def _append_console(self, text: str, prefix: str = "") -> None:
        """12-13 (review): the text keeps its newest CONSOLE_KEEP characters, but positions (mark, expect,
        run) count from the start of the boot, so a long session (the G16 copies 2.9 MB of story files
        over the console) does not lose its place once the front is cut."""
        with self._console_lock:
            whole = self._console_text + (prefix + text if prefix else text)
            cut = max(0, len(whole) - self.CONSOLE_KEEP)
            self._console_dropped += cut
            self._console_text = whole[cut:]
            for line in text.splitlines():
                self.console.append(prefix + line)
            self._console_lock.notify_all()

    def wait_agent(self, timeout: float = 180.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            if not self.alive():
                raise VMError("STOPPED", "the VM exited:\n" + "\n".join(list(self.console)[-15:]))
            try:
                return self.call("ping")
            except VMError as exc:
                last = exc
                self._drop()
                time.sleep(1.0)
        raise VMError("AGENT_TIMEOUT", f"the guest agent did not answer in {timeout:.0f}s ({last})")

    def _claim_disk(self, wait: float = 40.0) -> None:
        """Lock the disk for one VM. Two VMs on one disk corrupt its filesystem (found in the long
        run, 12-09): a VM left running by a killed parent is asked to shut down first."""
        if self._disk_lock is not None:
            return
        fd = os.open(self.dir / "vm.lock", os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + wait
        asked = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._disk_lock = fd
                return
            except BlockingIOError:
                if not asked:
                    asked = True
                    try:
                        os.kill(int((self.dir / "vm.pid").read_text()), signal.SIGTERM)  # a clean guest shutdown
                    except (OSError, ValueError):
                        pass
                if time.monotonic() > deadline:
                    os.close(fd)
                    raise VMError("DISK_IN_USE", f"another VM is still running on {self.disk}")
                time.sleep(0.5)

    def _release_disk(self) -> None:
        if self._disk_lock is not None:
            os.close(self._disk_lock)
            self._disk_lock = None

    def stop(self, timeout: float = 30.0) -> None:
        self._drop()
        if self.process is None:
            self._release_disk()
            return
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            if pipe:
                pipe.close()
        self.process = None
        self._release_disk()

    # ------------------------------------------------------------------
    # Serial console (provisioning)
    # ------------------------------------------------------------------

    def send(self, text: str) -> None:
        self.process.stdin.write(text.encode())
        self.process.stdin.flush()

    def expect(self, pattern: str, timeout: float = 60.0, since: int = 0) -> "ConsoleMatch":
        """The first match at or after the absolute position ``since``; its start() and end() are absolute."""
        regex = re.compile(pattern)
        deadline = time.monotonic() + timeout
        with self._console_lock:
            while True:
                match = regex.search(self._console_text, max(0, since - self._console_dropped))
                if match:
                    return ConsoleMatch(match, self._console_dropped)
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self.alive():
                    tail = self._console_text[-600:]
                    raise VMError("CONSOLE_TIMEOUT", f"no {pattern!r} on the console; last output:\n{tail}")
                self._console_lock.wait(min(remaining, 0.5))

    def mark(self) -> int:
        with self._console_lock:
            return self._console_dropped + len(self._console_text)

    def run(self, command: str, timeout: float = 120.0) -> tuple[int, str]:
        """Run a shell command on the console (as root during provisioning); (status, output)."""
        token = f"__AETHER_{int(time.time() * 1000) % 10**9}__"
        start = self.mark()
        self.send(f"{command}; echo {token}$?{token}\n")
        match = self.expect(rf"{token}(\d+){token}", timeout, start)
        with self._console_lock:
            base = self._console_dropped
            output = self._console_text[max(0, start - base):max(0, match.start() - base)]
        return int(match.group(1)), output

    # ------------------------------------------------------------------
    # The agent (vsock)
    # ------------------------------------------------------------------

    def _connect(self) -> None:
        if self._conn is not None:
            return
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(self.call_timeout)
        try:
            conn.connect(str(self.socket_path))
        except OSError as exc:
            conn.close()
            raise VMError("AGENT_UNAVAILABLE", f"cannot reach the bridge: {exc}") from exc
        self._conn, self._stream = conn, conn.makefile("rwb")

    def _drop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except OSError:
                pass
        if self._conn is not None:
            self._conn.close()
        self._conn = self._stream = None

    def call(self, op: str, **params):
        with self._lock:
            self._connect()
            self._next_id += 1
            try:
                self._stream.write((json.dumps({"id": self._next_id, "op": op, "params": params}) + "\n").encode())
                self._stream.flush()
                line = self._stream.readline()
            except OSError as exc:
                self._drop()
                raise VMError("AGENT_UNAVAILABLE", f"{op}: {exc}") from exc
            if not line:
                self._drop()
                raise VMError("AGENT_UNAVAILABLE", f"{op}: the agent closed the connection")
            reply = json.loads(line)
        if not reply.get("ok"):
            raise VMError(reply.get("code", "AGENT_ERROR"), reply.get("message", "failed"))
        return reply["value"]

    # ------------------------------------------------------------------
    # Snapshots (APFS clones; crash-consistent while running)
    # ------------------------------------------------------------------

    def snapshot(self, name: str) -> Path:
        if not _NAME.match(name):
            raise VMError("INVALID_NAME", f"invalid snapshot name {name!r}")
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        target = self.snapshot_dir / f"{name}.raw"
        clone(self.disk, target)
        return target

    def snapshots(self) -> list[str]:
        return sorted(p.stem for p in self.snapshot_dir.glob("*.raw")) if self.snapshot_dir.exists() else []

    def drop_snapshot(self, name: str) -> None:
        (self.snapshot_dir / f"{name}.raw").unlink(missing_ok=True)

    def restore(self, name: str) -> None:
        source = self.snapshot_dir / f"{name}.raw"
        if not source.exists():
            raise VMError("NOT_FOUND", f"no snapshot {name}")
        running = self.alive()
        self.stop()
        clone(source, self.disk)
        if running:
            self.start()
            self.wait_agent()
