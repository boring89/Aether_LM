"""The workshop VM on another computer (the G16), reached by ssh (12-13; docs/vm-g16-plan.md).

On the G16 a dedicated user ``aethervm`` runs QEMU/KVM; its authorized key may only run one program
(``command="/srv/aether-vm/aether-vmctl",restrict,from="<Mac>"``), which reads the requested command from
``SSH_ORIGINAL_COMMAND``. The contract with it (``vmctl.py``):

    ssh <SSH_OPTIONS> -i <key> -o UserKnownHostsFile=<known_hosts> <user>@<host> <verb> <args...>

- names (VM, snapshot): ``^[a-z0-9][a-z0-9_-]{0,31}$``;
- every verb but ``bridge`` prints one JSON line, ``{"ok": true, ...}`` or ``{"ok": false, "code", "message"}``;
- ``info`` -> arch, golden, version; ``start <name> [--fresh]`` -> cid, cpus, memory_mb; ``stop <name>``;
  ``status <name>`` -> alive; ``console <name> [--tail N]`` -> text; ``snapshot <name> <snap>`` -> dropped
  (a running VM is frozen for the copy); ``snapshots <name>`` -> names; ``drop-snapshot <name> <snap>``;
  ``restore <name> <snap> [--check]`` (WRONG_HOST for a snapshot made on another host or arch; RUNNING if
  the VM runs; ``--check``: every refusal but RUNNING, nothing changed);
- ``bridge <name>``: raw bytes, stdin -> the guest agent (vsock port 5000) -> stdout, until either side closes.
  The agent speaks the same JSON lines as on the Mac, so ``call`` is the Mac VM's, over a pipe.
- M42 (docs/m42.md §3, §5): ``info`` also gives ``net {golden, proxy}`` and ``features``; ``start <name> [--fresh]
  --net`` boots a VM on golden-net.qcow2 with a CID the G16's filtering proxy serves; ``net-status``;
  ``net-log <name> [--tail N]``; ``net-off``. ``net-on`` is deliberately not in VERBS: the daemon can turn the
  network off, never back on (only ``scripts/vm_net.py on``, run by the user, sends it).

``SelectingVM`` picks the G16 when it answers, else the Mac's own VM (unless ``AETHER_VM_FALLBACK=none``),
once per boot: it never moves a running VM.
"""

from __future__ import annotations

import json
import logging
import os
import re
import selectors
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .machine import VMError

LOG = logging.getLogger("aether.vm.remote")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
VERBS = ("info", "start", "stop", "status", "console", "snapshot", "snapshots", "drop-snapshot", "restore", "bridge",
         "net-status", "net-log", "net-off")
