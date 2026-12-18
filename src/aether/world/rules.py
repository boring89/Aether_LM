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
from . import body as B

DEFINITION = Path(__file__).resolve().parents[3] / "godot" / "world" / "world.json"
DAY = 86400.0
COMPASS = ("north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west")
AHEAD = {"north": (0.0, -0.5), "north-east": (0.35, -0.35), "east": (0.5, 0.0), "south-east": (0.35, 0.35),
         "south": (0.0, 0.5), "south-west": (-0.35, 0.35), "west": (-0.5, 0.0), "north-west": (-0.35, -0.35)}
NEAR_MAX = 12  # objects in an observation
FIRST_MADE = 100  # ids of things that come into being: seed-100, plant-101, ...
OFFER_NEAR = 6  # of each kind of action on the menu
OFFER_FAR = 4


def load_definition(path: Path | None = None) -> dict:
    return json.loads(Path(path or DEFINITION).read_text("utf-8"))


def phase(hour: float, rise: float = 6.0, sunset: float = 18.0) -> str:
    if hour < rise - 1 or hour >= sunset + 2:
        return "night"
    if hour < rise + 1:
        return "dawn"
    if hour < sunset:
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


def sun(hour: float, rise: float = 6.0, sunset: float = 18.0) -> float:
    return math.sin(math.pi * (hour - rise) / (sunset - rise))


def light(hour: float, kind: str, rise: float = 6.0, sunset: float = 18.0) -> float:
    level = 0.0
    if rise < hour < sunset:
        level = math.sqrt(max(0.0, sun(hour, rise, sunset)))  # the sky is bright well before the sun is high
    level *= {"cloudy": 0.8, "rain": 0.6, "fog": 0.7, "snow": 0.7}.get(kind, 1.0)
    return round(max(0.05, level), 2)


def temperature(hour: float, kind: str, offset: float = 0.0) -> int:
    t = 15.0 + offset + 6.0 * math.sin(math.pi * (hour - 9.0) / 12.0)
    t -= {"rain": 3.0, "windy": 1.0, "fog": 1.0, "snow": 2.0}.get(kind, 0.0)
    return int(math.floor(t + 0.5))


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


STANDING_ONLY = ("go_to", "throw", "balance", "practise", "camera_place", "camera_take",
                 "mirror", "look_choose", "look_set", "look_text")
LOOK_ACTIONS = ("mirror", "look_choose", "look_set", "look_text", "look_back")


def text_allowed(c: int) -> bool:
    """M52: which characters a name or pronouns may have: letters and digits (any script), ' - . /; no
    punctuation that could look like a menu, no controls, no invisible or private characters, no emoji."""
    if 0x30 <= c <= 0x39 or 0x41 <= c <= 0x5A or 0x61 <= c <= 0x7A or c in (0x27, 0x2D, 0x2E, 0x2F):
        return True
    if c < 0xC0:
        return False
    for lo, hi in ((0x2000, 0x206F), (0x2190, 0x2BFF), (0x3000, 0x303F), (0xD800, 0xF8FF), (0xFE00, 0xFE0F),
                   (0xFEFF, 0xFEFF), (0xFF00, 0xFF0F), (0xFF1A, 0xFF20), (0xFF3B, 0xFF40), (0xFF5B, 0xFF65), (0xFFF0, 0xFFFF),
                   (0x1F000, 0x1FAFF), (0xE0000, 0x10FFFF)):
        if lo <= c <= hi:
            return False
    return True


