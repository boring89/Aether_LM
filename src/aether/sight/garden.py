"""A small garden to look after (M28): a world that changes whether or not Aether is there.

A 6×4 plot. Each bed holds nothing, a seed, a sprout, a plant in flower, a plant gone to seed, or a dead
plant; it has water and weeds. The weather comes and goes day by day (seeded, so the same history
replays). Time runs on the real clock, one step for every six hours passed, so what Aether does today
shows up days later: a bed watered before a dry spell lives; a bed left to weeds chokes; a plant left to
seed sows its neighbours.

Aether visits (``state``, and a picture: ``drawing``), and may do up to three things a visit: ``plant``,
``water``, ``weed`` or ``harvest`` a bed. Nothing here calls a model.

Seasons (M31): the real date of each step gives the season (a temperate northern garden) and the length of
the day (at ``LATITUDE``). The season weighs the weather (wet springs, dry summers, frosts in winter), and
plants grow slower in autumn and at half speed in winter; a frost keeps seeds from coming up and nips
seedlings.
"""

from __future__ import annotations

import json
import math
import random
import time
from pathlib import Path

COLS, ROWS = 6, 4
STEP = 6 * 3600.0
STAGES = ("empty", "seed", "sprout", "flowering", "seeding", "dead")
SPECIES = {"sunflower": "#e8b923", "poppy": "#d7263d", "lavender": "#8e6cc4", "bean": "#4a9d3f"}
WEATHER = ("sunny", "cloudy", "rain", "dry wind", "frost")
LATITUDE = 35.0
SEASON_WEATHER = {"spring": (3, 3, 4, 1, 0), "summer": (6, 2, 2, 3, 0), "autumn": (3, 4, 3, 2, 0),
                  "winter": (2, 4, 2, 1, 3)}
SEASON_GROWTH = {"spring": 1.0, "summer": 1.0, "autumn": 0.8, "winter": 0.5}


def season_at(t: float) -> str:
    month = time.localtime(t).tm_mon
    return ("winter", "winter", "spring", "spring", "spring", "summer", "summer", "summer", "autumn", "autumn",
            "autumn", "winter")[month - 1]


def daylight_at(t: float, latitude: float = LATITUDE) -> float:
    """Hours from sunrise to sunset on the day of ``t``."""
    declination = math.radians(23.44) * math.sin(2 * math.pi * (284 + time.localtime(t).tm_yday) / 365)
    x = max(-1.0, min(1.0, -math.tan(math.radians(latitude)) * math.tan(declination)))
    return round(2 * math.degrees(math.acos(x)) / 15, 1)
ACTIONS = ("plant", "water", "weed", "harvest")


def garden_weather(day: dict) -> str:
    """A real day's weather (Open-Meteo, M33) in the garden's words."""
    code = int(day.get("code") or 0)
    if (day.get("temp_min") is not None and day["temp_min"] <= 0) or code in (56, 57, 66, 67, 71, 73, 75, 77, 85, 86):
        return "frost"
    if (day.get("precip") or 0) >= 1.0 or code in (61, 63, 65, 80, 81, 82, 95, 96, 99):
        return "rain"
    if (day.get("wind") or 0) >= 35:
        return "dry wind"
    if code in (2, 3, 45, 48, 51, 53, 55):
        return "cloudy"
    return "sunny"


def _empty_bed() -> dict:
    return {"stage": "empty", "species": "", "age": 0, "water": 0.5, "weeds": 0.0, "health": 1.0}


