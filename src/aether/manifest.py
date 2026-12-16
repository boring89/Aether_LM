"""The module manifest (M43 S1): which package of ``aether`` belongs to which of the user's seven modules.

The split (12-15, docs/m43.md §1): Core, LM, Mind, Spine, IO, VE, Guard. This file moves no code. It says where
each package belongs, so that a new package has to be placed (a test fails otherwise), and which modules may be
swapped while she runs (S4: Spine, IO, VE and Mind; never Core or Guard, which change only at a full restart).
A package split between modules (``drives``) is listed under the module of its decisions, with the parts that
belong elsewhere named in ``PARTS``.
"""

from __future__ import annotations

MODULES = ("Core", "LM", "Mind", "Spine", "IO", "VE", "Guard")
SWAPPABLE = {"Mind", "Spine", "IO", "VE"}

PACKAGES: dict[str, str] = {
    # Core: the main loop, the bus, inner state, identity, and the glue around them
    "core": "Core", "app": "Core", "drives": "Core", "identity": "Core", "config": "Core", "infrastructure": "Core",
    "network": "Core", "main": "Core", "daemon": "Core", "hosting": "Core", "top": "Core", "dbutil": "Core",
    "textutil": "Core", "manifest": "Core", "updates": "Core", "components": "Core", "visitor": "Core", "examples": "Core", "maintenance": "Core",
    # LM: the language core on the G16, and reaching it
    "distributed": "LM",
    # Mind: memory, the knowledge map, the library, sleep's sorting, self-change proposals
    "mind": "Mind", "knowledge": "Mind", "library": "Mind", "selfmod": "Mind",
    # Spine: what learns
    "spine": "Spine",
    # IO: fixed senses and actions
    "perception": "IO", "sight": "IO", "eye": "IO", "hearing": "IO", "video": "IO", "body": "IO", "hal": "IO",
    "web": "IO",
    # VE: the VMs, the 3D world, the simulators
    "vm": "VE", "world": "VE", "sim": "VE", "habitat": "VE", "lab": "VE",
    # Guard: judging her, out of her reach
    "guard": "Guard", "security": "Guard", "evals": "Guard", "lineage": "Guard",
}

# modules inside a package that belong to another module than the package's
PARTS: dict[str, str] = {
    "drives.knowing": "Mind", "drives.memoir": "Mind",
    "components.memory": "Mind", "components.lm": "LM", "components.filesystem": "IO", "components.ui": "IO",
}


def module_of(name: str) -> str:
    """The module of ``aether.x.y`` (or ``x.y``): the most specific entry that names it."""
    parts = name.removeprefix("aether.").split(".")
    for k in range(len(parts), 1, -1):
        if ".".join(parts[:k]) in PARTS:
            return PARTS[".".join(parts[:k])]
    if parts[0] not in PACKAGES:
        raise KeyError(f"{name} is in no module: add it to aether.manifest")
    return PACKAGES[parts[0]]


def swappable(name: str) -> bool:
    return module_of(name) in SWAPPABLE
