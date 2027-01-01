"""Aether's end of the world (M45): a small client over a local socket.

``WorldBridge`` speaks the protocol through a transport with ``request(message, timeout) -> reply`` and
``close()``. Three transports:

- ``TcpTransport``: a TCP socket (a world on this machine, or the tests' fake);
- ``SshTransport``: ``ssh user@g16`` running ``relay.py`` there, which pumps bytes to the world's loopback
  port. No new port on the LAN; the options follow ``vm/remote.py``'s (no forwarding, no agent, a pinned host);
- ``FakeSession`` (``fake.py``), in-process.

A bridge that loses its connection raises ``WorldAway``; the caller decides whether to come back later.
"""

from __future__ import annotations

import re
import socket
import subprocess
import threading

from .protocol import DEFAULT_PORT, MAX_REPLY, PROTOCOL, ProtocolError, decode, encode

TARGET = re.compile(r"^[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
COMMAND = re.compile(r"^[A-Za-z0-9_./-]{1,200}$")


class WorldAway(Exception):
    """The world cannot be reached (not running, the G16 is off, the connection dropped)."""


class WorldRefused(Exception):
    """The world answered no; ``code`` is one of ``protocol.ERRORS``."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code, self.message = code, message


class TcpTransport:
    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT, connect_timeout: float = 5.0):
        try:
            self.sock = socket.create_connection((host, port), timeout=connect_timeout)
        except OSError as exc:
            raise WorldAway(f"no world at {host}:{port}: {exc}") from exc
        self.file = self.sock.makefile("rb")

    def request(self, message: dict, timeout: float | None = 15.0) -> dict:
        try:
            self.sock.settimeout(timeout)
            self.sock.sendall(encode(message))
            while True:
                line = self.file.readline(MAX_REPLY + 1)
                if not line:
                    raise WorldAway("the world closed the connection")
                reply = decode(line, MAX_REPLY)
                if "event" in reply and "id" not in reply:
                    continue  # a pushed event; the agent does not subscribe, but be tolerant
                return reply
        except (OSError, ProtocolError) as exc:
            raise WorldAway(str(exc)) from exc

    def close(self) -> None:
        for closing in (self.file.close, self.sock.close):
            try:
                closing()
            except OSError:
                pass


def ssh_argv(target: str, command: str, key: str = "", known_hosts: str = "") -> list[str]:
    """The fixed ssh command line. Nothing in it comes from the model."""
    if not TARGET.match(target):
        raise ValueError("bad ssh target")
    if not COMMAND.match(command):
        raise ValueError("bad relay command")
    argv = ["ssh", "-F", "/dev/null", "-T", "-x", "-a",
            "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no",
            "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=6", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2"]
    if key:
        argv += ["-i", key, "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none"]
    if known_hosts:
        argv += ["-o", f"UserKnownHostsFile={known_hosts}", "-o", "GlobalKnownHostsFile=/dev/null"]
    return argv + [target, command]


class SshTransport:
    def __init__(self, target: str, command: str = "aether-world-relay", key: str = "", known_hosts: str = "",
                 popen=subprocess.Popen):
        argv = ssh_argv(target, command, key, known_hosts)
        try:
            self.proc = popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise WorldAway(f"ssh could not start: {exc}") from exc
        self._reply: list = []

    def request(self, message: dict, timeout: float | None = 15.0) -> dict:
        box: list = []

        def talk():
            try:
                self.proc.stdin.write(encode(message))
                self.proc.stdin.flush()
                while True:
                    line = self.proc.stdout.readline(MAX_REPLY + 1)
                    if not line:
                        box.append(WorldAway("the connection to the world ended"))
                        return
                    reply = decode(line, MAX_REPLY)
                    if "event" in reply and "id" not in reply:
                        continue
                    box.append(reply)
                    return
            except (OSError, ValueError, ProtocolError) as exc:
                box.append(WorldAway(str(exc)))

        thread = threading.Thread(target=talk, daemon=True)
        thread.start()
        thread.join(timeout)
        if not box:
            self.close()  # unblocks the reader
            raise WorldAway("the world did not answer in time")
        if isinstance(box[0], Exception):
            raise box[0]
        return box[0]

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


def connect(addr: str, key: str = "", known_hosts: str = "", command: str = "aether-world-relay"):
    """A transport for ``tcp:HOST:PORT`` or ``ssh:USER@HOST``."""
    kind, _, rest = addr.partition(":")
    if kind == "tcp":
        host, _, port = rest.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError("tcp address is tcp:HOST:PORT")
        return TcpTransport(host, int(port))
    if kind == "ssh":
        return SshTransport(rest, command, key, known_hosts)
    raise ValueError("world address is tcp:HOST:PORT or ssh:USER@HOST")


class WorldBridge:
    def __init__(self, transport, name: str = "aether"):
        self.transport = transport
        self.name = name
        self.seq = 0
        self.info: dict = {}
        self._lock = threading.Lock()

    def _call(self, op: str, timeout: float | None = 15.0, **params) -> dict:
        with self._lock:
            self.seq += 1
            message = {"id": self.seq, "op": op, **params}
            reply = self.transport.request(message, timeout)
            if not isinstance(reply, dict) or reply.get("id") != self.seq:
                raise WorldAway("the world's answer does not match the question")
        if not reply.get("ok"):
            raise WorldRefused(str(reply.get("error") or "ERROR"), str(reply.get("message") or ""))
        return reply

    def hello(self, role: str = "agent") -> dict:
        self.info = self._call("hello", role=role, name=self.name)
        if self.info.get("protocol") != PROTOCOL:
            raise WorldAway(f"the world speaks protocol {self.info.get('protocol')}, not {PROTOCOL}")
        return self.info

    def observe(self) -> dict:
        return self._call("observe")["observation"]

    def act(self, action: str, target: str | None = None, where: str | None = None, text: str | None = None,
            numbers: dict | None = None) -> dict:
        params = {"action": action}
        if numbers:  # a controller's numbers, for "set" (M43 S7: her walking controller)
            params["params"] = numbers
        if target:
            params["target"] = target
        if where:
            params["where"] = where
        if text is not None:  # her own words, for a name or pronouns (M52)
            params["text"] = text
        reply = self._call("act", **params)
        return {"result": reply["result"], "observation": reply["observation"]}

    def wait(self, seconds: float = 5.0) -> dict:
        reply = self._call("wait", timeout=seconds + 15.0, seconds=seconds)
        return {"waited": reply.get("waited"), "observation": reply["observation"]}

    def state(self) -> dict:
        return self._call("state")

    def close(self) -> None:
        try:
            self._call("bye", timeout=3.0)
        except (WorldAway, WorldRefused):
            pass
        self.transport.close()
