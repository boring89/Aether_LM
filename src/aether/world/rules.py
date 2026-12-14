"""The world's rules in Python (M45): the reference the Godot server (``godot/world/world.gd``) follows.

Both read the same ``godot/world/world.json``. ``fake.FakeWorld`` runs these rules, so the bridge, the component
and the drive can be tested without Godot; ``scripts/world_smoke.py`` runs the same visit against either.

Coordinates: x is east, z is south (north is -z, Godot's forward), in metres. Time: the world's clock is
``start_hour`` on day 1 at the first start, then runs ``time_scale`` times faster than real time, from the
epoch kept in the state, so it has kept running while the server was down.
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

from .protocol import ProtocolError

DEFINITION = Path(__file__).resolve().parents[3] / "godot" / "world" / "world.json"
DAY = 86400.0
COMPASS = ("north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west")
NEAR_MAX = 12  # objects in an observation
OFFER_NEAR = 6  # of each kind of action on the menu
OFFER_FAR = 4


def load_definition(path: Path | None = None) -> dict:
    return json.loads(Path(path or DEFINITION).read_text("utf-8"))


def phase(hour: float) -> str:
    if hour < 5 or hour >= 20:
        return "night"
    if hour < 7:
        return "dawn"
    if hour < 18:
        return "day"
    return "dusk"


def weather_spell(world_seconds: float, hours: float) -> int:
    return int(world_seconds // (hours * 3600))


def weather_kind(spell: int, seed: int, kinds: list[str]) -> str:
    x = (spell + seed * 7919) & 0xFFFFFFFF  # an integer mix that GDScript's 64-bit ints do the same way
    for _ in range(2):
        x ^= x >> 16
        x = (x * 0x45D9F3B) & 0xFFFFFFFF
    x ^= x >> 16
    return kinds[x % len(kinds)]


def sun(hour: float) -> float:
    return math.sin(math.pi * (hour - 6.0) / 12.0)


def light(hour: float, kind: str) -> float:
    level = math.sqrt(max(0.0, sun(hour)))  # the sky is bright well before the sun is high
    level *= {"cloudy": 0.8, "rain": 0.6, "fog": 0.7}.get(kind, 1.0)
    return round(max(0.05, level), 2)


def temperature(hour: float, kind: str) -> int:
    t = 15.0 + 6.0 * math.sin(math.pi * (hour - 9.0) / 12.0)
    t -= {"rain": 3.0, "windy": 1.0, "fog": 1.0}.get(kind, 0.0)
    return int(round(t))


def clock_text(world_seconds: float) -> str:
    s = int(world_seconds % DAY)
    return f"{s // 3600:02d}:{(s // 60) % 60:02d}"


def direction(dx: float, dz: float) -> str:
    if math.hypot(dx, dz) < 0.5:
        return "here"
    # 0 = north (-z), clockwise
    angle = math.degrees(math.atan2(dx, -dz)) % 360.0
    return COMPASS[int((angle + 22.5) // 45) % 8]


def r2(x: float) -> float:
    return round(x, 2)


class Rules:
    """The world's state and what may happen in it. ``now`` is real unix time, passed in by the caller."""

    def __init__(self, definition: dict, now: float, state: dict | None = None):
        self.d = definition
        self.out: list[dict] = []  # events waiting for the server to number and log
        if state:
            self.epoch = float(state["epoch"])
            self.start_world = float(state["start_world"])
            self.objects = copy.deepcopy(state["objects"])
            self.body = copy.deepcopy(state["body"])
        else:
            self.epoch = float(now)
            self.start_world = float(definition.get("start_hour", 6)) * 3600.0
            self.objects = {}
            for o in definition["objects"]:
                obj = {"id": o["id"], "kind": o["kind"], "name": o["name"], "desc": o.get("desc", ""),
                       "portable": bool(o.get("portable")), "container": bool(o.get("container")),
                       "surface": bool(o.get("surface")), "capacity": int(o.get("capacity", 0)),
                       "at": [float(o["at"][0]), float(o["at"][1])] if "at" in o else None,
                       "in": o.get("in"), "held": False}
                self.objects[obj["id"]] = obj
            self.body = {"at": [float(definition["spawn"][0]), float(definition["spawn"][1])], "holding": None,
                         "facing": "north", "walk": None}
        self.places = {p["id"]: p for p in definition["places"]}
        self.last_phase = None
        self.last_spell = None
        self.last_hour = None

    # ------------------------------------------------------------------ state

    def state(self) -> dict:
        return {"epoch": self.epoch, "start_world": self.start_world, "objects": copy.deepcopy(self.objects),
                "body": copy.deepcopy(self.body)}

    def emit(self, event: str, text: str = "", /, **data) -> None:
        self.out.append({"kind": event, "text": text, "data": data})

    def drain(self) -> list[dict]:
        out, self.out = self.out, []
        return out

    # ------------------------------------------------------------------ time and weather

    def world_seconds(self, now: float) -> float:
        return self.start_world + max(0.0, now - self.epoch) * float(self.d["time_scale"])

    def hour(self, now: float) -> float:
        return (self.world_seconds(now) % DAY) / 3600.0

    def weather(self, now: float) -> dict:
        ws = self.world_seconds(now)
        hours = float(self.d["weather_hours"])
        spell = weather_spell(ws, hours)
        kind = weather_kind(spell, int(self.d["seed"]), self.d["weather_kinds"])
        h = self.hour(now)
        return {"kind": kind, "temp_c": temperature(h, kind), "since": clock_text(spell * hours * 3600)}

    def time(self, now: float) -> dict:
        ws = self.world_seconds(now)
        h = self.hour(now)
        kind = self.weather(now)["kind"]
        return {"day": int(ws // DAY) + 1, "clock": clock_text(ws), "phase": phase(h), "light": light(h, kind),
                "world_seconds": int(ws), "scale": self.d["time_scale"]}

    def sight(self, now: float) -> float:
        t = self.time(now)
        far = float(self.d["sight_night"]) + (float(self.d["sight_day"]) - float(self.d["sight_night"])) * t["light"]
        if self.weather(now)["kind"] == "fog":
            far *= 0.5
        return round(far, 1)

    # ------------------------------------------------------------------ the passing of time

    def tick(self, now: float) -> None:
        """Move the body, and note the hour, the phase of the day and the weather turning."""
        self._walk(now)
        ws = self.world_seconds(now)
        hour = int(ws // 3600)
        p = phase(self.hour(now))
        spell = weather_spell(ws, float(self.d["weather_hours"]))
        if self.last_hour is not None and hour != self.last_hour:
            self.emit("hour", "", day=int(ws // DAY) + 1, clock=clock_text(ws))
        if self.last_phase is not None and p != self.last_phase:
            self.emit("phase", {"dawn": "dawn is breaking", "day": "it is full day now", "dusk": "dusk is falling",
                                "night": "night has come"}[p], phase=p, clock=clock_text(ws))
        if self.last_spell is not None and spell != self.last_spell:
            w = self.weather(now)
            self.emit("weather", f"the weather turned: {w['kind']}", **w)
        self.last_hour, self.last_phase, self.last_spell = hour, p, spell

    def _walk(self, now: float) -> None:
        walk = self.body["walk"]
        if not walk:
            return
        fx, fz = walk["from"]
        tx, tz = walk["to"]
        dist = math.hypot(tx - fx, tz - fz)
        done = float(self.d["walk_speed"]) * max(0.0, now - walk["start"])
        if done >= dist:
            self.body["at"] = [tx, tz]
            self.body["walk"] = None
            self.emit("arrive", f"you arrived at {walk['name']}", target=walk["target"], at=[r2(tx), r2(tz)])
            return
        k = done / dist if dist else 1.0
        self.body["at"] = [fx + (tx - fx) * k, fz + (tz - fz) * k]

    # ------------------------------------------------------------------ where things are

    def where(self, obj: dict) -> list[float]:
        if obj["held"]:
            return list(self.body["at"])
        if obj["in"]:
            return self.where(self.objects[obj["in"]])
        return list(obj["at"])

    def distance(self, at: list[float]) -> float:
        bx, bz = self.body["at"]
        return math.hypot(at[0] - bx, at[1] - bz)

    def place_of(self, at: list[float]) -> dict:
        return min(self.places.values(), key=lambda p: (math.hypot(p["at"][0] - at[0], p["at"][1] - at[1]), p["id"]))

    def contents(self, oid: str) -> list[str]:
        return sorted(o["id"] for o in self.objects.values() if o["in"] == oid and not o["held"])

    def visible(self, now: float) -> list[dict]:
        far = self.sight(now)
        seen = []
        for o in self.objects.values():
            if o["held"]:
                continue
            d = self.distance(self.where(o))
            if d <= far:
                seen.append((round(d, 1), o["id"], o))
        seen.sort(key=lambda x: (x[0], x[1]))
        return [o for _, _, o in seen]

    def _describe(self, o: dict) -> dict:
        at = self.where(o)
        bx, bz = self.body["at"]
        d = self.distance(at)
        entry = {"id": o["id"], "name": o["name"], "kind": o["kind"], "distance": round(d, 1),
                 "direction": direction(at[0] - bx, at[1] - bz), "reach": d <= float(self.d["reach"])}
        if o["in"]:
            entry["in"] = o["in"]
        if o["container"] or o["surface"]:
            entry["holds"] = self.contents(o["id"])
        return entry

    # ------------------------------------------------------------------ what she perceives

    def observe(self, now: float, recent: list[str] | None = None) -> dict:
        b = self.body
        here = self.place_of(b["at"])
        holding = self.objects[b["holding"]] if b["holding"] else None
        near = [self._describe(o) for o in self.visible(now)[:NEAR_MAX]]
        places = []
        for p in sorted(self.places.values(), key=lambda p: p["id"]):
            d = self.distance(p["at"])
            places.append({"id": p["id"], "name": p["name"], "distance": round(d, 1),
                           "direction": direction(p["at"][0] - b["at"][0], p["at"][1] - b["at"][1])})
        doing = None
        if b["walk"]:
            doing = f"walking to {b['walk']['name']}"
        return {"time": self.time(now), "weather": self.weather(now),
                "self": {"at": [r2(b["at"][0]), r2(b["at"][1])], "place": here["name"], "place_id": here["id"],
                         "facing": b["facing"], "doing": doing,
                         "holding": {"id": holding["id"], "name": holding["name"]} if holding else None},
                "sight": self.sight(now), "near": near, "places": places,
                "actions": self.actions(now), "recent": list(recent or [])[-10:]}

    def actions(self, now: float) -> list[dict]:
        """What is offered now, the nearest first and never a long list (the model picks by number). Anything
        else the rules allow still works when asked for by id; this is only the menu."""
        b = self.body
        out = [{"action": "look_around", "says": "look around"}]
        if b["walk"]:
            out.append({"action": "stop", "says": f"stop walking to {b['walk']['name']}"})
            return out
        reach = float(self.d["reach"])
        seen = self.visible(now)
        close = [o for o in seen if self.distance(self.where(o)) <= reach]
        far = [o for o in seen if self.distance(self.where(o)) > reach]
        if b["holding"]:
            held = self.objects[b["holding"]]
            out.append({"action": "place", "target": held["id"], "where": "here",
                        "says": f"put {held['name']} down here"})
            for o in close:
                if (o["container"] or o["surface"]) and o["id"] != held["id"] and \
                        len(self.contents(o["id"])) < o["capacity"]:
                    word = "in" if o["container"] else "on"
                    out.append({"action": "place", "target": held["id"], "where": o["id"],
                                "says": f"put {held['name']} {word} {o['name']}"})
            out.append({"action": "look_at", "target": held["id"],
                        "says": f"look closely at {held['name']} in your hand"})
        else:
            for o in close[:OFFER_NEAR]:
                if o["portable"]:
                    out.append({"action": "pick_up", "target": o["id"], "says": f"pick up {o['name']}"})
        for o in close[:OFFER_NEAR]:
            out.append({"action": "look_at", "target": o["id"], "says": f"look closely at {o['name']}"})
        for o in [o for o in far if not o["in"]][:OFFER_NEAR]:
            d = self.distance(self.where(o))
            out.append({"action": "go_to", "target": o["id"], "says": f"walk to {o['name']} ({d:.0f} m)"})
        for p in sorted(self.places.values(), key=lambda p: (self.distance(p["at"]), p["id"])):
            d = self.distance(p["at"])
            if d > 1.5:
                out.append({"action": "go_to", "target": p["id"], "says": f"walk to {p['name']} ({d:.0f} m)"})
        for o in far[:OFFER_FAR]:
            out.append({"action": "look_at", "target": o["id"], "says": f"look closely at {o['name']}"})
        return out

    # ------------------------------------------------------------------ what she may do

    def act(self, now: float, request: dict) -> dict:
        """One action; ``ProtocolError`` when it cannot be done. Answers ``{done, text, ...}``."""
        self._walk(now)
        action = request["action"]
        target, where = request.get("target"), request.get("where")
        b = self.body
        if action == "look_around":
            return {"done": True, "text": "you look around"}
        if action == "stop":
            if not b["walk"]:
                return {"done": True, "text": "you are standing still"}
            name = b["walk"]["name"]
            b["walk"] = None
            self.emit("stop", f"you stopped on the way to {name}", at=[r2(b["at"][0]), r2(b["at"][1])])
            return {"done": True, "text": f"you stop on the way to {name}"}
        if b["walk"]:
            raise ProtocolError("WALKING", f"walking to {b['walk']['name']}; stop first or wait")
        if action == "go_to":
            return self._go_to(now, target)
        if action == "look_at":
            return self._look_at(now, target)
        if action == "pick_up":
            return self._pick_up(now, target)
        if action == "place":
            return self._place(now, target, where)
        raise ProtocolError("UNKNOWN_ACTION", action)

    def _object(self, oid: str | None) -> dict:
        if not oid or oid not in self.objects:
            raise ProtocolError("NO_TARGET", f"no such thing: {oid}")
        return self.objects[oid]

    def _seen(self, now: float, o: dict) -> None:
        if not o["held"] and o["id"] not in {v["id"] for v in self.visible(now)}:
            raise ProtocolError("NOT_VISIBLE", f"you cannot see {o['name']} from here")

    def _go_to(self, now: float, target: str | None) -> dict:
        b = self.body
        if target in self.places:
            p = self.places[target]
            to, name = [float(p["at"][0]), float(p["at"][1])], p["name"]
        else:
            o = self._object(target)
            if o["held"]:
                raise ProtocolError("ALREADY_THERE", "you are holding it")
            self._seen(now, o)
            at = self.where(o)
            dx, dz = b["at"][0] - at[0], b["at"][1] - at[1]
            d = math.hypot(dx, dz)
            stand = 1.0  # stop within reach, on this side of it
            to = list(at) if d < 1e-6 else [at[0] + dx / d * stand, at[1] + dz / d * stand]
            name = o["name"]
        dist = self.distance(to)
        if dist < 0.3:
            raise ProtocolError("ALREADY_THERE", f"you are already at {name}")
        b["facing"] = direction(to[0] - b["at"][0], to[1] - b["at"][1])
        b["walk"] = {"from": list(b["at"]), "to": to, "start": now, "target": target, "name": name}
        seconds = dist / float(self.d["walk_speed"])
        self.emit("move", f"you set off towards {name}", target=target, frm=[r2(b["at"][0]), r2(b["at"][1])],
                  to=[r2(to[0]), r2(to[1])], speed=self.d["walk_speed"])
        return {"done": False, "text": f"you walk towards {name}, about {seconds:.0f} s", "seconds": round(seconds, 1)}

    def _look_at(self, now: float, target: str | None) -> dict:
        o = self._object(target)
        self._seen(now, o)
        at = self.where(o)
        b = self.body
        if not o["held"]:
            b["facing"] = direction(at[0] - b["at"][0], at[1] - b["at"][1]) if self.distance(at) >= 0.5 else b["facing"]
        detail = self._describe(o)
        detail["desc"] = o["desc"]
        if self.time(now)["light"] < 0.2 and not o["held"] and self.distance(at) > 2.0:
            detail["desc"] = "too dark to make out more than its shape"
        if o["held"]:
            detail["held"] = True
        if o["container"] or o["surface"]:
            detail["holds"] = [self.objects[i]["name"] for i in self.contents(o["id"])]
        self.emit("look_at", "", target=o["id"])
        return {"done": True, "text": f"{o['name']}: {detail['desc']}", "detail": detail}

    def _pick_up(self, now: float, target: str | None) -> dict:
        o = self._object(target)
        b = self.body
        if o["held"]:
            raise ProtocolError("ALREADY_THERE", "you are already holding it")
        self._seen(now, o)
        if not o["portable"]:
            raise ProtocolError("NOT_PORTABLE", f"{o['name']} cannot be carried")
        if b["holding"]:
            raise ProtocolError("HANDS_FULL", f"you are holding {self.objects[b['holding']]['name']}")
        if self.distance(self.where(o)) > float(self.d["reach"]):
            raise ProtocolError("TOO_FAR", f"{o['name']} is out of reach")
        was = o["in"]
        o["held"], o["in"], o["at"] = True, None, None
        b["holding"] = o["id"]
        self.emit("pick_up", f"you picked up {o['name']}", target=o["id"], frm=was)
        return {"done": True, "text": f"you pick up {o['name']}"}

    def _place(self, now: float, target: str | None, where: str | None) -> dict:
        b = self.body
        if not b["holding"]:
            raise ProtocolError("NOT_HOLDING", "your hands are empty")
        held = self.objects[b["holding"]]
        if target and target != held["id"]:
            raise ProtocolError("NOT_HOLDING", f"you are holding {held['name']}, not that")
        where = where or "here"
        if where == "here":
            ahead = {"north": (0, -0.5), "north-east": (0.35, -0.35), "east": (0.5, 0), "south-east": (0.35, 0.35),
                     "south": (0, 0.5), "south-west": (-0.35, 0.35), "west": (-0.5, 0), "north-west": (-0.35, -0.35)}
            dx, dz = ahead.get(b["facing"], (0, 0))
            held["at"] = [b["at"][0] + dx, b["at"][1] + dz]
            held["in"], held["held"], b["holding"] = None, False, None
            self.emit("place", f"you put {held['name']} down", target=held["id"], where="here",
                      at=[r2(held["at"][0]), r2(held["at"][1])])
            return {"done": True, "text": f"you put {held['name']} down"}
        box = self._object(where)
        if box["id"] == held["id"]:
            raise ProtocolError("NOT_ALLOWED", "it cannot go into itself")
        if not (box["container"] or box["surface"]):
            raise ProtocolError("NOT_A_CONTAINER", f"nothing can be put on or in {box['name']}")
        self._seen(now, box)
        if self.distance(self.where(box)) > float(self.d["reach"]):
            raise ProtocolError("TOO_FAR", f"{box['name']} is out of reach")
        if len(self.contents(box["id"])) >= box["capacity"]:
            raise ProtocolError("FULL", f"{box['name']} has no room")
        held["in"], held["at"], held["held"], b["holding"] = box["id"], None, False, None
        word = "in" if box["container"] else "on"
        self.emit("place", f"you put {held['name']} {word} {box['name']}", target=held["id"], where=box["id"])
        return {"done": True, "text": f"you put {held['name']} {word} {box['name']}"}
