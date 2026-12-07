"""Device components: Screen, Keyboard and Mouse over any HAL driver (M5).

They are ordinary components, so SecurityCore decides who may look and who
may act, budgets limit how fast, and the audit log records every input
action. Input actions answer with the screen as it is afterwards, so a model
can act and observe in one step.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .devices import KEYS, DeviceError, Driver, Frame

_READ: OrderedDict[str, list[tuple[str, int, int, int]]] = OrderedDict()


def read_pixels(frame: Frame) -> list[tuple[str, int, int, int]]:
    """Text on a pixel frame as (text, left, centre y, width) in pixels, via on-device OCR (M10).

    Cached by image content, so act-then-verify loops do not OCR the same picture twice.
    """
    if frame.kind != "pixels" or not frame.image:
        raise DeviceError("UNSUPPORTED", "reading pixels needs a pixel frame")
    key = hashlib.sha1(frame.image).hexdigest()
    if key in _READ:
        _READ.move_to_end(key)
        return _READ[key]
    import tempfile
    from pathlib import Path

    from ..perception.vision import PerceptionError, VisionKit

    with tempfile.TemporaryDirectory(prefix="aether-read-") as tmp:
        path = Path(tmp) / "frame.png"
        path.write_bytes(frame.image)
        try:
            lines = VisionKit().ocr(path, ("en-US", "zh-Hant"))
        except PerceptionError as exc:
            raise DeviceError(exc.code, str(exc)) from exc
    words = [(l.text, round(l.x * frame.width), round((l.y + l.h / 2) * frame.height), round(l.w * frame.width))
             for l in lines if l.confidence >= 0.3]
    _READ[key] = words
    while len(_READ) > 32:
        _READ.popitem(last=False)
    return words


def frame_text(frame: Frame) -> str:
    """What a frame says: its lines, or the OCR'd text of a pixel frame."""
    if frame.kind == "pixels":
        return "\n".join(text for text, *_ in read_pixels(frame))
    return frame.text()


def render(frame: Frame) -> str:
    """Screen text with row numbers, so a model can read off click coordinates."""
    if frame.kind == "pixels":
        return "\n".join(f"({x},{y}) {text}" for text, x, y, _ in read_pixels(frame))
    width = len(str(frame.height - 1))
    rows = [f"{y:>{width}}|{line.rstrip()}" for y, line in enumerate(frame.lines)]
    return "\n".join(rows)


def describe(frame: Frame) -> dict:
    if frame.kind == "pixels":
        return {"screen": render(frame), "width": frame.width, "height": frame.height, "frame": frame.number,
                "focus": frame.focus, "pointer": list(frame.pointer) if frame.pointer else None,
                "note": "pixel screen read by OCR: (x,y) is the left edge and vertical centre of each text"}
    return {
        "screen": render(frame),
        "width": frame.width,
        "height": frame.height,
        "frame": frame.number,
        "focus": frame.focus,
        "cursor": list(frame.cursor) if frame.cursor else None,
        "note": "row number, then '|', then the row; x is the column within the row (0-based); "
                "'_' at the cursor position is the drawn cursor, not text",
    }


class _Device(AbstractComponent):

    def __init__(self, driver: Driver):
        super().__init__()
        self.driver = driver

    def on_request(self, name, params):
        try:
            return self.handle(name, params)
        except DeviceError as exc:
            self._error_count += 1
            return self.reject(exc.code, str(exc))

    def handle(self, name, params):  # pragma: no cover - overridden
        return super().on_request(name, params)

    def after(self, message: str) -> Result:
        return Result.completed(source=self.name, message=message, value=describe(self.driver.capture()))


