"""M50: the world again, from its event log.

The world is exactly repeatable: its state at any moment follows from its definition, the moment it began
(``epoch``) and what she did and when. The log has all three (the ``start`` event carries the epoch, every
accepted action is logged with the exact time the rules were given), so a film needs no pictures from the
server: the Mac replays the rules up to each frame's moment and draws it there.

A camera's recording is the time it was on, with its pose: all of it is in the ``camera`` events.

M51: with her body in the engine's physics, where she is and when she arrives or falls is not the rules' to
say, so the log says it: each action carries where she stood (``body_at``), and ``arrive``, ``fall`` and a
blocked ``stop`` carry their exact time. Her pose, for drawing, is in its own files (``poses-*.jsonl``, ten a
second while she moves); a frame gets the latest pose before its moment.
"""

from __future__ import annotations

import bisect
import json
from pathlib import Path

from .rules import Rules


def load(paths) -> list[dict]:
    """Events from log files (or one folder of ``events-*.jsonl``), in order."""
    files: list[Path] = []
    for p in ([paths] if isinstance(paths, (str, Path)) else list(paths)):
        p = Path(p)
        files += sorted(p.glob("events-*.jsonl")) if p.is_dir() else [p]
    events = []
    for f in files:
        with open(f, encoding="utf-8") as lines:
            for line in lines:
                if line.strip():
                    events.append(json.loads(line))
    events.sort(key=lambda e: e["seq"])
    return events


def load_poses(paths) -> list[tuple[float, list]]:
    """Her poses from ``poses-*.jsonl`` files (or a folder of them), as ``(t, pose)`` in order."""
    files: list[Path] = []
    for p in ([paths] if isinstance(paths, (str, Path)) else list(paths)):
        p = Path(p)
        files += sorted(p.glob("poses-*.jsonl")) if p.is_dir() else ([p] if p.name.startswith("poses-") else [])
    out = []
    for f in files:
        with open(f, encoding="utf-8") as lines:
            for line in lines:
                if line.strip():
                    m = json.loads(line)
                    out.append((int(m["t_ms"]) / 1000.0, m["pose"]))
    out.sort(key=lambda x: x[0])
    return out


PHYSICAL = ("arrive", "fall", "stop")


class Replay:
    """Walks forward through one world's life. ``at(t)`` may only be asked for later and later moments."""

    def __init__(self, definition: dict, events: list[dict], poses: list | None = None):
        starts = [i for i, e in enumerate(events) if e["kind"] == "start" and "epoch_ms" in e["data"]]
        if not starts:
            raise ValueError("no start event with an epoch in this log (a log from before M50?)")
        epoch = events[starts[-1]]["data"]["epoch_ms"]
        first = next(i for i in starts if events[i]["data"]["epoch_ms"] == epoch)  # this world, across restarts
        self.events = events[first:]
        version = self.events[0]["data"].get("version")
        if version != definition["version"]:
            raise ValueError(f"the log is of world version {version}, the definition is {definition['version']}")
        self.definition = definition
        self.rules = Rules(definition, int(epoch) / 1000.0)
        self.rules.physical = self.events[0]["data"].get("body") == "ragdoll"
        self.begin = float(self.events[0]["t"])
        self.end = float(self.events[-1]["t"])
        # what happened, in order: her actions, and (physical) what the physics said
        self._acts = [(int(e["data"]["now_ms"]) / 1000.0, e["seq"], e["kind"], e["data"]) for e in self.events
                      if e["kind"] == "act" or (self.rules.physical and e["kind"] in PHYSICAL
                                                and "now_ms" in e["data"])]
        self._acts.sort(key=lambda a: (a[0], a[1]))
        self.poses = poses or []
        self._pose_times = [p[0] for p in self.poses]
        self._presence = [(float(e["t"]), e["kind"] == "enter") for e in self.events if e["kind"] in ("enter", "leave")]
        self._next = 0
        self._last = None

    def at(self, t: float) -> dict:
        """The world at real time ``t``, in the shape the server's ``state`` answer has."""
        if self._last is not None and t < self._last:
            raise ValueError("a replay only goes forward")
        self._last = t
        while self._next < len(self._acts) and self._acts[self._next][0] <= t:
            now, _, kind, data = self._acts[self._next]
            self.rules.tick(now)
            if kind == "act":
                if "body_at" in data:
                    self.rules.body["at"] = [float(x) for x in data["body_at"]]
                self.rules.act(now, dict(data["action"]))
            else:
                self.rules.body["at"] = [float(x) for x in data["at"]]
                {"arrive": self.rules.arrive, "fall": self.rules.fall, "stop": self.rules.halt}[kind](now)
            self._next += 1
        self.rules.tick(t)
        self.rules.drain()
        here = False
        for when, entered in self._presence:
            if when <= t:
                here = entered
        out = {"state": self.rules.state(), "time": self.rules.time(t), "weather": self.rules.weather(t),
               "agent": "aether" if here else None, "t": t}
        i = bisect.bisect_right(self._pose_times, t) - 1
        if i >= 0:
            out["pose"] = self.poses[i][1]
            pelvis = self.poses[i][1][0]
            out["state"]["body"]["at"] = [pelvis[0], pelvis[2]]
        return out

    def recordings(self, monitor: bool = False) -> list[dict]:
        """When each of her cameras was on, with its pose. The monitor's (the whole log) only when asked for:
        it is the user's own view and not for showing to others."""
        out = []
        open_: dict[str, dict] = {}
        for e in self.events:
            if e["kind"] != "camera":
                continue
            d, cid = e["data"], e["data"]["camera"]
            if cid in open_ and d["change"] in ("off", "take"):
                rec = open_.pop(cid)
                rec["end"] = float(e["t"])
                out.append(rec)
            elif cid not in open_ and d["change"] in ("place", "on"):
                open_[cid] = {"camera": cid, "start": float(e["t"]), "end": None, "hers": True,
                              "pose": {k: d[k] for k in ("at", "height", "yaw", "pitch")}}
        for rec in open_.values():
            rec["end"] = self.end  # still on when the log ends
            out.append(rec)
        if monitor:
            m = self.definition["monitor"]
            out.append({"camera": "monitor", "start": self.begin, "end": self.end, "hers": False,
                        "pose": {k: m[k] for k in ("at", "height", "yaw", "pitch")}})
        out.sort(key=lambda r: (r["start"], r["camera"]))
        return out


def frames(definition: dict, events: list[dict], recording: dict, per_second: float = 2.0, limit: int = 2000,
           poses: list | None = None):
    """One frame per ``1 / per_second`` world seconds of a recording: the world's state and the camera's pose."""
    replay = Replay(definition, events, poses)
    step = 1.0 / (per_second * float(definition["time_scale"]))
    t, n = recording["start"], 0
    while t <= recording["end"] and n < limit:
        frame = replay.at(t)
        frame["camera"] = dict(recording["pose"], id=recording["camera"])
        yield frame
        t, n = t + step, n + 1
