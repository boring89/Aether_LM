"""Aether HAL: device interfaces and drivers (M5).

Everything above the HAL sees three devices: a Display it can capture, a
Keyboard and a Pointer. Which world they belong to (the sandboxed habitat, an
in-process simulation, later a VM or real hardware) is the driver's business.

A Frame is the unit of perception. Today frames are text (``lines``); a
pixel driver will fill ``pixels`` instead, and consumers check ``kind``.
"""

from __future__ import annotations

import random
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol


class DeviceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


KEYS = ("Enter", "Backspace", "Ctrl+S", "Ctrl+N")  # plus any single character


@dataclass(frozen=True)
class Frame:
    kind: str                 # "text" (lines) or, later, "pixels"
    width: int
    height: int
    number: int               # increases whenever the picture may have changed
    lines: tuple[str, ...] = ()
    focus: str = ""           # the foreground app, when the driver knows it
    cursor: tuple[int, int] | None = None   # (x, y) of the text cursor, when there is one
    timestamp: float = field(default_factory=time.time)

    def text(self) -> str:
        return "\n".join(line.rstrip() for line in self.lines)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["lines"] = list(self.lines)
        data["cursor"] = list(self.cursor) if self.cursor else None
        return data


def frame_from(raw: dict) -> Frame:
    cursor = raw.get("cursor")
    return Frame("text", raw["width"], raw["height"], raw["frame"], tuple(raw["lines"]), raw.get("app", ""),
                 tuple(cursor) if cursor else None)


class Driver(Protocol):
    """What a world must offer to be driven through the HAL."""

    name: str

    def capture(self) -> Frame: ...
    def key(self, key: str) -> None: ...
    def type(self, text: str) -> None: ...
    def click(self, x: int, y: int) -> None: ...


def check_key(key: str) -> None:
    if not (key in KEYS or (isinstance(key, str) and len(key) == 1 and key.isprintable())):
        raise DeviceError("INVALID_KEY", f"unknown key {key!r}; use a single character or one of {list(KEYS)}")


# ----------------------------------------------------------------------
# Drivers
# ----------------------------------------------------------------------

class HabitatDriver:
    """The sandboxed habitat's virtual screen, keyboard and mouse (M4)."""

    name = "habitat"

    def __init__(self, habitat):
        self.habitat = habitat

    def _call(self, op: str, **params) -> Any:
        from aether.habitat import HabitatError

        try:
            return self.habitat.call(op, **params)
        except HabitatError as exc:
            raise DeviceError(exc.code, str(exc)) from exc

    def capture(self) -> Frame:
        return frame_from(self._call("display.capture"))

    def key(self, key: str) -> None:
        check_key(key)
        self._call("hid.key", key=key)

    def type(self, text: str) -> None:
        self._call("hid.type", text=text)

    def click(self, x: int, y: int) -> None:
        self._call("hid.click", x=x, y=y)


class SimulatedDriver:
    """An in-process world with the same desktop, for tests and dry runs.

    ``latency`` delays every operation; ``drop_rate`` makes input events get
    lost (the call succeeds, nothing happens), like a flaky device. Both let
    the layers above be tested against imperfect hardware.
    """

    name = "simulated"

    def __init__(self, root: str | Path | None = None, width: int = 64, height: int = 20,
                 latency: float = 0.0, drop_rate: float = 0.0, seed: int | None = None):
        from aether.habitat.server import Desktop, Fault, Files

        self._fault = Fault
        if root is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="aether-sim-")
            root = self._tmp.name
        Path(root).mkdir(parents=True, exist_ok=True)
        self.files = Files(str(root), quota=64 * 2**20)
        self.desktop = Desktop(self.files, width, height)
        self.latency = latency
        self.drop_rate = drop_rate
        self._random = random.Random(seed)
        self._lock = threading.Lock()
        self.dropped = 0

    def _run(self, fn, *args, input_event: bool = False):
        if self.latency:
            time.sleep(self.latency)
        with self._lock:
            if input_event and self.drop_rate and self._random.random() < self.drop_rate:
                self.dropped += 1
                return None
            try:
                return fn(*args)
            except self._fault as exc:
                raise DeviceError(exc.code, str(exc)) from exc

    def capture(self) -> Frame:
        return frame_from(self._run(self.desktop.capture))

    def key(self, key: str) -> None:
        check_key(key)
        self._run(self.desktop.key, key, input_event=True)

    def type(self, text: str) -> None:
        for char in text:  # per character, so drops behave like a real keyboard
            self._run(self.desktop.key, "Enter" if char == "\n" else char, input_event=True)

    def click(self, x: int, y: int) -> None:
        self._run(self.desktop.click, x, y, input_event=True)