class Screen(_Device):
    name = "Screen"
    tick_interval = 0.25

    def __init__(self, driver: Driver):
        super().__init__(driver)
        self._last = -1

    def define(self, dmz):
        dmz.current("Screen.Current.Frame", Schema(dict), "The latest frame (text screen for now)")
        dmz.event("Screen.Changed", Schema.struct(frame=int, focus=str), "The picture changed")
        dmz.current("Screen.Current.Info", Schema(dict), "Driver and geometry")
        dmz.capability("Screen.Capture", None, "Look at the screen (rows are numbered)", Risk.LOW)

    def on_initialize(self):
        frame = self.driver.capture()
        self.push("Screen.Current.Info", {"driver": self.driver.name, "kind": frame.kind,
                                          "width": frame.width, "height": frame.height})
        self._publish(frame)

    def tick(self):
        try:
            frame = self.driver.capture()
        except DeviceError as exc:
            self._error_count += 1
            self.log.warning("capture failed: %s", exc)
            return
        if frame.number != self._last:
            self._publish(frame)

    def _publish(self, frame: Frame) -> None:
        self._last = frame.number
        self.push("Screen.Current.Frame", frame.as_dict())
        self.push("Screen.Changed", {"frame": frame.number, "focus": frame.focus})

    def handle(self, name, params):
        if name == "Screen.Capture":
            return Result.completed(source=self.name, value=describe(self.driver.capture()))
        return AbstractComponent.on_request(self, name, params)


class Keyboard(_Device):
    name = "Keyboard"

    def define(self, dmz):
        dmz.capability(
            "Keyboard.Press",
            Schema.struct(key=Schema(str, description=f"One character, or one of {', '.join(KEYS)}")),
            "Press one key; returns the screen afterwards",
            Risk.MEDIUM,
        )
        dmz.capability(
            "Keyboard.Type",
            Schema.struct(text=Schema(str, description="Text to type; newline presses Enter")),
            "Type text; returns the screen afterwards",
            Risk.MEDIUM,
        )

    def handle(self, name, params):
        if name == "Keyboard.Press":
            self.driver.key(params["key"])
            return self.after(f"pressed {params['key']}")
        if name == "Keyboard.Type":
            self.driver.type(params["text"])
            return self.after(f"typed {len(params['text'])} characters")
        return AbstractComponent.on_request(self, name, params)


class Mouse(_Device):
    name = "Mouse"

    def define(self, dmz):
        dmz.capability(
            "Mouse.Click",
            Schema.struct(x=Schema(int, minimum=0, description="Column"), y=Schema(int, minimum=0, description="Row")),
            "Click at a screen position; returns the screen afterwards",
            Risk.MEDIUM,
        )
        dmz.capability(
            "Mouse.ClickText",
            Schema.struct(
                text=Schema(str, description="Visible text to click, e.g. a tab name or a file name"),
                occurrence=Schema(int, minimum=1, optional=True, description="Which match, from the top; default 1"),
            ),
            "Click on text that is visible on the screen; returns the screen afterwards",
            Risk.MEDIUM,
        )

    def handle(self, name, params):
        if name == "Mouse.Click":
            self.driver.click(params["x"], params["y"])
            return self.after(f"clicked ({params['x']}, {params['y']})")
        if name == "Mouse.ClickText":
            x, y = locate(self.driver.capture(), params["text"], params.get("occurrence", 1))
            self.driver.click(x, y)
            return self.after(f"clicked {params['text']!r} at ({x}, {y})")
        return AbstractComponent.on_request(self, name, params)


def locate(frame: Frame, text: str, occurrence: int = 1) -> tuple[int, int]:
    """Where the n-th ``text`` appears: (column, row) on a text frame, the pixel centre on a pixel frame."""
    needle = text.strip()
    if not needle:
        raise DeviceError("INVALID_TEXT", "text is empty")
    seen = 0
    if frame.kind == "pixels":
        for line, left, y, width in read_pixels(frame):
            start = line.find(needle)
            while start != -1:
                seen += 1
                if seen == occurrence:
                    return round(left + width * (start + len(needle) / 2) / max(1, len(line))), y
                start = line.find(needle, start + 1)
        raise DeviceError("NOT_ON_SCREEN", f"{needle!r} is not visible on the screen")
    if frame.kind != "text":
        raise DeviceError("UNSUPPORTED", "finding text needs a text or pixel frame")
    for y, line in enumerate(frame.lines):
        start = line.find(needle)
        while start != -1:
            seen += 1
            if seen == occurrence:
                return start, y
            start = line.find(needle, start + 1)
    raise DeviceError("NOT_ON_SCREEN", f"{needle!r} is not visible on the screen")


def build_devices(driver: Driver) -> list[AbstractComponent]:
    """The body for one world: register these with Core."""
    return [Screen(driver), Keyboard(driver), Mouse(driver)]
