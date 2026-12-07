"""Host side of the Habitat: launches the sandboxed world and talks to it (M4).

The habitat is a separate process started under macOS Seatbelt
(``sandbox-exec``) with a deny-by-default profile:

- read: the Python runtime, this directory (server.py) and the habitat root;
- write: the habitat root only;
- no network, no exec of other programs, no access to the user's home.

Limits the kernel enforces: open files and per-file size (setrlimit). macOS
does not enforce memory rlimits, so the host polls the process's RSS and
kills it when it is over the limit. Every call has a timeout; a call that
hangs kills the process (it is restarted by the Habitat component).

Snapshots copy the root on the host side; restore swaps it back. This is the
"rollback the world" that a VM snapshot would give.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import queue
import resource
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..infrastructure.logging import get_logger

SERVER = Path(__file__).with_name("server.py")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"


class HabitatError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Limits:
    memory_mb: int = 512
    disk_mb: int = 256
    file_mb: int = 50
    open_files: int = 64
    call_timeout: float = 10.0


def sandbox_available() -> bool:
    return sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC)


def _runtime_dir() -> Path:
    """The directory holding the Python runtime the sandbox must be able to read."""
    base = Path(sys.base_prefix).resolve()
    for parent in base.parents:  # Homebrew: …/Cellar/python@3.12/<version>
        if parent.parent.name.startswith("python@"):
            return parent
    return base


def _quote(path: Path | str) -> str:
    return json.dumps(str(path))  # SBPL strings use the same escaping as JSON for our paths


def profile(root: Path, code: Path, runtime: Path) -> str:
    return f"""(version 1)
(deny default)
(allow process-fork)
(allow process-exec (subpath {_quote(runtime)}))
(allow file-read*
    (subpath "/System") (subpath "/usr/lib") (subpath "/usr/share")
    (subpath "/private/var/db/dyld") (subpath "/Library/Apple")
    (subpath {_quote(runtime)}) (subpath {_quote(code)}) (subpath {_quote(root)})
    (literal "/") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")
    (literal "/private/etc/localtime"))