class Garden:
    def __init__(self, path: Path | None, clock=time.time, seed: int = 28):
        self.path, self.clock = (Path(path) if path else None), clock
        self.state = None
        if self.path and self.path.exists():
            try:
                self.state = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self.state = None
        if self.state is None:
            self.state = {"seed": seed, "steps": 0, "started": self.clock(), "weather": "sunny",
                          "beds": [_empty_bed() for _ in range(COLS * ROWS)], "events": [], "harvested": 0,
                          "visits": 0}
            beds = self.state["beds"]
            for index, species in ((7, "sunflower"), (8, "poppy"), (15, "bean")):
                beds[index].update(stage="sprout", species=species, age=2)

    # ------------------------------------------------------------------ time

    def _rng(self, step: int) -> random.Random:
        return random.Random(self.state["seed"] * 100003 + step)

    def advance(self) -> list[str]:
        """Run the world up to now; what happened, in words."""
        due = int((self.clock() - self.state["started"]) // STEP)
        happened: list[str] = []
        while self.state["steps"] < due:
            happened += self._step()
        if happened:
            self.state["events"] = (self.state["events"] + happened)[-60:]
        self.save()
        return happened

    def _step(self) -> list[str]:
        step = self.state["steps"] = self.state["steps"] + 1
        rng = self._rng(step)
        notes: list[str] = []
        when = self.state["started"] + step * STEP
        season = season_at(when)
        if season != self.state.get("season"):
            if self.state.get("season"):
                notes.append(f"day {step // 4}: {season} came")
            self.state["season"] = season
        if step % 4 == 0:  # a new day's weather
            previous = self.state["weather"]
            real = self.state.get("real", {}).get(time.strftime("%Y-%m-%d", time.localtime(when)))
            weather = garden_weather(real) if real else previous if rng.random() < 0.55 and SEASON_WEATHER[season][WEATHER.index(previous)] else \
                rng.choices(WEATHER, SEASON_WEATHER[season])[0]
            self.state["weather"] = weather
            if weather != previous:
                notes.append(f"day {step // 4}: the weather turned {weather}")
        weather = self.state["weather"]
        beds = self.state["beds"]
        for index, bed in enumerate(beds):
            bed["water"] = min(1.0, max(0.0, bed["water"] + {"rain": 0.15, "cloudy": -0.02, "sunny": -0.05,
                                                                 "dry wind": -0.1, "frost": -0.01}[weather]))
            bed["weeds"] = min(1.0, bed["weeds"] + rng.uniform(0.0, 0.035) + (0.01 if weather == "rain" else 0.0))
            if bed["stage"] in ("empty", "dead"):
                continue
            thirst, choked = bed["water"] < 0.15, bed["weeds"] > 0.7
            drowned = bed["water"] > 0.95 and weather == "rain" and bed["stage"] in ("seed", "sprout")
            frozen = weather == "frost" and bed["stage"] in ("seed", "sprout")
            stress = (0.12 if thirst else 0.0) + (0.06 if choked else 0.0) + (0.04 if drowned else 0.0) \
                + (0.03 if frozen else 0.0)
            bed["health"] = round(min(1.0, max(0.0, bed["health"] - stress + (0.08 if not stress else 0.0))), 3)
            if bed["health"] <= 0.0:
                bed["stage"] = "dead"
                cause = ("of thirst" if thirst else "among the weeds" if choked else "in the frost" if frozen
                         else "in waterlogged soil")
                notes.append(f"bed {index} ({bed['species']}) died {cause}")
                continue
            if rng.random() >= SEASON_GROWTH[season]:
                continue  # it rests this step (autumn, winter)
            bed["age"] += 1
            stage = bed["stage"]
            if stage == "seed" and bed["age"] >= 3 and bed["water"] > 0.2 and weather != "frost":
                bed["stage"] = "sprout"
                notes.append(f"bed {index}: the {bed['species']} came up")
            elif stage == "sprout" and bed["age"] >= 10 and bed["health"] > 0.5:
                bed["stage"] = "flowering"
                notes.append(f"bed {index}: the {bed['species']} is in flower")
            elif stage == "flowering" and bed["age"] >= 22:
                bed["stage"] = "seeding"
                notes.append(f"bed {index}: the {bed['species']} went to seed")
            elif stage == "seeding":
                neighbours = [n for n in self._neighbours(index) if beds[n]["stage"] == "empty"]
                if neighbours and rng.random() < 0.15:
                    n = rng.choice(neighbours)
                    beds[n].update(stage="seed", species=bed["species"], age=0, health=1.0)
                    notes.append(f"bed {n}: the {bed['species']} from bed {index} sowed itself")
                if bed["age"] >= 34:
                    bed["stage"] = "dead"
                    notes.append(f"bed {index}: the {bed['species']} withered, its season over")
        return notes

    def set_real(self, place: dict, days: list[dict], now: dict | None = None) -> None:
        """M33: the real weather of a place; the garden's days follow it where it is known."""
        real = dict(self.state.get("real", {}))
        for day in days:
            if isinstance(day, dict) and isinstance(day.get("date"), str):
                real[day["date"]] = {k: day.get(k) for k in ("code", "sky", "temp_min", "temp_max", "precip", "wind")}
        self.state["real"] = dict(sorted(real.items())[-10:])
        self.state["place"] = {"name": str(place.get("name", ""))[:60], "lat": float(place.get("lat", LATITUDE))}
        if now:
            self.state["outside"] = {k: now.get(k) for k in ("time", "temp", "sky", "precip", "wind", "day")}
        self.save()

    @staticmethod
    def _neighbours(index: int) -> list[int]:
        col, row = index % COLS, index // COLS
        return [r * COLS + c for c, r in ((col - 1, row), (col + 1, row), (col, row - 1), (col, row + 1))
                if 0 <= c < COLS and 0 <= r < ROWS]

    # ------------------------------------------------------------------ Aether's hands

    def act(self, action: str, bed: int, species: str = "") -> str:
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r}; one of {', '.join(ACTIONS)}")
        if not 0 <= int(bed) < COLS * ROWS:
            raise ValueError(f"no bed {bed}; beds are 0..{COLS * ROWS - 1}")
        b = self.state["beds"][int(bed)]
        if action == "plant":
            species = species if species in SPECIES else ""
            if not species:
                raise ValueError(f"plant what? one of {', '.join(SPECIES)}")
            if b["stage"] not in ("empty", "dead"):
                return f"bed {bed} is not free ({b['stage']} {b['species']})"
            b.update(stage="seed", species=species, age=0, health=1.0)
            done = f"planted {species} in bed {bed}"
        elif action == "water":
            b["water"] = min(1.0, b["water"] + 0.4)
            done = f"watered bed {bed}"
        elif action == "weed":
            b["weeds"] = 0.0
            done = f"weeded bed {bed}"
        else:
            if b["stage"] not in ("flowering", "seeding", "dead"):
                return f"nothing to harvest in bed {bed}"
            if b["stage"] != "dead":
                self.state["harvested"] += 1
            b.update(_empty_bed() | {"water": b["water"], "weeds": b["weeds"]})
            done = f"cleared bed {bed}"
        self.state["events"] = (self.state["events"] + [f"Aether {done}"])[-60:]
        self.save()
        return done

    # ------------------------------------------------------------------ looking at it

    def describe(self) -> dict:
        beds = self.state["beds"]
        counts: dict[str, int] = {}
        for bed in beds:
            if bed["stage"] != "empty":
                key = f"{bed['stage']} {bed['species']}".strip()
                counts[key] = counts.get(key, 0) + 1
        needs = [i for i, b in enumerate(beds) if b["stage"] not in ("empty", "dead")
                 and (b["water"] < 0.25 or b["weeds"] > 0.5)]
        now = self.state["started"] + self.state["steps"] * STEP
        place = self.state.get("place") or {}
        outside = self.state.get("outside")
        return {"day": self.state["steps"] // 4, "weather": self.state["weather"], "season": season_at(now),
                "daylight": daylight_at(now, place.get("lat", LATITUDE)), "plants": counts,
                "place": place.get("name", ""), "outside": outside,
                "harvested": self.state["harvested"],
                "beds": [{"bed": i, "stage": b["stage"], "species": b["species"], "water": round(b["water"], 2),
                          "weeds": round(b["weeds"], 2), "health": round(b["health"], 2)}
                         for i, b in enumerate(beds) if b["stage"] != "empty" or b["weeds"] > 0.5],
                "needs_care": needs, "recent": self.state["events"][-8:]}

    def drawing(self) -> str:
        """The garden as drawing commands for ``Sight.Render`` (600×400)."""
        sky = {"sunny": "#9fd3f2", "cloudy": "#b8c2cc", "rain": "#7d8a99", "dry wind": "#e6d3a3", "frost": "#dfe9f3"}
        lines = [f"@bg {sky[self.state['weather']]}", "@rect 0 120 600 280 #7a5230"]
        if self.state["weather"] == "sunny":
            lines.append("@circle 540 50 28 #ffd23f")
        for i, b in enumerate(self.state["beds"]):
            x, y = 50 + (i % COLS) * 100, 160 + (i // COLS) * 62
            soil = "#5d3b1e" if b["water"] > 0.3 else "#a07850"
            lines.append(f"@rect {x - 40} {y - 22} 80 48 {soil}")
            for k in range(int(b["weeds"] * 6)):
                lines.append(f"@line {x - 34 + k * 13} {y + 24} {x - 30 + k * 13} {y + 10} 2 #6b8e23")
            colour = SPECIES.get(b["species"], "#888888")
            if b["stage"] == "seed":
                lines.append(f"@circle {x} {y + 12} 3 #3b2a14")
            elif b["stage"] == "sprout":
                lines += [f"@line {x} {y + 20} {x} {y} 3 #3c8d2f", f"@ellipse {x + 6} {y + 2} 7 4 #3c8d2f"]
            elif b["stage"] in ("flowering", "seeding"):
                lines += [f"@line {x} {y + 22} {x} {y - 12} 4 #2e7d32",
                          f"@circle {x} {y - 16} {10 if b['stage'] == 'flowering' else 6} "
                          f"{colour if b['stage'] == 'flowering' else '#8d6e63'}"]
            elif b["stage"] == "dead":
                lines.append(f"@line {x - 10} {y + 20} {x + 8} {y - 4} 3 #6d5d4b")
        season = season_at(self.state["started"] + self.state["steps"] * STEP)
        lines.append(f"@text 12 12 20 #222222 day {self.state['steps'] // 4}, {season}, {self.state['weather']}")
        return "\n".join(lines)

    def save(self) -> None:
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state))
            tmp.replace(self.path)
