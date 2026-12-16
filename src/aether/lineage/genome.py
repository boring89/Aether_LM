"""Aether's genome (M25): the numbers that shape its temperament.

They are parameters of the drives (M22, M24): how fast needs grow and how long
Aether waits before it acts on them. Nothing about governance is in the genome:
no policy, no risk level, no threshold of the security core. A child can be more
restless or more of a dreamer than its parent; it cannot be less governed.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from pathlib import Path

# trait: (default, lowest, highest, whole number?)
TRAITS: dict[str, tuple[float, float, float, bool]] = {
    "social_halflife_h": (12.0, 4.0, 48.0, False),       # how soon it misses company
    "curiosity_halflife_h": (6.0, 1.0, 24.0, False),     # how long a surprise stays on its mind
    "rest_halflife_h": (16.0, 8.0, 36.0, False),         # how long it stays fresh
    "idle_before_reflecting": (600.0, 120.0, 7200.0, False),
    "idle_before_sleep": (1800.0, 600.0, 4 * 3600.0, False),
    "away_before_note": (8 * 3600.0, 2 * 3600.0, 48 * 3600.0, False),
    "dreams_per_sleep": (3, 0, 5, True),  # 12-16: the default 2 → 3, the user's yes to a longer sleep
    "lessons_per_goal": (3, 1, 8, True),
    "reading_every": (3600.0, 600.0, 4 * 3600.0, False),  # M27: how often it reads when alone (M30: hourly)
}


def default() -> dict:
    return {name: spec[0] for name, spec in TRAITS.items()}


def clean(genome: dict) -> dict:
    """Only known traits, inside their bounds: a genome file is data, never trusted."""
    result = default()
    for name, (_, lo, hi, whole) in TRAITS.items():
        value = genome.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            value = max(lo, min(hi, value))
            result[name] = int(round(value)) if whole else round(float(value), 3)
    return result


def path(data: Path) -> Path:
    return Path(data) / "mind" / "genome.json"


def load(data: Path) -> dict:
    try:
        return clean(json.loads(path(data).read_text()))
    except (OSError, ValueError, AttributeError):
        return default()


def save(data: Path, genome: dict) -> dict:
    genome = clean(genome)
    target = path(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(genome, indent=1, sort_keys=True))
    tmp.replace(target)
    return genome


def digest(genome: dict) -> str:
    return hashlib.sha256(json.dumps(clean(genome), sort_keys=True).encode()).hexdigest()


def mutate(genome: dict, rng: random.Random, rate: float = 0.25) -> dict:
    """Each trait is scaled by a log-normal factor (whole-number traits step by one now and then)."""
    child = {}
    for name, (_, lo, hi, whole) in TRAITS.items():
        value = genome.get(name, TRAITS[name][0])
        if whole:
            value += rng.choice((-1, 0, 0, 1)) if rng.random() < 2 * rate else 0
        else:
            value *= math.exp(rng.gauss(0.0, rate))
        child[name] = value
    return clean(child)


def differences(parent: dict, child: dict) -> dict:
    return {name: [parent[name], child[name]] for name in TRAITS if parent[name] != child[name]}


def apply(drives, genome: dict) -> None:
    """Give a Drives component the temperament in ``genome``."""
    genome = clean(genome)
    drives.social_rate = math.log(2) / (genome["social_halflife_h"] * 3600)
    drives.curiosity_halflife = genome["curiosity_halflife_h"] * 3600
    drives.rest_halflife_h = genome["rest_halflife_h"]
    drives.idle_before_reflecting = genome["idle_before_reflecting"]
    drives.idle_before_sleep = genome["idle_before_sleep"]
    drives.away_before_note = genome["away_before_note"]
    drives.dreams_per_sleep = genome["dreams_per_sleep"]
    drives.lessons_per_goal = genome["lessons_per_goal"]
    drives.reading_every = genome["reading_every"]
    drives.genome = genome