def clean_text(raw: str, cap: int) -> str:
    """Her words for a name or pronouns, made safe to show: kept characters only, any run of spaces as one
    space, at most ``cap`` characters. Empty when nothing is left that is a letter or a digit."""
    out = ""
    space = False
    for ch in raw:
        c = ord(ch)
        if c in (0x20, 0x09, 0x0A, 0x0D, 0x3000):
            space = True
            continue
        if not text_allowed(c):
            continue
        if space and out:
            out += " "
        space = False
        out += ch
    out = out[:cap]
    while out.endswith(" "):
        out = out[:-1]
    for ch in out:
        if ch not in "'-./":
            return out
    return ""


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
            self.made = int(state["made"])
            self.grown = float(state["grown"])
            self.skills = copy.deepcopy(state["skills"])
            for name, spec in sorted(definition["skills"].items()):  # a controller added since (M43 S7: walk)
                self.skills.setdefault(name, {"params": B.defaults(spec), "tries": 0, "uses": 0, "best": None})
            self.cameras = copy.deepcopy(state["cameras"])
            self.cams = int(state["cams"])
            self.look = copy.deepcopy(state["look"])
        else:
            self.epoch = float(now)
            self.start_world = float(definition.get("start_hour", 6)) * 3600.0
            self.objects = {}
            self.made = FIRST_MADE
            self.grown = self.start_world
            self.cameras = {}
            self.cams = 0
            # M52: her look; nothing chosen at first. "open": the mirror's list she is in (None, "mirror", a part)
            self.look = {"parts": {p["id"]: None for p in definition["look"]["parts"]}, "name": None,
                         "pronouns": None, "open": None}
            self.skills = {name: {"params": B.defaults(spec), "tries": 0, "uses": 0, "best": None}
                           for name, spec in sorted(definition["skills"].items())}
            for o in definition["objects"]:
                self.objects[o["id"]] = self._thing(o["id"], o["kind"], o, o.get("at"), o.get("in"))
            self.body = {"at": [float(definition["spawn"][0]), float(definition["spawn"][1])], "holding": None,
                         "facing": "north", "walk": None, "posture": "standing", "seat": None}
        self.places = {p["id"]: p for p in definition["places"]}
        # M51: with a body in the engine's physics, where she is and when she arrives is the physics' to say:
        # the server sets ``body["at"]`` and calls ``arrive`` and ``fall``. Off, she walks a straight line.
        self.physical = False
        self.last_phase = None
        self.last_spell = None
        self.last_hour = None
        self.last_season = None

    # ------------------------------------------------------------------ state

    @staticmethod
    def _thing(oid: str, kind: str, props: dict, at=None, into=None) -> dict:
        return {"id": oid, "kind": kind, "name": props["name"], "desc": props.get("desc", ""),
                "portable": bool(props.get("portable")), "container": bool(props.get("container")),
                "surface": bool(props.get("surface")), "capacity": int(props.get("capacity", 0)),
                "vessel": bool(props.get("vessel")), "water": False, "plant": None,
                "mass": props.get("mass"), "mark": bool(props.get("mark")), "stand": bool(props.get("stand")),
                "seat": float(props.get("seat", 0.0)), "mirror": bool(props.get("mirror")),
                "at": [float(at[0]), float(at[1])] if at is not None else None, "in": into, "held": False}

    def _make(self, kind: str, at=None, into=None) -> dict:
        """A new thing of a kind from the definition's ``kinds``, with the next id."""
        oid = f"{kind}-{self.made}"
        self.made += 1
        obj = self._thing(oid, kind, self.d["kinds"][kind], at, into)
        self.objects[oid] = obj
        return obj

    def state(self) -> dict:
        return {"epoch": self.epoch, "start_world": self.start_world, "objects": copy.deepcopy(self.objects),
                "body": copy.deepcopy(self.body), "made": self.made, "grown": self.grown,
                "skills": copy.deepcopy(self.skills), "cameras": copy.deepcopy(self.cameras), "cams": self.cams,
                "look": copy.deepcopy(self.look)}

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

    def season_index(self, world_seconds: float) -> int:
        return int(world_seconds // (float(self.d["season_days"]) * DAY)) % len(self.d["seasons"])

    def season(self, now: float) -> dict:
        ws = self.world_seconds(now)
        length = float(self.d["season_days"]) * DAY
        s = self.d["seasons"][self.season_index(ws)]
        return {"name": s["name"], "day": int((ws % length) // DAY) + 1, "days": int(self.d["season_days"]),
                "year": int(ws // (length * len(self.d["seasons"]))) + 1}

    def _season(self, now: float) -> dict:
        return self.d["seasons"][self.season_index(self.world_seconds(now))]

    def spell_kind(self, spell: int) -> str:
        """The weather of a spell: a function of the seed, the spell and the season it starts in."""
        start = spell * float(self.d["weather_hours"]) * 3600.0
        kinds = self.d["seasons"][self.season_index(start)]["weather"]
        return weather_kind(spell, int(self.d["seed"]), kinds)

    def weather(self, now: float) -> dict:
        ws = self.world_seconds(now)
        hours = float(self.d["weather_hours"])
        spell = weather_spell(ws, hours)
        kind = self.spell_kind(spell)
        return {"kind": kind, "temp_c": temperature(self.hour(now), kind, float(self._season(now)["temp"])),
                "since": clock_text(spell * hours * 3600)}

    def time(self, now: float) -> dict:
        ws = self.world_seconds(now)
        h = self.hour(now)
        s = self._season(now)
        season = self.season(now)
        return {"day": int(ws // DAY) + 1, "clock": clock_text(ws), "phase": phase(h, s["rise"], s["set"]),
                "light": light(h, self.weather(now)["kind"], s["rise"], s["set"]),
                "season": season["name"], "season_day": season["day"], "season_days": season["days"],
                "year": season["year"],
                "world_seconds": int(ws), "scale": self.d["time_scale"]}

    def sight(self, now: float) -> float:
        t = self.time(now)
        far = float(self.d["sight_night"]) + (float(self.d["sight_day"]) - float(self.d["sight_night"])) * t["light"]
        if self.weather(now)["kind"] in ("fog", "snow"):
            far *= 0.5
        return round(far, 1)

    # ------------------------------------------------------------------ the passing of time

    def tick(self, now: float) -> None:
        """Move the body, and note the hour, the phase of the day and the weather turning."""
        self._walk(now)
        self.grow(now)
        ws = self.world_seconds(now)
        hour = int(ws // 3600)
        p = self.time(now)["phase"]
        season = self.season(now)
        spell = weather_spell(ws, float(self.d["weather_hours"]))
        if self.last_hour is not None and hour != self.last_hour:
            self.emit("hour", "", day=int(ws // DAY) + 1, clock=clock_text(ws))
        if self.last_phase is not None and p != self.last_phase:
            self.emit("phase", {"dawn": "dawn is breaking", "day": "it is full day now", "dusk": "dusk is falling",
                                "night": "night has come"}[p], phase=p, clock=clock_text(ws))
        if self.last_spell is not None and spell != self.last_spell:
            w = self.weather(now)
            self.emit("weather", f"the weather turned: {w['kind']}", **w)
        if self.last_season is not None and season["name"] != self.last_season:
            self.emit("season", f"{season['name']} has come", season=season["name"], year=season["year"])
        self.last_hour, self.last_phase, self.last_spell, self.last_season = hour, p, spell, season["name"]

    # ------------------------------------------------------------------ growing

    def plants(self) -> list[dict]:
        return [self.objects[i] for i in sorted(self.objects) if self.objects[i]["plant"]]

    def _stage(self, species: dict, growth: float) -> int:
        index = 0
        for i, stage in enumerate(species["stages"]):
            if growth >= float(stage[0]):
                index = i
        return index

    def grow(self, now: float) -> None:
        """Bring every plant up to now, one weather spell at a time: rain keeps the soil moist for a day,
        a plant grows at the season's rate (a quarter of it in dry soil), and a grown tree drops fruit in its
        season. The same steps whether the server ran all along or was down for a week."""
        ws = self.world_seconds(now)
        step = float(self.d["weather_hours"]) * 3600.0
        t = self.grown
        while t < ws:
            spell = int(t // step)
            end = min(ws, (spell + 1) * step)
            season = self.d["seasons"][self.season_index(t)]
            rain = self.spell_kind(spell) == "rain"
            days = (end - t) / DAY
            for o in self.plants():
                p = o["plant"]
                species = self.d["plants"][p["species"]]
                if rain:
                    p["moist_until"] = max(p["moist_until"], end + DAY)
                rate = float(season["growth"]) * (1.0 if t < p["moist_until"] else float(self.d["dry_growth"]))
                before = self._stage(species, p["growth"])
                p["growth"] += days * rate
                after = self._stage(species, p["growth"])
                if after != before:
                    was = o["name"]
                    o["name"], o["desc"] = species["stages"][after][1], species["stages"][after][2]
                    self.emit("grow", f"{was} has grown into {o['name']}", target=o["id"], stage=after,
                              world_seconds=int(end))
                if after == len(species["stages"]) - 1 and season["name"] in species["fruit_seasons"]:
                    p["ripening"] += days
                    if p["ripening"] >= float(species["fruit_days"]):
                        p["ripening"] = 0.0
                        self._fruit(o, species, int(end))
            t = end
        self.grown = max(self.grown, ws)

    def _fruit(self, tree: dict, species: dict, world_seconds: int) -> None:
        near = [o for o in self.objects.values() if o["kind"] == species["fruit"] and o["at"] is not None
                and math.hypot(o["at"][0] - tree["at"][0], o["at"][1] - tree["at"][1]) <= 2.0]
        if len(near) >= int(species["fruit_max"]):
            return
        p = tree["plant"]
        angle = math.radians((p["bore"] * 137.5) % 360.0)
        p["bore"] += 1
        fruit = self._make(species["fruit"], [tree["at"][0] + 1.2 * math.cos(angle), tree["at"][1] + 1.2 * math.sin(angle)])
        self.emit("fruit", f"{fruit['name']} fell from {tree['name']}", target=fruit["id"], tree=tree["id"],
                  world_seconds=world_seconds)

    def _walk(self, now: float) -> None:
        walk = self.body["walk"]
        if not walk or self.physical:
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
        if o["water"]:
            entry["water"] = True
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
        elif b["posture"] != "standing":
            doing = self.posture_text()
        elif self.look["open"] == "mirror":
            doing = "at the mirror"
        elif self.look["open"]:
            doing = f"at the mirror, choosing your {self._part(self.look['open'])['name']}"
        return {"time": self.time(now), "weather": self.weather(now),
                "self": {"at": [r2(b["at"][0]), r2(b["at"][1])], "place": here["name"], "place_id": here["id"],
                         "facing": b["facing"], "doing": doing,
                         "holding": {"id": holding["id"], "name": holding["name"],
                                     "water": holding["water"]} if holding else None,
                         "skills": {name: {"tries": k["tries"], "best": k["best"]}
                                    for name, k in sorted(self.skills.items()) if k["tries"]},
                         "look": self.look_summary()},
                "sight": self.sight(now), "near": near, "places": places, "cameras": self.camera_list(),
                "actions": self.actions(now), "recent": list(recent or [])[-10:]}

    def actions(self, now: float) -> list[dict]:
        out = self._menu(now)
        if out and out[0]["action"] == "look_around":  # not in the mirror's lists
            # M52: always offered, last, and never past the 30 lines a model is shown
            out.insert(min(len(out), 29), {"action": "see",
                                           "says": f"look ahead with your own eyes, toward the {self.body['facing']}"})
        return out

    def _menu(self, now: float) -> list[dict]:
        """What is offered now, the nearest first and never a long list (the model picks by number). Anything
        else the rules allow still works when asked for by id; this is only the menu."""
        b = self.body
        if self.look["open"] and b["posture"] == "standing" and not b["walk"] and self._mirror_near():
            return self._mirror_actions()
        out = [{"action": "look_around", "says": "look around"}]
        if b["walk"]:
            out.append({"action": "stop", "says": f"stop walking to {b['walk']['name']}"})
            return out
        reach = float(self.d["reach"])
        seen = self.visible(now)
        close = [o for o in seen if self.distance(self.where(o)) <= reach]
        far = [o for o in seen if self.distance(self.where(o)) > reach]
        standing = b["posture"] == "standing"
        if not standing:
            out.append({"action": "get_up", "says": "get up"})
        mirror = self._mirror_near()
        if standing and mirror:
            out.append({"action": "mirror", "target": mirror["id"], "says": "look in the mirror"})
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
            out.extend(self._hand_actions(now, held, close))
            if standing:
                out.extend(self._throw_actions(now, held, seen))
            out.append({"action": "look_at", "target": held["id"],
                        "says": f"look closely at {held['name']} in your hand"})
        else:
            for o in close[:OFFER_NEAR]:
                if o["portable"]:
                    out.append({"action": "pick_up", "target": o["id"], "says": f"pick up {o['name']}"})
        for o in close if standing else []:
            if o["seat"]:
                out.append({"action": "sit", "target": o["id"], "says": f"sit on {o['name']}"})
            if o["stand"]:
                tries = int(self.d["skills"]["balance"]["tries"])
                out.append({"action": "balance", "target": o["id"], "says": f"stand on {o['name']} and balance"})
                out.append({"action": "practise", "target": o["id"],
                            "says": f"practise balancing on {o['name']} ({tries} tries)"})
        for o in close[:OFFER_NEAR]:
            out.append({"action": "look_at", "target": o["id"], "says": f"look closely at {o['name']}"})
        if not standing:
            for o in far[:OFFER_FAR]:
                out.append({"action": "look_at", "target": o["id"], "says": f"look closely at {o['name']}"})
            return out
        out.append({"action": "sit", "says": "sit down here"})
        out.append({"action": "lie_down", "says": "lie down here"})
        loose = [o for o in far if not o["in"]]
        loose = [o for o in loose if o["plant"]] + [o for o in loose if not o["plant"]]  # what she planted first
        for o in loose[:OFFER_NEAR]:
            d = self.distance(self.where(o))
            out.append({"action": "go_to", "target": o["id"], "says": f"walk to {o['name']} ({d:.0f} m)"})
        for p in sorted(self.places.values(), key=lambda p: (self.distance(p["at"]), p["id"])):
            d = self.distance(p["at"])
            if d > 1.5:
                out.append({"action": "go_to", "target": p["id"], "says": f"walk to {p['name']} ({d:.0f} m)"})
        out.extend(self._camera_actions())
        for o in far[:OFFER_FAR]:
            out.append({"action": "look_at", "target": o["id"], "says": f"look closely at {o['name']}"})
        return out

    def _recipe(self, held: dict, other: dict) -> dict | None:
        for r in self.d["recipes"]:
            if r["hold"] == held["kind"] and r["with"] == other["kind"]:
                return r
        for r in self.d["recipes"]:
            if r["with"] == held["kind"] and r["hold"] == other["kind"]:
                return r
        return None

    def _at_water(self) -> bool:
        pond = self.d["pond"]
        return self.distance(pond["at"]) <= float(pond["radius"]) + float(self.d["reach"])

    def _ahead(self) -> list[float]:
        dx, dz = AHEAD.get(self.body["facing"], (0.0, 0.0))
        return [self.body["at"][0] + dx, self.body["at"][1] + dz]

    def _soil_problem(self, at: list[float]) -> str:
        pond = self.d["pond"]
        if math.hypot(at[0] - pond["at"][0], at[1] - pond["at"][1]) <= float(pond["radius"]):
            return "the ground is under water here"
        for o in self.plants():
            if math.hypot(at[0] - o["at"][0], at[1] - o["at"][1]) < float(self.d["plant_gap"]):
                return f"too close to {o['name']}"
        return ""

    def _hand_actions(self, now: float, held: dict, close: list[dict]) -> list[dict]:
        """What the thing in her hand makes possible: breaking, making, planting, filling, watering."""
        out = []
        kinds = self.d["kinds"]
        if held["kind"] in self.d["breaks"] and not self.contents(held["id"]):
            says = self.d["breaks"][held["kind"]]["says"].replace("{name}", held["name"])
            out.append({"action": "break", "target": held["id"], "says": says})
        for o in close:
            if o["id"] == held["id"] or o["in"] or self.contents(o["id"]):
                continue
            r = self._recipe(held, o)
            if r:
                out.append({"action": "make", "target": held["id"], "where": o["id"],
                            "says": f"make {kinds[r['makes']]['name']} from {held['name']} and {o['name']}"})
        if kinds.get(held["kind"], {}).get("plants") and not self._soil_problem(self._ahead()):
            out.append({"action": "plant", "target": held["id"], "says": f"plant {held['name']} here"})
        if held["vessel"]:
            if not held["water"] and self._at_water():
                out.append({"action": "fill", "target": held["id"], "says": f"fill {held['name']} with water from the pond"})
            if held["water"]:
                for o in close:
                    if o["plant"]:
                        out.append({"action": "water", "target": held["id"], "where": o["id"],
                                    "says": f"water {o['name']} from {held['name']}"})
        return out

    # ------------------------------------------------------------------ what she may do

    def act(self, now: float, request: dict) -> dict:
        """One action; ``ProtocolError`` when it cannot be done. Answers ``{done, text, ...}``."""
        result = self._act(now, request)
        if request["action"] not in LOOK_ACTIONS:
            self.look["open"] = None  # anything else she does takes her away from the mirror's lists
        return result

    def _act(self, now: float, request: dict) -> dict:
        self._walk(now)
        self.grow(now)  # plants are up to this very moment before anything is planted or watered
        action = request["action"]
        target, where = request.get("target"), request.get("where")
        b = self.body
        if action == "look_around":
            return {"done": True, "text": "you look around"}
        if action == "see":  # M52: a picture from her eyes is drawn on Aether's side, from this moment's state
            facing = b["facing"]
            self.emit("see", f"you looked ahead toward the {facing}", facing=facing,
                      at=[r2(b["at"][0]), r2(b["at"][1])])
            return {"done": True, "text": f"you look ahead with your own eyes, toward the {facing}"}
        if action == "stop":
            if not b["walk"]:
                return {"done": True, "text": "you are standing still"}
            name = b["walk"]["name"]
            b["walk"] = None
            self.emit("stop", f"you stopped on the way to {name}", at=[r2(b["at"][0]), r2(b["at"][1])])
            return {"done": True, "text": f"you stop on the way to {name}"}
        if b["walk"]:
            raise ProtocolError("WALKING", f"walking to {b['walk']['name']}; stop first or wait")
        if action in ("sit", "lie_down", "get_up"):
            return self._posture(now, action, target)
        if b["posture"] != "standing" and action in STANDING_ONLY:
            raise ProtocolError("NOT_STANDING", f"you are {self.posture_text()}; get up first")
        if action == "go_to":
            return self._go_to(now, target)
        if action == "look_at":
            return self._look_at(now, target)
        if action == "pick_up":
            return self._pick_up(now, target)
        if action == "place":
            return self._place(now, target, where)
        if action in ("break", "make", "plant", "fill", "water"):
            if not b["holding"]:
                raise ProtocolError("NOT_HOLDING", "your hands are empty")
            held = self.objects[b["holding"]]
            if target and target != held["id"]:
                raise ProtocolError("NOT_HOLDING", f"you are holding {held['name']}, not that")
            return {"break": self._break, "make": self._make_from, "plant": self._plant, "fill": self._fill,
                    "water": self._water}[action](now, held, where)
        if action == "throw":
            return self._throw(now, target, where)
        if action == "balance":
            return self._balance(now, target)
        if action == "practise":
            return self._practise(now, target, where)
        if action == "set":
            return self._set(target, request.get("params"))
        if action == "camera_place":
            return self._camera_place(now)
        if action == "camera_switch":
            return self._camera_switch(now, target)
        if action == "camera_take":
            return self._camera_take(now, target)
        if action in LOOK_ACTIONS:
            return self._look_act(now, action, target, where, request.get("text"))
        raise ProtocolError("UNKNOWN_ACTION", action)

    # ------------------------------------------------------------------ M51: sitting, lying, getting up, falling

    def posture_text(self) -> str:
        b = self.body
        if b["posture"] == "sitting":
            return f"sitting on {self.objects[b['seat']]['name']}" if b["seat"] in self.objects else "sitting on the ground"
        if b["posture"] == "lying":
            return "lying on the ground"
        return "standing"

    def _posture(self, now: float, action: str, target: str | None) -> dict:
        b = self.body
        if action == "get_up":
            if b["posture"] == "standing":
                raise ProtocolError("ALREADY_THERE", "you are already standing")
            was = self.posture_text()
            b["posture"], b["seat"] = "standing", None
            self.emit("posture", "you got up", posture="standing", was=was)
            return {"done": True, "text": "you get up"}
        if b["posture"] != "standing":
            raise ProtocolError("NOT_STANDING", f"you are {self.posture_text()}; get up first")
        if action == "lie_down":
            b["posture"] = "lying"
            self.emit("posture", "you lay down on the ground", posture="lying")
            return {"done": True, "text": "you lie down on the ground"}
        if target:
            o = self._object(target)
            if not o["seat"]:
                raise ProtocolError("NOT_A_SEAT", f"you cannot sit on {o['name']}")
            if self.distance(self.where(o)) > float(self.d["reach"]):
                raise ProtocolError("TOO_FAR", f"{o['name']} is out of reach")
            b["posture"], b["seat"] = "sitting", o["id"]
            f = self.feel(now, o)
            facts = f" ({self.surface_text(f)})" if f else ""
            self.emit("posture", f"you sat down on {o['name']}", posture="sitting", seat=o["id"], height=o["seat"])
            return {"done": True, "text": f"you sit down on {o['name']}{facts}"}
        b["posture"], b["seat"] = "sitting", None
        self.emit("posture", "you sat down on the ground", posture="sitting", seat=None, height=0.0)
        return {"done": True, "text": "you sit down on the ground"}

    def arrive(self, now: float, numbers: dict | None = None) -> None:
        """The physics says she is there (``physical`` only)."""
        walk = self.body["walk"]
        if not walk:
            return
        self.body["walk"] = None
        at = self.body["at"]
        self.emit("arrive", f"you arrived at {walk['name']}", target=walk["target"], at=[r2(at[0]), r2(at[1])],
                  now_ms=int(round(now * 1000)), **(numbers or {}))

    def halt(self, now: float, numbers: dict | None = None) -> None:
        """The physics says she can get no nearer (``physical`` only)."""
        walk = self.body["walk"]
        if not walk:
            return
        self.body["walk"] = None
        at = self.body["at"]
        self.emit("stop", f"you could not get any nearer to {walk['name']}; something is in the way",
                  at=[r2(at[0]), r2(at[1])], now_ms=int(round(now * 1000)), **(numbers or {}))

    def fall(self, now: float, numbers: dict | None = None) -> None:
        """The physics says she fell (``physical`` only). Facts for her, numbers for the log, nothing else:
        a fall is not wired into anything (the M49 rule)."""
        b = self.body
        at = b["at"]
        was = b["walk"]["name"] if b["walk"] else None
        b["walk"], b["posture"], b["seat"] = None, "lying", None
        self.look["open"] = None
        dropped = None
        if b["holding"]:
            o = self.objects[b["holding"]]
            o["held"], o["in"], o["at"] = False, None, [r2(at[0]), r2(at[1])]
            b["holding"], dropped = None, o["name"]
        text = "you lost your balance and fell; you are lying on the ground"
        if dropped:
            text += f"; {dropped} fell from your hand"
        self.emit("fall", text, at=[r2(at[0]), r2(at[1])], on_the_way_to=was, dropped=dropped,
                  now_ms=int(round(now * 1000)), **(numbers or {}))

    def _break(self, now: float, held: dict, where) -> dict:
        how = self.d["breaks"].get(held["kind"])
        if not how:
            raise ProtocolError("NOT_BREAKABLE", f"{held['name']} does not break")
        if self.contents(held["id"]):
            raise ProtocolError("NOT_BREAKABLE", f"{held['name']} is not empty")
        b = self.body
        del self.objects[held["id"]]
        b["holding"] = None
        pieces = []
        for i, kind in enumerate(how["into"]):
            piece = self._make(kind, [b["at"][0] + 0.3 * (i - (len(how["into"]) - 1) / 2.0), b["at"][1] + 0.3])
            pieces.append(piece)
        names = " and ".join(p["name"] for p in pieces)
        self.emit("break", f"you broke {held['name']}: {names}", target=held["id"], kind=held["kind"],
                  into=[p["id"] for p in pieces])
        return {"done": True, "text": f"{held['name']} is now {names}, on the ground"}

    def _make_from(self, now: float, held: dict, where) -> dict:
        other = self._object(where)
        self._seen(now, other)
        if other["id"] == held["id"] or other["held"]:
            raise ProtocolError("NO_RECIPE", "it takes two things")
        if self.distance(self.where(other)) > float(self.d["reach"]):
            raise ProtocolError("TOO_FAR", f"{other['name']} is out of reach")
        r = self._recipe(held, other)
        if not r or other["in"] or self.contents(other["id"]) or self.contents(held["id"]):
            raise ProtocolError("NO_RECIPE", f"nothing comes of {held['name']} and {other['name']}")
        at = list(other["at"])
        del self.objects[held["id"]], self.objects[other["id"]]
        self.body["holding"] = None
        made = self._make(r["makes"], at)
        self.emit("make", f"you made {made['name']} from {held['name']} and {other['name']}", target=made["id"],
                  kind=made["kind"], frm=[held["id"], other["id"]], at=[r2(at[0]), r2(at[1])])
        return {"done": True, "text": f"you made {made['name']}; it lies where {other['name']} was"}

    def _plant(self, now: float, held: dict, where) -> dict:
        species_name = self.d["kinds"].get(held["kind"], {}).get("plants")
        if not species_name:
            raise ProtocolError("NOT_PLANTABLE", f"{held['name']} will not grow")
        at = self._ahead()
        problem = self._soil_problem(at)
        if problem:
            raise ProtocolError("NO_ROOM", problem)
        species = self.d["plants"][species_name]
        del self.objects[held["id"]]
        self.body["holding"] = None
        plant = self._make("plant", at)
        plant["name"], plant["desc"] = species["stages"][0][1], species["stages"][0][2]
        ws = self.world_seconds(now)
        plant["plant"] = {"species": species_name, "growth": 0.0, "moist_until": ws, "ripening": 0.0, "bore": 0,
                          "planted": int(ws)}
        self.emit("plant", f"you planted {held['name']}", target=plant["id"], seed=held["id"], species=species_name,
                  at=[r2(at[0]), r2(at[1])])
        return {"done": True, "text": f"you planted {held['name']} in the ground in front of you"}

    def _fill(self, now: float, held: dict, where) -> dict:
        if not held["vessel"]:
            raise ProtocolError("NO_WATER", f"{held['name']} cannot hold water")
        if held["water"]:
            raise ProtocolError("NO_WATER", f"{held['name']} is already full")
        if not self._at_water():
            raise ProtocolError("TOO_FAR", "there is no water within reach")
        held["water"] = True
        self.emit("fill", f"you filled {held['name']} at the pond", target=held["id"])
        return {"done": True, "text": f"{held['name']} is full of water"}

    def _water(self, now: float, held: dict, where) -> dict:
        if not held["vessel"] or not held["water"]:
            raise ProtocolError("NO_WATER", f"there is no water in {held['name']}")
        plant = self._object(where)
        if not plant["plant"]:
            raise ProtocolError("NOT_A_PLANT", f"{plant['name']} is not something you planted")
        self._seen(now, plant)
        if self.distance(self.where(plant)) > float(self.d["reach"]):
            raise ProtocolError("TOO_FAR", f"{plant['name']} is out of reach")
        held["water"] = False
        plant["plant"]["moist_until"] = max(plant["plant"]["moist_until"], self.world_seconds(now) + DAY)
        self.emit("water", f"you watered {plant['name']}", target=plant["id"], vessel=held["id"])
        return {"done": True, "text": f"you pour the water onto {plant['name']}; the soil is dark and wet"}

    # ------------------------------------------------------------------ her body: touch, throwing, balance

    def feel(self, now: float, o: dict) -> dict | None:
        """What her hand can tell of a thing, as facts: weight, surface, hardness, how warm, whether wet."""
        f = self.d["feel"].get(o["kind"])
        if not f:
            return None
        w = self.weather(now)
        return {"mass": float(o["mass"] if o["mass"] is not None else f[0]), "texture": f[1], "hard": f[2],
                "temp_c": w["temp_c"], "wet": w["kind"] in ("rain", "snow") or bool(o["water"])}

    @staticmethod
    def feel_text(f: dict) -> str:
        mass = f["mass"]
        weight = f"{int(mass * 1000.0 + 0.5)} g" if mass < 1.0 else f"{mass:.1f} kg"
        warmth = "cold" if f["temp_c"] < 8 else "cool" if f["temp_c"] < 18 else "warm"
        return f"{weight}, {f['texture']}, {f['hard']}, {warmth}" + (", wet" if f["wet"] else "")

    @staticmethod
    def surface_text(f: dict) -> str:
        """What sitting on a thing tells: its surface, not its weight."""
        warmth = "cold" if f["temp_c"] < 8 else "cool" if f["temp_c"] < 18 else "warm"
        return f"{f['texture']}, {f['hard']}, {warmth}" + (", wet" if f["wet"] else "")

    def _throwable(self, now: float, held: dict) -> dict | None:
        f = self.feel(now, held)
        if not f or f["mass"] > float(self.d["skills"]["throw"]["max_mass"]) or self.contents(held["id"]):
            return None
        return f

    def _throw_actions(self, now: float, held: dict, seen: list[dict]) -> list[dict]:
        spec = self.d["skills"]["throw"]
        if not self._throwable(now, held):
            return []
        marks = [o for o in seen if o["mark"] and
                 float(spec["min_range"]) <= self.distance(self.where(o)) <= float(spec["max_range"])][:2]
        out = []
        for o in marks:
            d = self.distance(self.where(o))
            out.append({"action": "throw", "target": held["id"], "where": o["id"],
                        "says": f"throw {held['name']} at {o['name']} ({d:.0f} m)"})
        if marks:
            out.append({"action": "practise", "target": held["id"], "where": marks[0]["id"],
                        "says": f"practise throwing {held['name']} at {marks[0]['name']} ({int(spec['tries'])} tries)"})
        return out

    def _throw_setup(self, now: float, target: str | None, where: str | None):
        b = self.body
        if not b["holding"]:
            raise ProtocolError("NOT_HOLDING", "your hands are empty")
        held = self.objects[b["holding"]]
        if target and target != held["id"]:
            raise ProtocolError("NOT_HOLDING", f"you are holding {held['name']}, not that")
        f = self._throwable(now, held)
        if not f:
            raise ProtocolError("NOT_THROWABLE", f"{held['name']} is not something to throw")
        mark = self._object(where)
        self._seen(now, mark)
        spec = self.d["skills"]["throw"]
        d = self.distance(self.where(mark))
        if d < float(spec["min_range"]) or d > float(spec["max_range"]):
            raise ProtocolError("OUT_OF_RANGE", f"{mark['name']} is {d:.0f} m away; a throw is for "
                                                f"{int(spec['min_range'])} to {int(spec['max_range'])} m")
        grip = float(self.d["body"]["grip"]) * (float(self.d["body"]["wet_grip"]) if f["wet"] else 1.0)
        return held, mark, f, d, grip

    def _throw(self, now: float, target: str | None, where: str | None) -> dict:
        held, mark, f, d, grip = self._throw_setup(now, target, where)
        b = self.body
        skill = self.skills["throw"]
        r = B.throw(self.d["body"], skill["params"], f["mass"], grip, d, int(self.d["seed"]), 1000 + skill["uses"])
        skill["uses"] += 1
        to = self.where(mark)
        ux, uz = (to[0] - b["at"][0]) / d, (to[1] - b["at"][1]) / d
        flew = r["distance"]
        hit = abs(flew - d) < float(self.d["skills"]["throw"]["hit"]) and \
            abs(r["aside"]) < float(self.d["skills"]["throw"]["hit"])
        along = d - 0.5 if hit else flew
        edge = float(self.d["size"]) / 2.0 - 0.5
        at = [B.clip(b["at"][0] + ux * along - uz * r["aside"], -edge, edge),
              B.clip(b["at"][1] + uz * along + ux * r["aside"], -edge, edge)]
        held["held"], held["at"] = False, at
        b["holding"] = None
        b["facing"] = direction(ux, uz)
        if hit:
            how = "hit it"
        elif flew < d:
            how = f"landed {d - flew:.1f} m short"
        else:
            how = f"landed {flew - d:.1f} m past it"
        text = f"{held['name']} towards {mark['name']}: it flew {flew:.1f} m and {how}"
        if r["slipped"]:
            text += " (it slipped from your hand before you let go)"
        self.emit("throw", "you threw " + text, target=held["id"], where=mark["id"], at=[r2(at[0]), r2(at[1])],
                  distance=r2(flew), wanted=r2(d), hit=hit, slipped=r["slipped"], ticks=r["ticks"],
                  release_speed=r2(r["release_speed"]), grip_peak=r2(r["grip_peak"]), grip_limit=r2(grip),
                  landing_impulse=r2(r["landing_impulse"]))
        return {"done": True, "text": "you throw " + text}

    def _stand_setup(self, now: float, target: str | None) -> tuple[dict, float]:
        o = self._object(target)
        self._seen(now, o)
        if not o["stand"]:
            raise ProtocolError("NOT_STANDABLE", f"{o['name']} is not something to stand on")
        if self.distance(self.where(o)) > float(self.d["reach"]):
            raise ProtocolError("TOO_FAR", f"{o['name']} is out of reach")
        return o, (0.5 if self.weather(now)["kind"] == "windy" else 0.0)

    def _balance(self, now: float, target: str | None) -> dict:
        o, wind = self._stand_setup(now, target)
        spec = self.d["skills"]["balance"]
        skill = self.skills["balance"]
        r = B.balance(self.d["body"], spec, skill["params"], wind, int(self.d["seed"]), 1000 + skill["uses"])
        skill["uses"] += 1
        text = f"on {o['name']} and kept your balance for {r['seconds']:.1f} s"
        text += ", then stepped down" if r["fell"] else ", the whole try"
        self.emit("balance", "you stood " + text, target=o["id"], seconds=r2(r["seconds"]), fell=r["fell"],
                  edge_ticks=r["edge_ticks"], effort=r2(r["effort"]), step_impulse=r2(r["step_impulse"]),
                  impulse_over_limit=r["over_limit"], wind=wind)
        return {"done": True, "text": "you stood " + text}

    def _practise(self, now: float, target: str | None, where: str | None) -> dict:
        b = self.body
        seed = int(self.d["seed"])
        if where or (b["holding"] and target == b["holding"]):
            held, mark, f, d, grip = self._throw_setup(now, target, where)
            name, spec = "throw", self.d["skills"]["throw"]
            skill = self.skills[name]
            r = B.practise(spec, skill["params"], int(spec["tries"]), seed, skill["tries"],
                           lambda p, k: B.throw(self.d["body"], p, f["mass"], grip, d, seed, k))
            first, best = r2(-r["first"]), r2(-r["best"])
            text = (f"throwing {held['name']} at {mark['name']} {int(spec['tries'])} times: now {best:.1f} m off "
                    f"on average (before: {first:.1f} m)")
            data = {"target": held["id"], "where": mark["id"], "wanted": r2(d), "mass": f["mass"]}
        else:
            o, wind = self._stand_setup(now, target)
            name, spec = "balance", self.d["skills"]["balance"]
            skill = self.skills[name]
            r = B.practise(spec, skill["params"], int(spec["tries"]), seed, skill["tries"],
                           lambda p, k: B.balance(self.d["body"], spec, p, wind, seed, k))
            first, best = r2(r["first"]), r2(r["best"])
            text = (f"balancing on {o['name']} {int(spec['tries'])} times: now {best:.1f} s of "
                    f"{float(spec['seconds']):.0f} on average (before: {first:.1f} s)")
            data = {"target": o["id"], "wind": wind}
        skill["params"] = r["params"]
        skill["tries"] += int(spec["tries"])
        skill["best"] = best
        self.emit("practise", "you practised " + text, skill=name, tries=int(spec["tries"]), first=first, best=best,
                  kept=r["kept"], params=dict(r["params"]), slipped=r["flags"]["slipped"], fell=r["flags"]["fell"],
                  impulse_over_limit=r["flags"]["over_limit"], **data)
        return {"done": True, "text": "you practise " + text}

    def _set(self, target: str | None, numbers: dict | None) -> dict:
        """Her own numbers for a controller (not on the menu; for when she writes controllers herself)."""
        if target not in self.skills:
            raise ProtocolError("NO_TARGET", "no such skill")
        spec = self.d["skills"][target]["params"]
        if not numbers or any(name not in spec for name in numbers):
            raise ProtocolError("BAD_REQUEST", "numbers for: " + ", ".join(sorted(spec)))
        params = self.skills[target]["params"]
        for name in sorted(numbers):
            params[name] = B.r4(B.clip(float(numbers[name]), float(spec[name][0]), float(spec[name][1])))
        self.emit("controller", f"you set the numbers of your {target} controller", skill=target, params=dict(params))
        return {"done": True, "text": f"you set the numbers of your {target} controller", "params": dict(params)}

    # ------------------------------------------------------------------ M52: the mirror and her look

    def _part(self, pid: str) -> dict:
        for p in self.d["look"]["parts"]:
            if p["id"] == pid:
                return p
        raise ProtocolError("NO_TARGET", f"no such part of your look: {pid if pid is not None else '?'}")

    def _options(self, part: dict) -> list[dict]:
        return self.d["look"]["colours"] if part["options"] == "colours" else part["options"]

    def _option(self, part: dict, oid) -> dict:
        for o in self._options(part):
            if o["id"] == oid:
                return o
        raise ProtocolError("NO_TARGET", f"no such {part['name']}: {oid if oid is not None else '?'}")

    def look_now(self) -> dict:
        """Each part as it shows: her own choice, else what her presentation fills in, else None."""
        parts = self.look["parts"]
        fill = self.d["look"]["presentations"].get(parts.get("presentation") or "", {})
        return {p["id"]: parts[p["id"]] if parts[p["id"]] is not None else fill.get(p["id"])
                for p in self.d["look"]["parts"]}

    def look_text(self) -> str:
        """Her look in simple words, without judgement: "short black hair, green eyes, a blue scarf"."""
        now = self.look_now()
        said = []
        for part in self.d["look"]["parts"]:
            if part.get("colour_of"):
                continue
            colour = ""
            for other in self.d["look"]["parts"]:
                if other.get("colour_of") == part["id"] and now[other["id"]] is not None:
                    colour = self._option(other, now[other["id"]])["name"] + " "
            if now[part["id"]] is not None:
                o = self._option(part, now[part["id"]])
                text = o["says"] if "says" in o else part.get("says", "{name}")
                text = text.replace("{name}", o["name"]).replace("{c}", colour)
            elif colour and part.get("bare"):
                text = part["bare"].replace("{c}", colour)
            else:
                text = ""
            if text:
                said.append(text)
        return ", ".join(said)

    def look_summary(self) -> dict:
        lk = self.look
        chosen = any(v is not None for v in lk["parts"].values()) or lk["name"] is not None \
            or lk["pronouns"] is not None
        return {"chosen": chosen, "says": self.look_text(), "name": lk["name"], "pronouns": lk["pronouns"],
                "presentation": lk["parts"].get("presentation")}

    def _mirror_near(self) -> dict | None:
        reach = float(self.d["reach"])
        near = [(self.distance(self.where(o)), o["id"], o) for o in self.objects.values()
                if o["mirror"] and not o["held"] and self.distance(self.where(o)) <= reach]
        near.sort(key=lambda x: (x[0], x[1]))
        return near[0][2] if near else None

    def _mirror_actions(self) -> list[dict]:
        """The mirror's lists: the parts (one line each), or one part's options. Never all options at once."""
        lk = self.look
        now = self.look_now()
        if lk["open"] == "mirror":
            out = [{"action": "mirror", "says": "look in the mirror again"}]
            for part in self.d["look"]["parts"]:
                v = now[part["id"]]
                if v is None:
                    state = "not chosen yet"
                else:
                    state = "now: " + self._option(part, v)["name"]
                    if lk["parts"][part["id"]] is None:
                        state += ", from your presentation"
                out.append({"action": "look_choose", "target": part["id"],
                            "says": f"change your {part['name']} ({state})"})
            for field, what in (("name", "the name you go by"), ("pronouns", "your pronouns")):
                state = f"now: {lk[field]}" if lk[field] is not None else "not chosen yet"
                out.append({"action": "look_text", "target": field, "words": field,
                            "says": f"say {what} ({state})"})
            out.append({"action": "look_back", "says": "step away from the mirror"})
            return out
        part = self._part(lk["open"])
        out = []
        for o in self._options(part):
            mark = " (as now)" if lk["parts"][part["id"]] == o["id"] else ""
            out.append({"action": "look_set", "target": part["id"], "where": o["id"],
                        "says": f"{part['name']}: {o['name']}{mark}"})
        out.append({"action": "look_back", "says": f"leave your {part['name']} as it is"})
        return out

    def mirror_text(self) -> str:
        lk = self.look
        height = float(self.d["look"]["height_m"])
        said = self.look_text()
        if said:
            text = f"In the mirror you see yourself: {said}; about {height:.2f} m tall."
        else:
            text = (f"In the mirror you see yourself: a white figure made of simple shapes, about {height:.2f} m "
                    "tall; nothing about your look is chosen yet.")
        filled = [p["name"] for p in self.d["look"]["parts"]
                  if lk["parts"][p["id"]] is None and self.look_now()[p["id"]] is not None]
        if lk["parts"].get("presentation") is not None:
            text += " Presentation: " + self._option(self._part("presentation"), lk["parts"]["presentation"])["name"]
            text += f" (it fills in what you have not chosen: {', '.join(filled)})." if filled else "."
        if lk["name"] is not None:
            text += f" You go by {lk['name']}."
        if lk["pronouns"] is not None:
            text += f" Your pronouns: {lk['pronouns']}."
        return text

    def _look_act(self, now: float, action: str, target, where, words) -> dict:
        lk = self.look
        if action == "look_back":
            if lk["open"] and lk["open"] != "mirror":
                lk["open"] = "mirror"
                return {"done": True, "text": "you leave it as it is"}
            lk["open"] = None
            return {"done": True, "text": "you step away from the mirror"}
        mirror = self._mirror_near()
        if mirror is None:
            raise ProtocolError("NO_MIRROR", "there is no mirror within reach")
        if action == "mirror":
            if target and target != mirror["id"]:
                o = self._object(target)
                if not o["mirror"]:
                    raise ProtocolError("NO_MIRROR", f"{o['name']} is not a mirror")
                if self.distance(self.where(o)) > float(self.d["reach"]):
                    raise ProtocolError("TOO_FAR", f"{o['name']} is out of reach")
                mirror = o
            at = self.where(mirror)
            b = self.body
            if self.distance(at) >= 0.5:
                b["facing"] = direction(at[0] - b["at"][0], at[1] - b["at"][1])
            lk["open"] = "mirror"
            text = self.mirror_text()
            self.emit("mirror", "you looked in the mirror", target=mirror["id"], look=self.look_now(),
                      name=lk["name"], pronouns=lk["pronouns"])
            return {"done": True, "text": text, "mirror": mirror["id"]}
        if action == "look_choose":
            part = self._part(target)
            lk["open"] = part["id"]
            return {"done": True, "text": f"you look at your {part['name']} in the mirror"}
        ws = r2(self.world_seconds(now))
        if action == "look_set":
            part = self._part(target)
            option = self._option(part, where)
            old = lk["parts"][part["id"]]
            if old == option["id"]:
                raise ProtocolError("ALREADY_THERE", f"your {part['name']} is already {option['name']}")
            lk["parts"][part["id"]] = option["id"]
            lk["open"] = "mirror"
            if old is None:
                said = f"you chose {option['name']} for your {part['name']}"
            else:
                said = f"you changed your {part['name']} from {self._option(part, old)['name']} to {option['name']}"
            self.emit("look", said, part=part["id"], old=old, new=option["id"], world_seconds=ws)
            return {"done": True, "text": said}
        # look_text: a name or pronouns, in her own words
        if target not in ("name", "pronouns"):
            raise ProtocolError("NO_TARGET", "a name or pronouns")
        cap = int(self.d["look"]["text_max"][target])
        text = clean_text(words if isinstance(words, str) else "", cap)
        if not text:
            raise ProtocolError("BAD_TEXT", f"say the {target} in letters or digits, at most {cap}")
        old = lk[target]
        if old == text:
            raise ProtocolError("ALREADY_THERE", f"your {target} is already {text}")
        lk[target] = text
        lk["open"] = "mirror"
        said = f"you chose {text} for your {target}" if old is None else f"you changed your {target} from {old} to {text}"
        self.emit("look", said, part=target, old=old, new=text, world_seconds=ws)
        return {"done": True, "text": said}

    # ------------------------------------------------------------------ cameras: hers, and the one monitor

    def camera_list(self) -> list[dict]:
        """The monitor first (the user's; always on; not hers to switch), then her own in the order made."""
        m = self.d["monitor"]
        out = [{"id": "monitor", "name": m["name"], "on": True, "yours": False}]
        for cid in sorted(self.cameras, key=lambda c: self.cameras[c]["n"]):
            c = self.cameras[cid]
            out.append({"id": cid, "name": c["name"], "on": c["on"], "yours": True, "place": c["place"],
                        "distance": round(self.distance(c["at"]), 1)})
        return out

    def _camera_actions(self) -> list[dict]:
        b = self.body
        out = []
        if len(self.cameras) < int(self.d["cameras"]["max"]):
            out.append({"action": "camera_place", "says": f"set up a camera here, looking {b['facing']}"})
        for c in self.camera_list()[1:]:
            label = f"{c['name']} (at {c['place']})"
            out.append({"action": "camera_switch", "target": c["id"],
                        "says": f"switch {label} {'off' if c['on'] else 'on'}"})
            if c["distance"] <= float(self.d["reach"]):
                out.append({"action": "camera_take", "target": c["id"], "says": f"take {c['name']} down"})
        return out

    def _camera_event(self, now: float, c: dict, change: str, text: str) -> None:
        self.emit("camera", text, camera=c["id"], change=change, on=c["on"], at=[r2(c["at"][0]), r2(c["at"][1])],
                  height=c["height"], yaw=c["yaw"], pitch=c["pitch"], world_seconds=r2(self.world_seconds(now)))

    def _camera_place(self, now: float) -> dict:
        b = self.body
        spec = self.d["cameras"]
        if len(self.cameras) >= int(spec["max"]):
            raise ProtocolError("FULL", f"you have {int(spec['max'])} cameras out; take one down first")
        self.cams += 1
        c = {"id": f"cam-{self.cams}", "n": self.cams, "name": f"camera {self.cams}",
             "at": [r2(b["at"][0]), r2(b["at"][1])], "height": float(spec["height"]),
             "yaw": COMPASS.index(b["facing"]) * 45, "pitch": float(spec["pitch"]), "facing": b["facing"],
             "place": self.place_of(b["at"])["name"], "on": True}
        self.cameras[c["id"]] = c
        text = f"{c['name']} at {c['place']}, looking {c['facing']}; it is on"
        self._camera_event(now, c, "place", "you set up " + text)
        return {"done": True, "text": "you set up " + text}

    def _camera(self, target: str | None) -> dict:
        if target == "monitor":
            raise ProtocolError("NOT_ALLOWED", "the monitor is not yours to switch or move; it is always on")
        if not target or target not in self.cameras:
            raise ProtocolError("NO_TARGET", f"no such camera: {target or '?'}")
        return self.cameras[target]

    def _camera_switch(self, now: float, target: str | None) -> dict:
        c = self._camera(target)
        c["on"] = not c["on"]
        word = "on" if c["on"] else "off"
        self._camera_event(now, c, word, f"you switched {c['name']} {word}")
        return {"done": True, "text": f"you switch {c['name']} {word}"}

    def _camera_take(self, now: float, target: str | None) -> dict:
        c = self._camera(target)
        if self.distance(c["at"]) > float(self.d["reach"]):
            raise ProtocolError("TOO_FAR", f"{c['name']} is out of reach")
        c["on"] = False
        del self.cameras[c["id"]]
        self._camera_event(now, c, "take", f"you took {c['name']} down")
        return {"done": True, "text": f"you take {c['name']} down"}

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
        if o["plant"]:
            moist = self.world_seconds(now) < o["plant"]["moist_until"]
            detail["desc"] += "; the soil around it is " + ("moist" if moist else "dry")
        if o["vessel"]:
            detail["desc"] += ", full of water" if o["water"] else ", empty"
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
        feel = self.feel(now, o)
        self.emit("pick_up", f"you picked up {o['name']}", target=o["id"], frm=was, feel=feel)
        return {"done": True, "text": f"you pick up {o['name']}" + (f": {self.feel_text(feel)}" if feel else "")}

    def _place(self, now: float, target: str | None, where: str | None) -> dict:
        b = self.body
        if not b["holding"]:
            raise ProtocolError("NOT_HOLDING", "your hands are empty")
        held = self.objects[b["holding"]]
        if target and target != held["id"]:
            raise ProtocolError("NOT_HOLDING", f"you are holding {held['name']}, not that")
        where = where or "here"
        if where == "here":
            held["at"] = self._ahead()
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
