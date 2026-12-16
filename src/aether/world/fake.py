"""A world server in Python (M45), for tests: the same protocol and rules as the Godot one.

``FakeWorld`` is the world (rules, event log, saved state); ``FakeSession`` is one connection's view of it, and
can be used in-process as a bridge transport; ``serve`` puts it behind a real TCP socket.
"""

from __future__ import annotations

import json
import socket
import socketserver
import threading
import time
from pathlib import Path
from typing import Callable

from .protocol import MAX_LINE, MAX_WAIT, OPS, PROTOCOL, ROLES, ProtocolError, check_act, decode, encode
from .rules import DAY, Rules, clock_text, load_definition

SERVER = "fake-world/6"


class FakeWorld:
    def __init__(self, definition: dict | None = None, data_dir: Path | None = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        self.definition = definition or load_definition()
        self.data_dir = Path(data_dir) if data_dir else None
        self.clock, self.sleep = clock, sleep
        self.lock = threading.RLock()
        self.events: list[dict] = []
        self.seq = 0
        self.agent = None
        self.subscribers: list[Callable[[dict], None]] = []
        state = None
        if self.data_dir:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            path = self.data_dir / "state.json"
            if path.exists():
                state = json.loads(path.read_text("utf-8"))
                if int(state.get("version", 0)) != int(self.definition["version"]):
                    path.replace(self.data_dir / "state.old.json")  # another world's state: start anew
                    state = None
                else:
                    self.seq = int(state.get("seq", 0))
        # Times the rules are given are whole milliseconds, so the log can say them exactly (M50).
        now = int(clock() * 1000.0) / 1000.0
        if state:
            state["epoch"] = round(float(state["epoch"]) * 1000.0) / 1000.0
        self.rules = Rules(self.definition, now, state)
        away = now - float(state["saved"]) if state else None
        self.rules.tick(now)  # what grew or fell while the server was down is logged after "start"
        self._event("start", "the world server started" if state is None else
                    f"the world server came back; {away:.0f} s passed meanwhile", server=SERVER,
                    epoch_ms=round(self.rules.epoch * 1000.0), version=int(self.definition["version"]),
                    away=None if away is None else round(away, 1))
        self.flush()
        self.save()

    # ------------------------------------------------------------------ events and state

    def _event(self, event: str, text: str = "", actor: str = "world", /, **data) -> dict:
        now = self.clock()
        ws = self.rules.world_seconds(now)
        self.seq += 1
        event = {"seq": self.seq, "t": round(now, 3), "day": int(ws // DAY) + 1, "clock": clock_text(ws),
                 "kind": event, "actor": actor, "text": text, "data": data}
        self.events.append(event)
        if self.data_dir:
            day = time.strftime("%Y%m%d", time.gmtime(now))
            with open(self.data_dir / f"events-{day}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        for push in list(self.subscribers):
            try:
                push(event)
            except Exception:  # noqa: BLE001 - a spectator that went away
                self.subscribers.remove(push)
        return event

    BODY = ("move", "arrive", "stop", "pick_up", "place", "look_at", "break", "make", "plant", "fill", "water",
            "throw", "balance", "practise", "controller", "camera", "posture", "fall", "mirror", "look", "see")

    def flush(self) -> None:
        for e in self.rules.drain():
            self._event(e["kind"], e["text"], "aether" if e["kind"] in self.BODY else "world", **e["data"])

    def tick(self) -> None:
        with self.lock:
            self.rules.tick(self.clock())
            self.flush()

    def save(self) -> None:
        if not self.data_dir:
            return
        state = self.rules.state()
        state.update(saved=self.clock(), seq=self.seq, version=self.definition["version"])
        tmp = self.data_dir / "state.json.tmp"
        tmp.write_text(json.dumps(state), "utf-8")
        tmp.replace(self.data_dir / "state.json")

    def recent(self, n: int = 8) -> list[str]:
        return [f"{e['clock']} {e['text']}" for e in self.events if e["text"] and e["kind"] != "start"][-n:]

    def session(self) -> "FakeSession":
        return FakeSession(self)

    def close(self) -> None:
        with self.lock:
            self._event("shutdown", "the world server stopped")
            self.save()


class FakeSession:
    """One connection. ``request(message) -> reply`` makes it a bridge transport as it is."""

    def __init__(self, world: FakeWorld):
        self.world = world
        self.role = None
        self.name = ""
        self.push: Callable[[dict], None] | None = None

    def request(self, message: dict, timeout: float | None = None) -> dict:
        rid = message.get("id")
        try:
            reply = self._handle(message)
            reply.update(id=rid, ok=True)
        except ProtocolError as exc:
            reply = {"id": rid, "ok": False, "error": exc.code, "message": exc.message}
        return json.loads(encode(reply))  # what would cross the wire

    def close(self) -> None:
        w = self.world
        with w.lock:
            if self.push in w.subscribers:
                w.subscribers.remove(self.push)
            if w.agent is self:
                w.agent = None
                w.tick()
                w._event("leave", f"{self.name} left the world", "aether")
                w.save()
            self.role = None

    def _handle(self, m: dict) -> dict:
        w = self.world
        op = m.get("op")
        if op not in OPS:
            raise ProtocolError("UNKNOWN_OP", str(op)[:40])
        if op == "hello":
            role = m.get("role")
            if role not in ROLES:
                raise ProtocolError("BAD_REQUEST", "role")
            with w.lock:
                if role == "agent":
                    if w.agent is not None and w.agent is not self:
                        raise ProtocolError("BUSY", "someone is already in the body")
                    w.agent = self
                    self.name = str(m.get("name") or "aether")[:40]
                    w.tick()
                    w._event("enter", f"{self.name} came into the world", "aether")
                self.role = role
            return {"server": SERVER, "protocol": PROTOCOL, "world": w.definition["name"],
                    "time_scale": w.definition["time_scale"]}
        if self.role is None:
            raise ProtocolError("NO_HELLO", "say hello first")
        if op == "bye":
            self.close()
            return {}
        if op == "state":
            with w.lock:
                w.tick()
                now = w.clock()
                return {"state": w.rules.state(), "time": w.rules.time(now), "weather": w.rules.weather(now),
                        "seq": w.seq, "agent": None if w.agent is None else w.agent.name}
        if op == "subscribe":
            if self.push is None:
                raise ProtocolError("NOT_ALLOWED", "no way to push here")
            with w.lock:
                if self.push not in w.subscribers:
                    w.subscribers.append(self.push)
            return {"seq": w.seq}
        if self.role != "agent":
            raise ProtocolError("NOT_ALLOWED", "spectators only watch")
        if op == "observe":
            return {"observation": self._observe()}
        if op == "act":
            request = check_act(m)
            with w.lock:
                w.tick()
                ms = int(w.clock() * 1000.0) + 1  # never before a tick that already happened
                now = ms / 1000.0
                try:
                    result = w.rules.act(now, request)
                except ProtocolError as exc:
                    w._event("refused", "", "aether", action=request, error=exc.code)
                    raise
                w.flush()
                w._event("act", "", "record", action=request, now_ms=ms)  # all a replay needs (M50)
                w.save()
            return {"result": result, "observation": self._observe()}
        # wait
        seconds = m.get("seconds", 5)
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not 0 <= seconds <= MAX_WAIT:
            raise ProtocolError("BAD_REQUEST", "seconds")
        end = w.clock() + seconds
        w.tick()
        was_walking = w.rules.body["walk"] is not None
        while w.clock() < end:
            if was_walking and w.rules.body["walk"] is None:
                break
            w.sleep(min(0.05 if w.sleep is time.sleep else 0.5, max(0.0, end - w.clock())))
            w.tick()
        with w.lock:
            w.save()
        return {"waited": round(seconds - max(0.0, end - w.clock()), 2), "observation": self._observe()}

    def _observe(self) -> dict:
        w = self.world
        with w.lock:
            w.tick()
            return w.rules.observe(w.clock(), w.recent())


# ---------------------------------------------------------------------- a real socket


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        world: FakeWorld = self.server.world  # type: ignore[attr-defined]
        session = world.session()
        wlock = threading.Lock()

        def send(message: dict) -> None:
            with wlock:
                self.wfile.write(encode(message))
                self.wfile.flush()

        session.push = lambda event: send({"event": event})
        try:
            while True:
                line = self.rfile.readline(MAX_LINE + 1)
                if not line:
                    break
                try:
                    message = decode(line)
                except ProtocolError as exc:
                    send({"id": None, "ok": False, "error": exc.code, "message": exc.message})
                    if len(line) > MAX_LINE:
                        break
                    continue
                send(session.request(message))
                if message.get("op") == "bye":
                    break
        except (OSError, ValueError):
            pass
        finally:
            session.close()


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(world: FakeWorld, host: str = "127.0.0.1", port: int = 0):
    """Start serving in a thread; returns ``(server, port)``. ``server.shutdown()`` stops it."""
    server = _Server((host, port), _Handler)
    server.world = world  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, name="fake-world", daemon=True).start()
    return server, server.server_address[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
