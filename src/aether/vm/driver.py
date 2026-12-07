"""The VM as a HAL driver (M8 VM): a real X11 desktop in pixels.

Screens are PNG frames (``kind="pixels"``); text on them is read with
on-device OCR when something needs it (locating text to click, checking an
``expect``). Input goes through the guest agent's XTest calls (xdotool).
"""

from __future__ import annotations

import base64
from typing import Any

from ..hal.devices import DeviceError, Frame
from .machine import VirtualMachine, VMError


class VMDriver:
    name = "vm"

    def __init__(self, vm: VirtualMachine):
        self.vm = vm
        self.last: Frame | None = None  # with its pixels: published frames carry only the image's size

    def _call(self, op: str, **params) -> Any:
        try:
            return self.vm.call(op, **params)
        except VMError as exc:
            raise DeviceError(exc.code, str(exc)) from exc

    def capture(self) -> Frame:
        raw = self._call("display.capture")
        self.last = Frame(kind="pixels", width=raw["width"], height=raw["height"], number=raw["frame"],
                          focus=raw.get("focus", ""), pointer=tuple(raw["pointer"]) if raw.get("pointer") else None,
                          image=base64.b64decode(raw["png"]))
        return self.last

    def key(self, key: str) -> None:
        self._call("hid.key", key=key)

    def type(self, text: str) -> None:
        self._call("hid.type", text=text)

    def click(self, x: int, y: int) -> None:
        self._call("hid.click", x=x, y=y)

    def move(self, dx: int, dy: int) -> tuple[int, int]:
        return tuple(self._call("hid.move", dx=dx, dy=dy)["pointer"])

    def button(self) -> None:
        self._call("hid.button")

    # --- the world, from the host side (setup and checks, not the model) ---

    def launch(self, app: str, file: str | None = None) -> None:
        self._call("app.launch", app=app, **({"file": file} if file else {}))

    def read_file(self, path: str) -> str:
        return base64.b64decode(self._call("fs.read", path=path)["data"]).decode("utf-8", "replace")

    def write_file(self, path: str, text: str) -> None:
        self._call("fs.write", path=path, data=base64.b64encode(text.encode()).decode("ascii"))

    def list_files(self) -> list[str]:
        return [e for e in self._call("fs.list")["entries"] if not e.endswith("/")]
