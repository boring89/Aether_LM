"""Body component: verified GUI actions for the model (M7).

The model asks for intent-level actions ("click Files", "type this"); the
Body plans the pointer trajectory, acts, verifies and retries. A failed
verification is a FAILED result with a reason, never a silent success.
"""

from __future__ import annotations

from ..core import AbstractComponent, Result, Schema, Status
from ..hal import KEYS, DeviceError, Driver
from ..hal.components import describe
from ..security import Risk
from .motor import Motor, VerifyError


class Body(AbstractComponent):
    name = "Body"

    def __init__(self, driver: Driver, motor: Motor | None = None):
        super().__init__()
        self.driver = driver
        self.motor = motor or Motor(driver)

    def define(self, dmz):
        expect = Schema(str, optional=True, description="Text that must be on screen afterwards")
        dmz.capability(
            "Body.ClickText",
            Schema.struct(text=Schema(str, description="Visible text to click (a tab, a file name, a button)"),
                          occurrence=Schema(int, minimum=1, optional=True), expect=expect),
            "Move the pointer to visible text and click it; verified, retried if lost",
            Risk.MEDIUM,
        )
        dmz.capability(
            "Body.Type",
            Schema.struct(text=Schema(str, description="Text to type; newline presses Enter")),
            "Type text into the focused app; every keystroke is verified",
            Risk.MEDIUM,
        )
        dmz.capability(
            "Body.Press",
            Schema.struct(key=Schema(str, description=f"One character, or one of {', '.join(KEYS)}"), expect=expect),
            "Press a key (e.g. Ctrl+S to save); verified",
            Risk.MEDIUM,
        )
        dmz.capability(
            "Body.MoveTo",
            Schema.struct(x=Schema(int, minimum=0), y=Schema(int, minimum=0)),
            "Move the pointer to a position without clicking",
            Risk.LOW,
        )
        dmz.event("Body.Acted", Schema.struct(action=str, ok=bool, attempts=int, detail=str),
                  "A body action finished (or failed verification)")

    def on_request(self, name, params):
        try:
            if name == "Body.ClickText":
                outcome = self.motor.click_text(params["text"], params.get("occurrence", 1), params.get("expect"))
                return self._done(name, f"clicked {params['text']!r}", outcome)
            if name == "Body.Type":
                outcome = self.motor.type(params["text"])
                return self._done(name, f"typed {len(params['text'])} characters", outcome)
            if name == "Body.Press":
                outcome = self.motor.press(params["key"], params.get("expect"))
                return self._done(name, f"pressed {params['key']}", outcome)
            if name == "Body.MoveTo":
                trajectory = self.motor.move_to(params["x"], params["y"])
                if not trajectory.reached:
                    return self._failed(name, "VERIFY_FAILED", "pointer did not reach the target", 1)
                return Result.completed(source=self.name, message=f"pointer at {trajectory.target}",
                                        value={"steps": trajectory.steps, "path": trajectory.points})
        except VerifyError as exc:
            return self._failed(name, "VERIFY_FAILED", str(exc), exc.attempts)
        except DeviceError as exc:
            return self._failed(name, exc.code, str(exc), 1)
        return super().on_request(name, params)

    def _done(self, action: str, message: str, outcome: dict) -> Result:
        frame = outcome.pop("frame")
        self.push("Body.Acted", {"action": action, "ok": True, "attempts": outcome["attempts"], "detail": message})
        value = {**outcome, **describe(frame)}
        return Result.completed(source=self.name, message=message, value=value)

    def _failed(self, action: str, code: str, message: str, attempts: int) -> Result:
        self.push("Body.Acted", {"action": action, "ok": False, "attempts": attempts, "detail": message})
        return Result(Status.FAILED, code, message, self.name, value=describe(self.driver.capture()))
