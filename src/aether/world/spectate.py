"""M47: the gate between the spectator window and the world.

The spectator is a Godot window on the Mac; the world listens only on the G16's loopback, behind a key that
may run the relay and nothing else (no port forwarding). So the Mac side needs its own small listener: the
window connects to 127.0.0.1 here, and each connection gets its own upstream to the world (ssh to the relay,
or plain TCP for a local world).

The gate lets a watcher watch and nothing more. Only ``hello`` (always as a spectator, whatever was asked),
``state``, ``subscribe`` and ``bye`` go up; everything else is answered here with NOT_ALLOWED and never
reaches the world. The server refuses a spectator's actions too; this is the same rule one step earlier, so
that no program talking to this port can become the agent, take her place (there is one agent seat) or move
her body.
"""

from __future__ import annotations

import json
import socket
import socketserver
import subprocess
import threading

from .bridge import ssh_argv
from .protocol import MAX_LINE

WATCHING = ("hello", "state", "subscribe", "bye")
RETRY_AFTER = 10.0  # seconds between upstream tries: a failing ssh login must never be retried in a burst


def screen(line: bytes) -> tuple[bytes | None, bytes | None]:
    """What to send up and what to answer here, for one line from the window. One of the two is None."""
    try:
        message = json.loads(line)
    except ValueError:
        message = None
    if not isinstance(message, dict):
        return None, _refusal(None, "BAD_REQUEST", "one JSON object per line")
    op = message.get("op")
    if op not in WATCHING:
        return None, _refusal(message.get("id"), "NOT_ALLOWED", "this door is for watching")
    if op == "hello":
        message["role"] = "spectator"
    return (json.dumps(message, separators=(",", ":")) + "\n").encode(), None


def _refusal(id_, code: str, text: str) -> bytes:
    return (json.dumps({"id": id_, "ok": False, "error": code, "message": text},
                       separators=(",", ":")) + "\n").encode()


class TcpUpstream:
    def __init__(self, host: str, port: int):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(None)
        self.reader = self.sock.makefile("rb")

    def write(self, data: bytes) -> None:
        self.sock.sendall(data)

    def readline(self) -> bytes:
        return self.reader.readline()

    def close(self) -> None:
        for closing in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                closing()
            except OSError:
                pass


class SshUpstream:
    def __init__(self, target: str, command: str, key: str = "", known_hosts: str = "", popen=subprocess.Popen):
        self.proc = popen(ssh_argv(target, command, key, known_hosts), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def write(self, data: bytes) -> None:
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def readline(self) -> bytes:
        return self.proc.stdout.readline()

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(3)
        except Exception:  # noqa: BLE001
            try:
                self.proc.kill()
            except OSError:
                pass


def upstream_for(addr: str, key: str = "", known_hosts: str = "", command: str = "aether-world-relay"):
    """A function that opens one upstream to ``tcp:HOST:PORT`` or ``ssh:USER@HOST``."""
    kind, _, rest = addr.partition(":")
    if kind == "tcp":
        host, _, port = rest.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError("tcp address is tcp:HOST:PORT")
        return lambda: TcpUpstream(host, int(port))
    if kind == "ssh":
        ssh_argv(rest, command, key, known_hosts)  # checks the target and the command now, not at first use
        return lambda: SshUpstream(rest, command, key, known_hosts)
    raise ValueError("world address is tcp:HOST:PORT or ssh:USER@HOST")


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        gate = self.server.gate  # type: ignore[attr-defined]
        try:
            upstream = gate.open_upstream()
        except (OSError, ValueError):
            return  # no world: the window sees the connection end, and tries again later
        lock = threading.Lock()

        def answer(data: bytes) -> None:
            with lock:
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except OSError:
                    pass

        def down() -> None:
            try:
                while True:
                    line = upstream.readline()
                    if not line:
                        break
                    answer(line)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        threading.Thread(target=down, daemon=True).start()
        try:
            while True:
                line = self.rfile.readline(MAX_LINE + 1)
                if not line:
                    break
                if len(line) > MAX_LINE:
                    break
                up, here = screen(line)
                if here is not None:
                    gate.refused += 1
                    answer(here)
                else:
                    upstream.write(up)
        except (OSError, ValueError):
            pass
        finally:
            upstream.close()


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Gate:
    """Listens on the Mac's loopback; one upstream per window connection."""

    def __init__(self, opener, host: str = "127.0.0.1", port: int = 0, clock=None, retry_after: float = RETRY_AFTER):
        import time
        self.opener = opener
        self.clock = clock or time.monotonic
        self.retry_after = retry_after
        self.refused = 0
        self.opened = 0
        self._last_try = None
        self._lock = threading.Lock()
        self.server = _Server((host, port), _Handler)
        self.server.gate = self  # type: ignore[attr-defined]
        self.port = self.server.server_address[1]

    def open_upstream(self):
        """Open one upstream, but never more often than every ``retry_after`` seconds: the window retries
        every few seconds when the world is away, and each try through ssh is a login on the G16, whose sshd
        shuts a source out for a while after a burst of failed ones."""
        with self._lock:
            now = self.clock()
            if self._last_try is not None and now - self._last_try < self.retry_after:
                raise OSError("too soon after the last try")
            self._last_try = now
        upstream = self.opener()
        self.opened += 1
        return upstream

    def start(self) -> "Gate":
        threading.Thread(target=self.server.serve_forever, name="world-gate", daemon=True).start()
        return self

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
