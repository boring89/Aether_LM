"""M6 — Aether Eye: continuous perception of the screen."""

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path

from helpers import wait_until
from test_m2 import Probe, RoleModel, call

from aether.app.application import Application
from aether.components.lm import ModelReply
from aether.components.tasks import TaskStatus
from aether.core import AetherCore
from aether.eye import Eye, TextScreenAnalyzer, diff, status_importance
from aether.habitat import Habitat, sandbox_available
from aether.hal import HabitatDriver, SimulatedDriver, build_devices
from aether.security import AuditLog, Operation, Policy, SecurityCore


def everything():
    return Policy().allow("*", Operation.EXEC, "*").allow("*", Operation.READ, "*")


class AnalyzerTest(unittest.TestCase):

    def setUp(self):
        self.driver = SimulatedDriver(width=40, height=10)
        self.analyzer = TextScreenAnalyzer()

    def scene(self):
        return self.analyzer.analyze(self.driver.capture())

    def test_reads_the_desktop(self):
        self.driver.type("snake_case_name\nsecond")
        scene = self.scene()
        self.assertEqual((scene.app, scene.title, scene.status), ("Notes", "untitled.txt", "ready"))
        self.assertEqual(scene.body, ("snake_case_name", "second"))  # cursor removed, underscores kept
        tabs = [(e.text, e.x, e.selected) for e in scene.elements if e.kind == "tab"]
        self.assertEqual(tabs, [("Notes", 1, True), ("Files", 9, False), ("Mail", 17, False)])

        self.driver.key("Ctrl+S")
        self.driver.files.write("b.txt", base64.b64encode(b"x").decode())
        self.driver.click(9, 0)
        files = self.scene()
        self.assertEqual(files.app, "Files")
        self.assertEqual(files.files(), ["b.txt", "untitled.txt"])
        self.assertIsNone(files.cursor)

    def test_changes_and_importance(self):
        first = self.scene()
        self.driver.type("hi")
        typed = self.scene()
        self.driver.key("Ctrl+S")
        saved = self.scene()
        self.driver.files.quota = 1
        self.driver.type(" more text")
        self.driver.key("Ctrl+S")
        failed = self.scene()

        self.assertEqual([c.kind for c in diff(None, first)], ["app"])
        self.assertEqual([(c.kind, c.importance) for c in diff(first, typed)], [("content", 0.1)])
        self.assertEqual([(c.kind, c.importance) for c in diff(typed, saved)], [("status", 0.5)])
        error = [c for c in diff(saved, failed) if c.kind == "status"][0]
        self.assertEqual(error.importance, 0.9)
        self.assertIn("could not save", error.summary)
        self.assertEqual(status_importance("ready"), 0.2)

    def test_files_appearing_without_input_are_a_new_frame(self):
        self.driver.click(9, 0)
        before = self.driver.capture()
        self.driver.files.write("new.txt", base64.b64encode(b"x").decode())
        after = self.driver.capture()
        self.assertGreater(after.number, before.number)
        change = diff(self.analyzer.analyze(before), self.analyzer.analyze(after))
        self.assertEqual([(c.kind, c.detail["added"]) for c in change], [("files", ["new.txt"])])


class PerceptionTest(unittest.TestCase):

    def run_world(self, driver, script):
        core = AetherCore(SecurityCore(everything(), audit=AuditLog()))
        devices = build_devices(driver)
        eye = Eye()
        for device in devices:
            if device.tick_interval:
                device.tick_interval = 0.02
            core.register(device)
        core.register(eye)
        probe = Probe("Watcher", subscribe=("Eye.Event",))
        core.register(probe)
        with core:
            script(probe)
            time.sleep(0.15)
            described = probe.request("Eye.Describe").wait(2).value
            history = probe.request("Eye.History", {"min_importance": 0.0}).wait(2).value
            frames = probe.request("Eye.Frames", {"limit": 2}).wait(2).value
        return eye, probe, described, history, frames

    def script(self, probe):
        for capability, params in (
            ("Keyboard.Type", {"text": "meeting at 3"}),
            ("Keyboard.Press", {"key": "Ctrl+S"}),
            ("Mouse.ClickText", {"text": "Files"}),
        ):
            probe.request(capability, params).wait(5)
            time.sleep(0.08)  # let the screen tick between actions

    def check(self, eye, probe, described, history, frames):
        events = [v["summary"] for n, v in probe.received]
        self.assertIn("status: saved untitled.txt", events)
        self.assertIn("switched to Files", events)
        self.assertFalse(any(v["kind"] == "content" for _, v in probe.received))  # typing is below the bar
        self.assertIn("content", [c["kind"] for c in history])                   # but it is in the timeline
        self.assertIn("App: Files", described)
        self.assertIn("untitled.txt", described)
        self.assertIn("Recently:", described)
        self.assertEqual(len(frames), 2)
        self.assertGreaterEqual(len(eye.buffer), 3)

    def test_simulated_world(self):
        self.check(*self.run_world(SimulatedDriver(), self.script))

    @unittest.skipUnless(sandbox_available(), "needs macOS sandbox-exec")
    def test_habitat_world(self):
        with tempfile.TemporaryDirectory() as tmp:
            habitat = Habitat(Path(tmp) / "world")
            habitat.start()
            try:
                self.check(*self.run_world(HabitatDriver(habitat), self.script))
            finally:
                habitat.stop()


class AttentionOnScreenTest(unittest.TestCase):

    def test_an_error_on_screen_becomes_a_task(self):
        model = RoleModel(
            task_replies=[
                call("Eye__Describe"),
                call("Memory__Store", text="Notes 存檔失敗：磁碟配額不足。", kind="event"),
                ModelReply("recorded the save failure"),
            ],
            chat_replies=[],
        )
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", autonomy=True, body="simulated")
            for component in app.core.components.all():
                if component.tick_interval:
                    component.tick_interval = min(component.tick_interval, 0.05)
            with app:
                app.driver.files.quota = 1
                app.driver.type("too much text")
                app.driver.key("Ctrl+S")
                self.assertTrue(wait_until(lambda: any(
                    r.status == TaskStatus.COMPLETED for r in app.tasks.store.list()), timeout=5))
                task = app.tasks.store.list()[0]

        self.assertEqual(task.source, "Eye.Event")
        self.assertIn("could not save", task.goal)
        seen = json.loads(model.task_calls[1]["messages"][-1]["content"])["value"]
        self.assertIn("could not save", seen)
        offered = {t["function"]["name"] for t in model.task_calls[0]["tools"]}
        self.assertIn("Eye__Describe", offered)
        self.assertNotIn("Keyboard__Type", offered)


if __name__ == "__main__":
    unittest.main()