_ARG = re.compile(r"^(?:[a-z0-9][a-z0-9_-]{0,31}|--[a-z]+|[0-9]{1,6})$")
_TARGET = re.compile(r"^[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
PROTOCOL_VERSION = 1
UNREACHABLE = frozenset({"REMOTE_UNREACHABLE", "REMOTE_TIMEOUT"})  # no answer, as opposed to an answer
# Only what one forced command needs. -F /dev/null: no user or system ssh_config, so nothing can add a
# ProxyCommand, a forwarding or a shared master connection behind our back; the options below say the rest.
SSH_OPTIONS = ("-F", "/dev/null", "-T", "-x", "-a",
               "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "GlobalKnownHostsFile=/dev/null",
               "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
               "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
               "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "PermitLocalCommand=no",
               "-o", "UpdateHostKeys=no", "-o", "PasswordAuthentication=no",
               "-o", "KbdInteractiveAuthentication=no", "-o", "LogLevel=ERROR")
TIMEOUTS = {"info": 8.0, "status": 10.0, "console": 15.0, "snapshots": 15.0, "start": 90.0, "stop": 60.0,
            "snapshot": 180.0, "drop-snapshot": 60.0, "restore": 180.0,
            "net-status": 10.0, "net-log": 20.0, "net-off": 10.0}


def check_name(name: str, what: str = "name") -> str:
    # 12-13 (review): fullmatch here and below, as "$" would also let a trailing newline through
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise VMError("INVALID_NAME", f"invalid {what} {name!r}: lowercase letters, digits, - _ (at most 32)")
    return name


def parse_reply(verb: str, status: int, out: str, err: str = "") -> dict:
    """The one JSON line a verb prints; VMError with its code if it says no. 255 is ssh's own failure."""
    line = next((l for l in reversed((out or "").splitlines()) if l.strip().startswith("{")), "")
    try:
        reply = json.loads(line) if line else None
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        tail = (err or "").strip()[-300:]
        if status == 255:
            raise VMError("REMOTE_UNREACHABLE", f"{verb}: ssh failed: {tail or 'no reason given'}")
        raise VMError("REMOTE_BAD_REPLY", f"{verb}: no JSON reply (exit {status}): {tail or (out or '')[-200:]}")
    if reply.get("ok") is not True:
        raise VMError(str(reply.get("code") or "REMOTE_ERROR"), f"{verb}: {reply.get('message') or 'failed'}")
    return reply


# ---------------------------------------------------------------------------- the agent's byte stream


class Channel:
    """A byte stream to the guest agent with deadlines on both directions: the stdin and stdout of an ssh
    bridge, or (in tests) one end of a socketpair. Reads and writes go straight to the file descriptors, so
    a reply already received is never stuck in a buffer that select cannot see."""

    def __init__(self, read_fd: int, write_fd: int, close=None, alive=None):
        self.read_fd, self.write_fd = read_fd, write_fd
        self._close, self._alive = close, alive
        self._buffer = b""
        self.closed = False

    def alive(self) -> bool:
        return not self.closed and (self._alive is None or self._alive())

    def _wait(self, fd: int, event: int, deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("the agent did not answer in time")
        with selectors.DefaultSelector() as selector:
            selector.register(fd, event)
            if not selector.select(remaining):
                raise TimeoutError("the agent did not answer in time")

    def send(self, data: bytes, deadline: float) -> None:
        view = memoryview(data)
        while view:
            self._wait(self.write_fd, selectors.EVENT_WRITE, deadline)
            sent = os.write(self.write_fd, view[:65536])
            view = view[sent:]

    def readline(self, deadline: float, limit: int = 64 * 1024 * 1024) -> bytes:
        """One line, newline included; b"" when the other side closed first."""
        while b"\n" not in self._buffer:
            if len(self._buffer) > limit:
                raise OSError("the agent's reply is too long")
            self._wait(self.read_fd, selectors.EVENT_READ, deadline)
            chunk = os.read(self.read_fd, 65536)
            if not chunk:
                return b""
            self._buffer += chunk
        line, _, self._buffer = self._buffer.partition(b"\n")
        return line + b"\n"

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._close is not None:
            try:
                self._close()
            except OSError:
                pass


def _process_channel(process: subprocess.Popen, errors=None, host: str = "?") -> Channel:
    def close():
        try:
            process.stdin.close()  # EOF: the bridge on the G16 closes the vsock connection and exits
        except OSError:
            pass
        try:
            process.wait(2)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(3)
        process.stdout.close()
        if errors is not None:  # 12-13 (review): why a bridge failed (NOT_RUNNING, NO_VSOCK) is worth a log line
            try:
                errors.seek(0)
                said = errors.read()[-300:].decode("utf-8", "replace").strip()
                errors.close()
            except OSError:
                said = ""
            if said:
                LOG.warning("the bridge to %s said: %s", host, said)

    return Channel(process.stdout.fileno(), process.stdin.fileno(), close=close,
                   alive=lambda: process.poll() is None)


# ---------------------------------------------------------------------------- ssh


class SSHTransport:
    """Runs one verb of aether-vmctl on the G16 over ssh, or opens a bridge to its guest agent."""

    def __init__(self, target: str, key: Path, known_hosts: Path, *, ssh: str = "ssh"):
        if not _TARGET.fullmatch(target or ""):
            raise VMError("INVALID_HOST", f"AETHER_VM_HOST must look like user@host, not {target!r}")
        self.target = target
        self.key, self.known_hosts, self.ssh = Path(key).expanduser(), Path(known_hosts).expanduser(), ssh

    def argv(self, verb: str, *args: str) -> list[str]:
        if verb not in VERBS:
            raise VMError("INVALID_VERB", f"unknown verb {verb!r}")
        for arg in args:
            if not _ARG.fullmatch(str(arg)):
                raise VMError("INVALID_NAME", f"invalid argument {arg!r}")
        return [self.ssh, *SSH_OPTIONS, "-i", str(self.key), "-o", f"UserKnownHostsFile={self.known_hosts}",
                self.target, verb, *map(str, args)]

    def run(self, verb: str, *args: str, timeout: float | None = None) -> dict:
        timeout = timeout or TIMEOUTS.get(verb, 60.0)
        try:
            done = subprocess.run(self.argv(verb, *args), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise VMError("REMOTE_TIMEOUT", f"{verb}: {self.target} did not answer in {timeout:.0f}s") from exc
        except OSError as exc:
            raise VMError("REMOTE_UNREACHABLE", f"{verb}: {exc}") from exc
        return parse_reply(verb, done.returncode, done.stdout, done.stderr)

    def bridge(self, name: str) -> Channel:
        argv = self.argv("bridge", check_name(name))
        errors = tempfile.TemporaryFile()  # a file, not a pipe: nothing can block on a full stderr
        try:
            process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                       bufsize=0)
        except OSError as exc:
            errors.close()
            raise VMError("AGENT_UNAVAILABLE", f"cannot start the bridge: {exc}") from exc
        return _process_channel(process, errors, self.target)


# ---------------------------------------------------------------------------- the VM on the G16


class RemoteVirtualMachine:
    """The VM ``name`` on the G16, through ``transport`` (an SSHTransport, or a fake in tests)."""

    status_every = 10.0  # how long an answer to ``status`` is trusted: the component asks every 2 s
    # 12-13 (review): how many failed ``status`` questions in a row (each up to 10 s) before a VM we cannot reach
    # counts as gone. The G16 is on Wi-Fi: a few seconds' drop must not end a game and boot anew.
    unreachable_limit = 3
    retry_every = 3.0  # after an unanswered ``status``, how long the last answer stands before asking again
    settle_every = 60.0  # how often a ``stop`` the G16 still owes is asked again
    snapshots_every = 60.0

    def __init__(self, transport, name: str = "workshop", *, directory: Path | None = None, cpus: int = 4,
                 memory_mb: int = 4096, call_timeout: float = 30.0, net: bool = False):
        """``net`` (M42): boot on the G16's golden-net image, whose only way out is the filtering proxy. It has
        nothing to do with ``start(network=True)``, a NIC, which no VM on the G16 ever gets."""
        from .machine import vm_dir
        self.transport, self.name = transport, check_name(name)
        self.net = bool(net)
        self.host = transport.target
        self.dir = Path(directory or vm_dir().parent / f"vm-{name}-remote")
        self.cpus, self.memory_mb, self.call_timeout = cpus, memory_mb, call_timeout
        self.cid: int | None = None
        self._booted = False
        self._fresh = False
        self._alive_cache: tuple[float, bool] = (0.0, False)
        self._snapshot_cache: tuple[float, list[str]] | None = None
        self.last_dropped: list[str] = []  # what the G16 pruned at the last snapshot (SelectingVM forgets them)
        self._channel: Channel | None = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._failed_status = 0
        self.unreachable = False  # the last ``status`` went unanswered: the G16 away, not the VM dead
        # 12-13 (review): a ``stop`` the G16 may still owe. True at first: an earlier daemon (killed, or cut off
        # from the G16 when it stopped) may have left this VM running there, 4 GB beside the model server.
        self.stop_owed = True
        self._settled_at = 0.0

    # lifecycle ------------------------------------------------------------------------------

    def info(self, timeout: float | None = None) -> dict:
        return self.transport.run("info", timeout=timeout)

    def reachable(self, timeout: float = 4.0) -> bool:
        """Does the G16 answer, with a golden image to boot from, in the protocol we speak?"""
        try:
            info = self.info(timeout)
        except VMError as exc:
            LOG.warning("the VM host %s is away: %s", self.host, exc)
            return False
        if info.get("version") != PROTOCOL_VERSION or not info.get("golden"):
            LOG.warning("the VM host %s cannot boot the workshop: %s", self.host, info)
            return False
        if self.net and not ("net" in (info.get("features") or ())
                             and isinstance(info.get("net"), dict) and info["net"].get("golden")):
            LOG.warning("the VM host %s cannot boot a net VM: %s", self.host, info)
            return False
        return True

    def provisioned(self) -> bool:
        try:
            return bool(self.info().get("golden"))
        except VMError:
            return False

    def alive(self) -> bool:
        if not self._booted:
            return False
        checked, alive = self._alive_cache
        if time.monotonic() - checked < self.status_every:
            return alive
        try:
            alive = bool(self.transport.run("status", self.name).get("alive"))
        except VMError as exc:
            self.unreachable = exc.code in UNREACHABLE
            if self.unreachable and self._failed_status + 1 < self.unreachable_limit:
                # 12-13 (review): not an answer. Keep what we knew and ask again in ``retry_every`` seconds (one
                # tick asks ``alive`` twice); only an outage that lasts makes the VM count as gone.
                self._failed_status += 1
                self._alive_cache = (time.monotonic() - self.status_every + self.retry_every, alive)
                LOG.warning("no status from %s (%d in a row): %s", self.host, self._failed_status, exc)
                return alive
            LOG.warning("no status from %s: %s", self.host, exc)
            alive = False  # a VM we cannot reach for long is as good as gone: the component boots again
        else:
            self.unreachable = False
        self._failed_status = 0
        self._alive_cache = (time.monotonic(), alive)
        return alive

    def settle(self) -> bool:
        """Ask the G16 again for a ``stop`` it still owes (at most every ``settle_every`` seconds), while
        nothing is booted here. True when nothing is owed any more."""
        if not self.stop_owed:
            return True
        if self._booted or time.monotonic() - self._settled_at < self.settle_every:
            return False
        self._settled_at = time.monotonic()
        try:
            self.transport.run("stop", self.name)
        except VMError as exc:
            if exc.code in UNREACHABLE:
                LOG.warning("the VM on %s may still be running; will ask again: %s", self.host, exc)
                return False
            LOG.debug("stop on %s: %s", self.host, exc)  # most often: nothing was running
        self.stop_owed = False
        return True

    def known_alive(self) -> bool:
        """What ``alive`` last found, without asking the G16 (for status screens that refresh every 2 s)."""
        return self._booted and self._alive_cache[1]

    def renew(self, golden=None) -> None:
        """The next boot starts from a new overlay on the G16's read-only golden image (``golden`` is the
        Mac's and is not used). A VM left running there by an earlier run is stopped first."""
        self._drop()
        self._booted = False
        self._alive_cache = (0.0, False)
        try:
            self.transport.run("stop", self.name)
            self.stop_owed = False
        except VMError as exc:  # most often: nothing was running
            if exc.code not in UNREACHABLE:
                self.stop_owed = False
            LOG.debug("stop before a fresh boot on %s: %s", self.host, exc)
        self._fresh = True

    def start(self, network: bool = False) -> None:
        if network:
            raise VMError("NO_NETWORK", "a VM on the G16 never has a network device")
        if self.alive():
            return
        try:
            reply = self.transport.run("start", self.name, *(["--fresh"] if self._fresh else []),
                                       *(["--net"] if self.net else []))
        except VMError:
            # 12-13 (review): a start that timed out or lost its ssh may have left qemu running there (4 GB
            # beside the model server) while the Mac boots its own: always ask the G16 to stop it
            self._halt()
            raise
        self.cid = reply.get("cid")
        self.cpus = int(reply.get("cpus", self.cpus))
        self.memory_mb = int(reply.get("memory_mb", self.memory_mb))
        self._booted, self._fresh = True, False
        self._alive_cache = (time.monotonic(), True)
        self._snapshot_cache = None

    def stop(self, timeout: float = 30.0) -> None:
        self._drop()
        if self._booted:
            self._halt()

    def _halt(self) -> None:
        """Send ``stop`` whatever this side believes (it is safe to repeat on the G16); never raises: the
        component stops in its own error paths."""
        self._drop()
        self._booted = False
        self._alive_cache = (0.0, False)
        self._failed_status = 0
        try:
            self.transport.run("stop", self.name)
            self.stop_owed = False
        except VMError as exc:
            if exc.code in UNREACHABLE:  # 12-13 (review): it may still run there; asked again (``settle``)
                self.stop_owed = True
                self._settled_at = time.monotonic()
            LOG.warning("could not stop the VM on %s: %s", self.host, exc)

    def wait_agent(self, timeout: float = 180.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            if not self.alive():
                raise VMError("STOPPED", "the VM on the G16 exited:\n" + "\n".join(list(self.console)[-15:]))
            try:
                return self.call("ping")
            except VMError as exc:
                last = exc
                self._drop()
                time.sleep(1.0)
        raise VMError("AGENT_TIMEOUT", f"the guest agent did not answer in {timeout:.0f}s ({last})")

    @property
    def console(self) -> list[str]:
        try:
            return str(self.transport.run("console", self.name, "--tail", "150").get("text") or "").splitlines()
        except VMError as exc:
            return [f"(no console from {self.host}: {exc})"]

    # the agent ------------------------------------------------------------------------------

    def _connect(self) -> None:
        if self._channel is not None and self._channel.alive():
            return
        self._drop()
        self._channel = self.transport.bridge(self.name)

    def _drop(self) -> None:
        if self._channel is not None:
            self._channel.close()
        self._channel = None

    def call(self, op: str, **params):
        """As VirtualMachine.call: one JSON line out, one back, within ``call_timeout``; a broken bridge is
        dropped and the next call opens a new one."""
        with self._lock:
            self._connect()
            self._next_id += 1
            deadline = time.monotonic() + self.call_timeout
            try:
                self._channel.send((json.dumps({"id": self._next_id, "op": op, "params": params}) + "\n").encode(),
                                   deadline)
                line = self._channel.readline(deadline)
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

    # the network (M42) ------------------------------------------------------------------------

    def net_status(self) -> dict:
        """The proxy's state as vmctl sees it: proxy (on|off|cut|absent), golden, flags, status."""
        return self.transport.run("net-status")

    def net_log(self, tail: int = 100) -> dict:
        """The proxy's log lines of this VM's last net boot: {cid, lines}."""
        return self.transport.run("net-log", self.name, "--tail", str(max(1, min(500, int(tail)))))

    def net_off(self) -> dict:
        return self.transport.run("net-off")

    # snapshots (made and kept on the G16) -----------------------------------------------------

    def snapshot(self, name: str) -> str:
        reply = self.transport.run("snapshot", self.name, check_name(name, "snapshot name"))
        self.last_dropped = [str(n) for n in reply.get("dropped") or []]
        self._snapshot_cache = None
        return name

    def snapshots(self) -> list[str]:
        """The component's status lists them every two seconds. 12-13 (review): only this Mac changes them, so
        between boots the last list stands (no ssh while the workshop rests); while a boot runs it is asked at
        most once a minute, a failure included (no ssh every tick, and one warning a minute, while away)."""
        cached = self._snapshot_cache
        if cached is not None and (not self._booted or time.monotonic() - cached[0] < self.snapshots_every):
            return list(cached[1])
        try:
            names = sorted(str(n) for n in self.transport.run("snapshots", self.name).get("names") or [])
        except VMError as exc:
            LOG.warning("no snapshot list from %s: %s", self.host, exc)
            names = list(cached[1]) if cached else []
        self._snapshot_cache = (time.monotonic(), names)
        return list(names)

    def drop_snapshot(self, name: str) -> None:
        try:
            self.transport.run("drop-snapshot", self.name, check_name(name, "snapshot name"))
        except VMError as exc:
            if exc.code != "NOT_FOUND":
                raise
        self._snapshot_cache = None

    def restore(self, name: str) -> None:
        check_name(name, "snapshot name")
        # 12-13 (review): first ask whether the G16 would restore it (NOT_FOUND, WRONG_HOST, GOLDEN_CHANGED),
        # so a refused restore leaves the running workshop alone, as on the Mac
        self.transport.run("restore", self.name, name, "--check")
        running = self.alive()
        self._halt()  # stop even if this side thinks nothing runs: vmctl refuses a running VM (RUNNING)
        self.transport.run("restore", self.name, name)  # the G16 refuses another host's snapshot (WRONG_HOST)
        self._fresh = False  # boot the restored disk, not a new overlay
        self._snapshot_cache = None
        if running:
            self.start()
            self.wait_agent()


# ---------------------------------------------------------------------------- choosing where to boot


class SelectingVM:
    """The G16's VM when it answers, else the Mac's (``fallback="local"``) or none (``"none"``: VM_AWAY).

    The choice is made when a boot begins (``renew`` or ``start``) and holds until ``stop``: a VM is never
    moved while it runs. Snapshots belong to the computer they were made on; ``restore`` refuses one from
    another (WRONG_HOST), and the G16 checks the same again on its side."""

    def __init__(self, local, remote: RemoteVirtualMachine | None, *, fallback: str = "local", golden=None,
                 probe_timeout: float = 4.0):
        if fallback not in ("local", "none"):
            raise ValueError(f"fallback must be 'local' or 'none', not {fallback!r}")
        self.local, self.remote, self.fallback, self.golden = local, remote, fallback, golden
        self.probe_timeout = probe_timeout
        self.dir = Path(local.dir)
        self._current = None
        self._last = local
        self._renewed_from = None
        self._unstarted = False  # a host was chosen and its boot has not started yet: it may still fall back
        self._lock = threading.RLock()

    @property
    def host(self) -> str | None:
        """Where the current boot is, or None between boots."""
        current = self._current
        return current.host if current is not None else None

    @property
    def current(self):
        return self._current

    @property
    def cpus(self) -> int:
        return (self._current or self._last).cpus

    @property
    def memory_mb(self) -> int:
        return (self._current or self._last).memory_mb

    @property
    def console(self):
        return (self._current or self._last).console

    def _choose(self):
        with self._lock:
            if self._current is not None:
                return self._current
            if self.remote is not None and self.remote.reachable(self.probe_timeout):
                chosen = self.remote
            elif self.fallback == "none":
                raise VMError("VM_AWAY", f"the VM host {getattr(self.remote, 'host', '?')} is away and "
                                         "AETHER_VM_FALLBACK=none: no VM on this Mac")
            else:
                chosen = self.local
                if self.remote is not None:
                    LOG.warning("the VM host %s is away: booting the VM on this Mac", self.remote.host)
            self._current = self._last = chosen
            self._unstarted = True
            return chosen

    def provisioned(self) -> bool:
        return self.remote is not None or (self.golden or self.local).provisioned()

    @property
    def unreachable(self) -> bool:
        """Is the current boot on a G16 that stopped answering (not a VM that died)?"""
        return bool(getattr(self._current, "unreachable", False))

    @property
    def stop_owed(self) -> bool:
        return bool(self.remote is not None and self.remote.stop_owed)

    def settle(self) -> bool:
        """Between boots: ask the G16 again for a ``stop`` it may owe (see ``RemoteVirtualMachine.settle``)."""
        with self._lock:
            if self.remote is None or self._current is self.remote:
                return True
            return self.remote.settle()

    def alive(self) -> bool:
        current = self._current
        return current is not None and current.alive()

    def known_alive(self) -> bool:
        current = self._current
        if current is None:
            return False
        known = getattr(current, "known_alive", None)
        return known() if known is not None else current.alive()

    def renew(self, golden) -> None:
        with self._lock:
            self.stop()
            self._renewed_from = golden
            self._choose().renew(golden)

    def start(self, network: bool = False) -> None:
        if network:  # 12-13 (review): never, wherever it would boot; a refusal must not fall back to a NIC
            raise VMError("NO_NETWORK", "the workshop VM never has a network device")
        with self._lock:
            chosen = self._choose()
            # 12-13 (review): only a boot that has not started yet may fall back; a running one is never moved,
            # even when its G16 stops answering (the component then stops it and boots anew)
            may_move, self._unstarted = self._unstarted, False
            try:
                chosen.start(network=network)
            except VMError as exc:
                if not may_move or chosen is not self.remote or self.fallback == "none":
                    raise
                # a G16 that answers but cannot boot is as good as away; nothing has run there yet
                LOG.warning("the VM on %s did not start (%s): booting it on this Mac", chosen.host, exc)
                chosen.stop()
                self._current = self._last = self.local
                if self._renewed_from is not None:
                    self.local.renew(self._renewed_from)
                self.local.start(network=network)

    def stop(self, timeout: float = 30.0) -> None:
        with self._lock:
            current, self._current = self._current, None
            if current is not None:
                current.stop(timeout)

    def _target(self):
        return self._current or self._last

    def wait_agent(self, timeout: float = 180.0) -> dict:
        if self._current is None:
            raise VMError("STOPPED", "the VM is not running")
        return self._current.wait_agent(timeout)

    def call(self, op: str, **params):
        current = self._current
        if current is None:
            raise VMError("AGENT_UNAVAILABLE", f"{op}: the VM is not running")
        return current.call(op, **params)

    # snapshots: on the computer of the current boot (or the last one) -------------------------

    def _origins_path(self) -> Path:
        return self.dir / "snapshot-hosts.json"

    def _origins(self) -> dict:
        try:
            found = json.loads(self._origins_path().read_text())
            return found if isinstance(found, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_origins(self, origins: dict) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self._origins_path()
            path.with_suffix(".tmp").write_text(json.dumps(origins, sort_keys=True))
            path.with_suffix(".tmp").replace(path)
        except OSError as exc:
            LOG.warning("could not keep where snapshots were made: %s", exc)

    @staticmethod
    def _hosts(origins: dict, name: str) -> list[str]:
        """The computers a snapshot of this name was made on (12-13 review: each keeps its own set, so one
        name can be on both)."""
        found = origins.get(name)
        return [found] if isinstance(found, str) else [str(h) for h in found or []]

    @classmethod
    def _forget(cls, origins: dict, name: str, host) -> None:
        left = [h for h in cls._hosts(origins, name) if h != host]
        if left:
            origins[name] = left
        else:
            origins.pop(name, None)

    def snapshot(self, name: str):
        target = self._target()
        made = target.snapshot(name)
        origins = self._origins()
        origins[name] = sorted({*self._hosts(origins, name), target.host})
        for dropped in getattr(target, "last_dropped", None) or []:  # pruned on the G16
            if dropped != name:
                self._forget(origins, dropped, target.host)
        self._save_origins(origins)
        return made

    def snapshots(self) -> list[str]:
        return self._target().snapshots()

    def drop_snapshot(self, name: str) -> None:
        target = self._target()
        target.drop_snapshot(name)
        origins = self._origins()
        if target.host in self._hosts(origins, name):
            self._forget(origins, name, target.host)
            self._save_origins(origins)

    def restore(self, name: str) -> None:
        target = self._target()
        made_on = self._hosts(self._origins(), name)
        if made_on and target.host not in made_on:
            raise VMError("WRONG_HOST", f"snapshot {name} was made on {', '.join(made_on)}, "
                                        f"and the VM is on {target.host}")
        target.restore(name)
