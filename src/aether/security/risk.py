"""Risk levels of capabilities (M3)."""

from __future__ import annotations

from enum import IntEnum


class Risk(IntEnum):
    LOW = 0        # read-only, inside Aether's own space
    MEDIUM = 1     # changes something, can be undone
    HIGH = 2       # hard to undo or affects the outside: needs the user's approval every time
    CRITICAL = 3   # changes Safety itself or leaves the sandbox: never available to a component

    def __str__(self) -> str:
        return self.name
