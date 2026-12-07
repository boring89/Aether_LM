"""Body component: verified GUI actions for the model (M7).

The model asks for intent-level actions ("click Files", "type this"); the
Body plans the pointer trajectory, acts, verifies and retries. A failed
verification is a FAILED result with a reason, never a silent success.

M8 erase guard: saving is the only way the desktop changes what is on disk.
Before Ctrl+S, the Body asks the world what the save would overwrite. If it
would erase much of an existing document, the save is refused with
NEEDS_APPROVAL. Only ``Body.SaveErasing`` can do it: HIGH risk, so only
chat may request it (M3's may_escalate) and the user is asked each time;
internal identities such as the Operator are never offered it. A prompt-injected model can type and delete on screen, but
it cannot make the loss permanent on its own.
"""

from __future__ import annotations

import difflib

from ..core import AbstractComponent, Result, Schema, Status
from ..hal import KEYS, DeviceError, Driver
from ..hal.components import describe
from ..security import Risk
from .motor import Motor, VerifyError


def erased(before: str, after: str) -> int:
    """How many characters of ``before`` do not survive in ``after``."""
    kept = sum(block.size for block in difflib.SequenceMatcher(None, before, after, autojunk=False)
               .get_matching_blocks())
    return len(before) - kept


def destructive(before: str | None, after: str) -> bool:
    if not before:
        return False
    lost = erased(before, after)
    return lost > max(3, 0.5 * len(before))


class Body(AbstractComponent):
    hang_timeout = 300.0  # M15: its work can take minutes; the model and devices have their own timeouts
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
            Schema.struct(key=Schema(str, description=f"One character, or one of {', '.join(KEYS)}"), expect=expect,
                          times=Schema(int, minimum=1, maximum=200, optional=True,
                                       description="Press it this many times (default 1)")),
            "Press a key (e.g. Ctrl+S to save); verified. A save that would erase much of a document "
            "is refused (NEEDS_APPROVAL)",
            Risk.MEDIUM,
        )
        dmz.capability(
            "Body.SaveErasing",
            Schema.struct(document=Schema(str, description="The document being saved, as shown in the title")),
            "Save even though it erases much of the document on disk; needs the user's approval",
            Risk.HIGH,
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
                if params["key"] == "Ctrl+S":
                    refused = self._guard(name)
                    if refused is not None:
                        return refused
                times = params.get("times", 1)
                outcome = self.motor.press(params["key"], params.get("expect"), times)
                return self._done(name, f"pressed {params['key']}" + (f" x{times}" if times > 1 else ""), outcome)
            if name == "Body.SaveErasing":
                preview = self._preview()
                if preview is not None and preview["document"] != params["document"]:
                    return self._failed(name, "WRONG_DOCUMENT",
                                        f"the open document is {preview['document']}, not {params['document']}", 1)
                outcome = self.motor.press("Ctrl+S", "saved")
                return self._done(name, f"saved {params['document']} (erasing, approved)", outcome)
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

    def _preview(self) -> dict | None:
        preview = getattr(self.driver, "save_preview", None)
        return preview() if preview is not None else None

    def _guard(self, action: str) -> Result | None:
        preview = self._preview()
        if preview is None or preview["app"] != "Notes":
            return None  # a world without the preview op: no guard (documented limit)
        if destructive(preview["on_disk"], preview["editor"]):
            lost, total = erased(preview["on_disk"], preview["editor"]), len(preview["on_disk"])
            message = (f"saving would erase {lost} of {total} characters of {preview['document']}; "
                       f"refused. Only the user can allow that (Body.SaveErasing from chat, with approval)")
            return self._failed(action, "NEEDS_APPROVAL", message, 1)
        return None

    def _done(self, action: str, message: str, outcome: dict) -> Result:
        frame = outcome.pop("frame")
        self.push("Body.Acted", {"action": action, "ok": True, "attempts": outcome["attempts"], "detail": message})
        value = {**outcome, **describe(frame)}
        return Result.completed(source=self.name, message=message, value=value)

    def _failed(self, action: str, code: str, message: str, attempts: int) -> Result:
        self.push("Body.Acted", {"action": action, "ok": False, "attempts": attempts, "detail": message})
        return Result(Status.FAILED, code, message, self.name, value=describe(self.driver.capture()))