(allow file-read-metadata)
(allow file-write* (subpath {_quote(root)}) (literal "/dev/null"))
(allow sysctl-read)
"""


class Habitat:

    def __init__(self, root: str | Path, snapshots: str | Path | None = None, *,
                 limits: Limits | None = None, width: int = 64, height: int = 20,
                 allow_probe: bool = False, sandbox: bool = True):
        self.root = Path(root).resolve()
        self.snapshot_dir = Path(snapshots).resolve() if snapshots is not None else self.root.parent / "snapshots"
        self.limits = limits or Limits()
        self.width = width
        self.height = height
        self.allow_probe = allow_probe
        self.sandbox = sandbox
        if sandbox and not sandbox_available():
            raise HabitatError("NO_SANDBOX", "sandbox-exec is not available; refusing to run unsandboxed")

        self.log = get_logger("Habitat")
        self.restarts = 0
        self._process: subprocess.Popen | None = None
        self._replies: queue.Queue = queue.Queue()
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self.last_fault = ""

    # ------------------------------------------------------------------
    # Process
    # ------------------------------------------------------------------

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process is not None else None

    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def command(self) -> list[str]:
        python = str(Path(sys.executable).resolve())
        server = [python, "-I", str(SERVER), "--root", str(self.root),
                  "--quota", str(self.limits.disk_mb * 2**20),
                  "--width", str(self.width), "--height", str(self.height)]
        if self.allow_probe:
            server.append("--allow-probe")
        if not self.sandbox:
            return server
        return [SANDBOX_EXEC, "-p", profile(self.root, SERVER.parent, _runtime_dir()), *server]

    def _limit(self) -> None:  # runs in the child before exec
        resource.setrlimit(resource.RLIMIT_NOFILE, (self.limits.open_files, self.limits.open_files))
        size = self.limits.file_mb * 2**20
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
        os.setsid()

    def start(self) -> None:
        with self._lock:
            if self.alive():
                return
            self.root.mkdir(parents=True, exist_ok=True)
            self._replies = queue.Queue()
            self._process = subprocess.Popen(
                self.command(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=self.root, env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "HOME": str(self.root)},
                preexec_fn=self._limit, text=True, encoding="utf-8", bufsize=1,
            )
            threading.Thread(target=self._read, args=(self._process, self._replies),
                             name="habitat-reader", daemon=True).start()
            threading.Thread(target=self._drain_stderr, args=(self._process,),
                             name="habitat-stderr", daemon=True).start()
            try:
                self.call("ping", timeout=10)
            except HabitatError:
                self.stop()
                raise
            self.log.info("habitat started (pid %s, root %s)", self.pid, self.root)

    def stop(self) -> None:
        with self._lock:
            process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            self._kill(process)
        self._close(process)

    def restart(self, reason: str) -> None:
        self.last_fault = reason
        self.restarts += 1
        self.log.warning("restarting habitat: %s", reason)
        with self._lock:
            if self._process is not None:
                self._kill(self._process)
                self._close(self._process)
                self._process = None
            self.start()

    @staticmethod
    def _close(process: subprocess.Popen) -> None:
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    def _read(self, process: subprocess.Popen, replies: queue.Queue) -> None:
        for line in process.stdout:
            try:
                replies.put(json.loads(line))
            except ValueError:
                replies.put({"id": None, "ok": False, "code": "BAD_REPLY", "message": line[:200]})
        replies.put(None)  # EOF

    def _drain_stderr(self, process: subprocess.Popen) -> None:
        for line in process.stderr:
            self.log.debug("habitat stderr: %s", line.rstrip())

    # ------------------------------------------------------------------
    # Calls
    # ------------------------------------------------------------------

    def call(self, op: str, timeout: float | None = None, **params: Any) -> Any:
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                raise HabitatError("UNAVAILABLE", "habitat is not running")
            request_id = next(self._ids)
            try:
                process.stdin.write(json.dumps({"id": request_id, "op": op, "params": params}) + "\n")
                process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise HabitatError("UNAVAILABLE", f"habitat pipe closed: {exc}") from exc

            deadline = time.monotonic() + (timeout or self.limits.call_timeout)
            while True:
                remaining = deadline - time.monotonic()
                try:
                    reply = self._replies.get(timeout=max(0.0, remaining))
                except queue.Empty:
                    self._kill(process)
                    raise HabitatError("TIMEOUT", f"{op} did not answer within {timeout or self.limits.call_timeout:g}s; habitat killed")
                if reply is None:
                    raise HabitatError("UNAVAILABLE", f"habitat exited during {op}")
                if reply.get("id") == request_id:
                    break

        if not reply.get("ok"):
            raise HabitatError(reply.get("code", "ERROR"), reply.get("message", ""))
        return reply.get("value")

    # Convenience wrappers
    def read_bytes(self, path: str) -> bytes:
        return base64.b64decode(self.call("fs.read", path=path)["data"])

    def write_bytes(self, path: str, data: bytes, append: bool = False) -> int:
        return self.call("fs.write", path=path, data=base64.b64encode(data).decode("ascii"), append=append)["bytes"]

    # ------------------------------------------------------------------
    # Monitoring
    # ------------------------------------------------------------------

    def rss_mb(self) -> float | None:
        """Resident memory of the sandboxed process tree's leader."""
        pid = self.pid
        if pid is None:
            return None
        # sandbox-exec execs Python in place, so the pid is the server itself.
        try:
            out = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=2).stdout.strip()
            return int(out) / 1024 if out else None
        except (subprocess.SubprocessError, ValueError):
            return None

    def disk_mb(self) -> float:
        total = 0
        for folder, _, names in os.walk(self.root):
            for name in names:
                try:
                    total += os.lstat(os.path.join(folder, name)).st_size
                except OSError:
                    pass
        return total / 2**20

    def check(self) -> str | None:
        """Enforce limits the kernel does not. Returns the fault it acted on, if any."""
        if self._process is None:
            return None
        if not self.alive():
            return f"habitat exited (code {self._process.returncode})"
        rss = self.rss_mb()
        if rss is not None and rss > self.limits.memory_mb:
            self._kill(self._process)
            return f"memory {rss:.0f} MB over the {self.limits.memory_mb} MB limit; killed"
        disk = self.disk_mb()
        if disk > self.limits.disk_mb * 1.1:
            return f"disk {disk:.0f} MB over the {self.limits.disk_mb} MB quota"
        return None

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------

    def snapshot(self, name: str) -> Path:
        _check_name(name)
        target = self.snapshot_dir / name
        with self._lock:
            if target.exists():
                shutil.rmtree(target)
            self.snapshot_dir.mkdir(parents=True, exist_ok=True)
            shutil.copytree(self.root, target, symlinks=True)
        return target

    def drop_snapshot(self, name: str) -> None:
        _check_name(name)
        with self._lock:
            shutil.rmtree(self.snapshot_dir / name, ignore_errors=True)

    def snapshots(self) -> list[str]:
        if not self.snapshot_dir.is_dir():
            return []
        return sorted(p.name for p in self.snapshot_dir.iterdir() if p.is_dir())

    def restore(self, name: str) -> None:
        _check_name(name)
        source = self.snapshot_dir / name
        if not source.is_dir():
            raise HabitatError("NOT_FOUND", f"no snapshot {name}")
        with self._lock:
            running = self.alive()
            self.stop()
            shutil.rmtree(self.root)
            shutil.copytree(source, self.root, symlinks=True)
            if running:
                self.start()


def _check_name(name: str) -> None:
    if not name or not all(c.isalnum() or c in "-_." for c in name) or name.startswith("."):
        raise HabitatError("INVALID_NAME", f"invalid snapshot name {name!r}")
