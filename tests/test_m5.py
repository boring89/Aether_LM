"""M5 — Aether HAL: the body works the same whatever world is underneath.

The done criterion is "does not need to know the VM underneath". So the same
operator script runs, unchanged, against every driver.
"""

import json
import tempfile
import time
import unittest
from pathlib import Path

from helpers import wait_until
from test_m2 import Probe, RoleModel, call

from aether.app.application import Application
from aether.components.lm import ModelReply
from aether.core import AetherCore
from aether.habitat import Habitat, sandbox_available
from aether.hal import DeviceError, Frame, HabitatDriver, SimulatedDriver, build_devices, render
from aether.security import AuditLog, Operation, Policy, SecurityCore


def everything():
    return Policy().allow("*", Operation.EXEC, "*").allow("*", Operation.READ, "*")


class Operator:
    """Drives the desktop only through HAL capabilities; knows nothing about drivers."""

    def __init__(self, probe):
        self.probe = probe

    def do(self, capability, **params):
        result = self.probe.request(capability, params).wait(5)
        if not result.ok:
            raise AssertionError(f"{capability} failed: {result.code} {result.message}")
        return result.value

    def screen(self):
        return self.do("Screen.Capture")["screen"]

    def find(self, text):
        """(x, y) of ``text`` on screen, read from the numbered rows."""
        for row in self.screen().splitlines():
            number, _, line = row.partition("|")
            if text in line:
                return line.index(text), int(number)
        raise AssertionError(f"{text!r} not on screen")

    def write_note(self, text):
        self.do("Keyboard.Type", text=text)
        return self.do("Keyboard.Press", key="Ctrl+S")

    def open_file(self, name):
        x, y = self.find("Files")
        self.do("Mouse.Click", x=x, y=y)
        x, y = self.find(name)
        return self.do("Mouse.Click", x=x, y=y)


class DriverContract:
    """Mixed into one TestCase per driver: the body must behave the same."""

    def make_driver(self, root):  # pragma: no cover - overridden
        raise NotImplementedError

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "world"
        self.driver = self.make_driver(self.root)
        self.core = AetherCore(SecurityCore(everything(), audit=AuditLog()))
        for device in build_devices(self.driver):
            if device.tick_interval:
                device.tick_interval = 0.02
            self.core.register(device)
        self.probe = Probe("AetherLM", subscribe=("Screen.Changed",))
        self.core.register(self.probe)
        self.core.start()
        self.operator = Operator(self.probe)

    def tearDown(self):
        self.core.stop()
        self.cleanup_driver()
        self.tmp.cleanup()

    def cleanup_driver(self):
        pass

    def test_write_save_and_reopen_a_note(self):
        after_save = self.operator.write_note("hello HAL\nline two")
        self.assertIn("saved untitled.txt", after_save["screen"])

        self.operator.do("Keyboard.Press", key="Ctrl+N")
        self.operator.write_note("second")
        after_open = self.operator.open_file("untitled.txt")

        self.assertEqual(after_open["focus"], "Notes")
        self.assertIn("hello HAL", after_open["screen"])
        self.assertIn("line two_", after_open["screen"])

    def test_screen_changes_are_published(self):
        start = len(self.probe.received)
        self.operator.do("Keyboard.Type", text="x")
        self.assertTrue(wait_until(lambda: len(self.probe.received) > start))
        name, value = self.probe.received[-1]
        self.assertEqual(name, "Screen.Changed")
        self.assertEqual(value["focus"], "Notes")

    def test_device_errors_are_rejections(self):
        bad_key = self.probe.request("Keyboard.Press", {"key": "F13"}).wait(5)
        off_screen = self.probe.request("Mouse.Click", {"x": 500, "y": 0}).wait(5)
        negative = self.probe.request("Mouse.Click", {"x": -1, "y": 0})

        self.assertEqual(bad_key.code, "INVALID_KEY")
        self.assertEqual(off_screen.code, "OUT_OF_BOUNDS")
        self.assertEqual(negative.result.code, "INVALID_RANGE")  # schema, before any driver

    def test_click_on_visible_text(self):
        self.operator.write_note("x")
        result = self.operator.do("Mouse.ClickText", text="Files")
        self.assertEqual(result["focus"], "Files")
        opened = self.operator.do("Mouse.ClickText", text="untitled.txt")
        self.assertEqual(opened["focus"], "Notes")
        missing = self.probe.request("Mouse.ClickText", {"text": "Nowhere"}).wait(5)
        self.assertEqual(missing.code, "NOT_ON_SCREEN")

    def test_rows_are_numbered_for_pointing(self):
        screen = self.operator.screen()
        first = screen.splitlines()[0]
        self.assertTrue(first.startswith(" 0|") or first.startswith("0|"))
        self.assertIn("[Notes]", first)


