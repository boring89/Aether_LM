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
    kind: str                 # "text" (lines) or "pixels" (image, M10)
    width: int
    height: int
    number: int               # increases whenever the picture may have changed
    lines: tuple[str, ...] = ()
    focus: str = ""           # the foreground app, when the driver knows it
    cursor: tuple[int, int] | None = None   # (x, y) of the text cursor, when there is one
    pointer: tuple[int, int] | None = None  # (x, y) of the mouse pointer, when the world has one
    timestamp: float = field(default_factory=time.time)
    image: bytes | None = None                # PNG bytes when kind == "pixels"

    def text(self) -> str:
        return "\n".join(line.rstrip() for line in self.lines)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["lines"] = list(self.lines)
        data["cursor"] = list(self.cursor) if self.cursor else None
        data["pointer"] = list(self.pointer) if self.pointer else None
        data["image"] = len(self.image) if self.image else None  # bytes stay out of JSON
        return data


def frame_from(raw: dict) -> Frame:
    cursor, pointer = raw.get("cursor"), raw.get("pointer")
    return Frame(kind="text", width=raw["width"], height=raw["height"], number=raw["frame"],
                 lines=tuple(raw["lines"]), focus=raw.get("app", ""),
                 cursor=tuple(cursor) if cursor else None, pointer=tuple(pointer) if pointer else None)


class Driver(Protocol):
    """What a world must offer to be driven through the HAL."""

    name: str

    def capture(self) -> Frame: ...
    def key(self, key: str) -> None: ...
    def type(self, text: str) -> None: ...
    def click(self, x: int, y: int) -> None: ...
    def move(self, dx: int, dy: int) -> tuple[int, int]: ...   # relative; returns where the pointer is
    def button(self) -> None: ...                              # click where the pointer is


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

    def move(self, dx: int, dy: int) -> tuple[int, int]:
        return tuple(self._call("hid.move", dx=dx, dy=dy)["pointer"])

    def button(self) -> None:
        self._call("hid.button")

    def deliver(self, sender: str, subject: str, body: str) -> None:
        """Bring a message into the world's Mail app (the host side of M8's inbound channel)."""
        self._call("world.deliver", sender=sender, subject=subject, body=body)

    def save_preview(self) -> dict:
        """What saving now would overwrite: {app, document, editor, on_disk}. Optional driver method."""
        return self._call("world.save_preview")


class SimulatedDriver:
    """An in-process world with the same desktop, for tests and dry runs.

    ``latency`` delays every operation; ``drop_rate`` makes input events get
    lost (the call succeeds, nothing happens), like a flaky device;
    ``pointer_noise`` scales each relative move by a random error (0.3 means
    up to ±30%), like mouse acceleration. They let the layers above be tested
    against imperfect hardware.
    """

    name = "simulated"

    def __init__(self, root: str | Path | None = None, width: int = 64, height: int = 20,
                 latency: float = 0.0, drop_rate: float = 0.0, seed: int | None = None,
                 pointer_noise: float = 0.0):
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
        self.pointer_noise = pointer_noise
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

    def move(self, dx: int, dy: int) -> tuple[int, int]:
        if self.pointer_noise:
            dx = round(dx * (1 + self._random.uniform(-self.pointer_noise, self.pointer_noise)))
            dy = round(dy * (1 + self._random.uniform(-self.pointer_noise, self.pointer_noise)))
        self._run(self.desktop.move, dx, dy, input_event=True)
        return tuple(self.desktop.pointer)

    def button(self) -> None:
        self._run(self.desktop.button, input_event=True)

    def deliver(self, sender: str, subject: str, body: str) -> None:
        self._run(self.desktop.deliver, sender, subject, body)  # not input: never dropped

    def save_preview(self) -> dict:
        return self._run(self.desktop.save_preview)
