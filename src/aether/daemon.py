"""Aether as a long-running process (M18).

``python -m aether.daemon run`` starts Aether with no terminal attached, the
way launchd keeps it alive (see ``scripts/com.aether.daemon.plist``). It is
controlled through a UNIX socket that only this user can open
(``<data>/aether.sock``, mode 0600), with one JSON request per connection:

    python -m aether.daemon status
    python -m aether.daemon say "what is on my todo list?"
    python -m aether.daemon inbox            # replies and notices since last asked
    python -m aether.daemon peek             # the same, without taking them
    python -m aether.daemon visit WHO TEXT   # someone else talks with Aether; prints its answer
    python -m aether.daemon approvals        # HIGH-risk requests waiting for you
    python -m aether.daemon approve 3 yes
    python -m aether.daemon stop
    python -m aether.daemon plist > ~/Library/LaunchAgents/com.aether.daemon.plist   # you install it

The launchd agent is not installed for you: printing it is all this does.

SIGTERM (launchd stopping it) stops Aether cleanly: the life log records
that it slept, and the stores are closed.
"""

from __future__ import annotations

import json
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
            elif reply is not None:
                self.inbox.append({"time": time.time(), "text": reply})
                self._save_inbox()
            drives = self.app.drives
            if drives is not None:  # M22: notes Aether left for when the user is back
                for note in [n for n in drives.notes if n["time"] > self._notes_seen]:
                    self.inbox.append({"time": note["time"], "text": note["text"], "from": "Drives"})
                    self._save_inbox()
                    self._notes_seen = note["time"]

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
                    "goals": [g["text"] for g in self.app.drives.open_goals()] if self.app.drives is not None else []}
        if op == "say":
            result = self.app.ui.say(str(request.get("text", "")))
            return {"accepted": result.ok, "note": "the reply will be in the inbox"}
        if op == "inbox":
            items = list(self.inbox)
            if not request.get("peek"):  # peek: read without taking (a visitor must not take the user's letters)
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


def run() -> int:
    from aether.app.application import Application
    from aether.habitat import sandbox_available
    from aether.infrastructure.logging import configure
    import logging

    configure(logging.WARNING)
    habitat = settings.HABITAT and sandbox_available()
    app = Application(autonomy=True, habitat=habitat, network=settings.NETWORK, body=settings.BODY,
                      selfmod=settings.SELFMOD, rehearse=settings.REHEARSE, workshop=settings.WORKSHOP)
    daemon = Daemon(app)
    signal.signal(signal.SIGTERM, daemon.stop)
    signal.signal(signal.SIGINT, daemon.stop)
    PIDFILE.write_text(str(os.getpid()))
    app.start()
    try:
        daemon.serve()
    finally:
        app.stop()
        PIDFILE.unlink(missing_ok=True)
    return 0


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


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "run":
        return run()
    if argv[0] == "plist":
        print(PLIST.format(python=sys.executable, src=settings.PROJECT_ROOT / "src", root=settings.PROJECT_ROOT,
                           log=settings.DATA_DIR / "daemon.log"))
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