class SimulatedDriverTest(DriverContract, unittest.TestCase):

    def make_driver(self, root):
        return SimulatedDriver(root)


@unittest.skipUnless(sandbox_available(), "needs macOS sandbox-exec")
class HabitatDriverTest(DriverContract, unittest.TestCase):

    def make_driver(self, root):
        self.habitat = Habitat(root)
        self.habitat.start()
        return HabitatDriver(self.habitat)

    def cleanup_driver(self):
        self.habitat.stop()


class SimulationTest(unittest.TestCase):

    def test_dropped_input_is_visible_and_verifying_recovers(self):
        driver = SimulatedDriver(drop_rate=0.5, seed=7)
        target = "verify"
        for char in target:
            # Act, then observe: retry a keystroke the screen does not show.
            for _ in range(20):
                before = driver.capture().text()
                driver.key(char)
                if driver.capture().text() != before:
                    break
        self.assertGreater(driver.dropped, 0)
        self.assertIn("verify_", driver.capture().text())

    def test_latency(self):
        driver = SimulatedDriver(latency=0.05)
        started = time.monotonic()
        driver.capture()
        self.assertGreaterEqual(time.monotonic() - started, 0.05)

    def test_frames_and_render(self):
        frame = Frame("text", 5, 2, 3, ("ab   ", "cd   "))
        self.assertEqual(frame.text(), "ab\ncd")
        self.assertEqual(render(frame), "0|ab\n1|cd")
        with self.assertRaises(DeviceError):
            SimulatedDriver().key("NotAKey")


class ApplicationBodyTest(unittest.TestCase):

    def test_chat_uses_the_body_and_internal_work_can_only_look(self):
        model = RoleModel(
            task_replies=[],
            chat_replies=[
                call("Screen__Capture"),
                call("Mouse__Click", x=0, y=0),
                call("Keyboard__Type", text="buy milk"),
                call("Keyboard__Press", key="Ctrl+S"),
                ModelReply("Saved a note."),
            ],
        )
        from aether.app.application import default_policy

        policy = default_policy()  # raw devices are not granted to chat by default since M7
        policy.allow("AetherLM", Operation.EXEC, "Keyboard.*", "Mouse.*")
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", body="simulated",
                              autonomy=True, policy=policy)
            with app:
                reply = app.chat("write 'buy milk' in Notes and save it", timeout=5)
                actions = list(app.ui.last_actions)
                internal = {c.name for c in app.cognition.capabilities() if c.provider in ("Screen", "Keyboard", "Mouse")}
                saved = app.driver.files.read("untitled.txt")["data"]

        offered = {t["function"]["name"] for t in model.chat_calls[0]["tools"]}
        self.assertTrue({"Screen__Capture", "Keyboard__Type", "Keyboard__Press", "Mouse__Click"} <= offered)
        self.assertEqual(reply, "Saved a note.")
        self.assertEqual(actions, ["Screen.Capture:COMPLETED", "Mouse.Click:COMPLETED",
                                   "Keyboard.Type:COMPLETED", "Keyboard.Press:COMPLETED"])
        self.assertEqual(internal, {"Screen.Capture"})
        import base64
        self.assertEqual(base64.b64decode(saved), b"buy milk")
        last_tool = json.loads(model.chat_calls[-1]["messages"][-1]["content"])
        self.assertIn("saved untitled.txt", last_tool["value"]["screen"])


if __name__ == "__main__":
    unittest.main()
