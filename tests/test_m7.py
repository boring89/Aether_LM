"""M7 — Aether Body: reliable GUI operation on imperfect hardware."""

import base64
import random
import tempfile
import unittest
from pathlib import Path

from helpers import wait_until
from test_m2 import Probe, RoleModel, call

from aether.app.application import Application
from aether.body import PID, Body, Motor, VerifyError
from aether.components.lm import ModelReply
from aether.core import AetherCore
from aether.habitat import Habitat, sandbox_available
from aether.hal import DeviceError, Frame, HabitatDriver, SimulatedDriver
from aether.hal.components import locate
from aether.security import AuditLog, Operation, Policy, SecurityCore


def noisy(seed, drop=0.15, noise=0.35):
    return SimulatedDriver(drop_rate=drop, pointer_noise=noise, seed=seed)


class PIDTest(unittest.TestCase):

    def test_single_axis_converges_and_is_bounded(self):
        pid, position, outputs = PID(limit=5), 0.0, []
        for _ in range(40):
            output = pid.step(30 - position)
            outputs.append(output)
            position += round(output)
        self.assertEqual(round(position), 30)
        self.assertLessEqual(max(abs(o) for o in outputs), 5)

    def test_pointer_reaches_every_target_despite_noise_and_drops(self):
        rng = random.Random(0)
        steps = []
        for trial in range(60):
            driver = noisy(seed=trial)
            motor = Motor(driver)
            target = (rng.randrange(64), rng.randrange(20))
            trajectory = motor.move_to(*target)
            self.assertTrue(trajectory.reached, (trial, target, trajectory.points[-5:]))
            self.assertEqual(driver.capture().pointer, target)
            steps.append(trajectory.steps)
        self.assertLess(sum(steps) / len(steps), 20)

    def test_trajectory_moves_in_bounded_steps(self):
        motor = Motor(SimulatedDriver(), max_speed=6)
        trajectory = motor.move_to(0, 0)
        jumps = [max(abs(b[0] - a[0]), abs(b[1] - a[1])) for a, b in zip(trajectory.points, trajectory.points[1:])]
        self.assertLessEqual(max(jumps), 6)
        self.assertGreater(len(jumps), 3)  # a path, not a teleport


class ReliabilityTest(unittest.TestCase):
    """The done criterion: GUI operations complete reliably on flaky hardware."""

    TRIALS = 40
    NOTE = "meet at 3pm"

    def raw(self, driver):
        """What the model could do with raw devices: act, never check."""
        driver.type(self.NOTE)
        driver.key("Ctrl+S")
        frame = driver.capture()
        x, y = locate(frame, "Files")
        driver.click(x, y)
        x, y = locate(driver.capture(), "untitled.txt")
        driver.click(x, y)

    def verified(self, driver):
        motor = Motor(driver)
        motor.type(self.NOTE)
        motor.press("Ctrl+S", expect="saved")
        motor.click_text("Files", expect="click a file")
        motor.click_text("untitled.txt", expect="Notes - untitled.txt")

    def succeeded(self, driver):
        saved = driver.files.stat("untitled.txt")["is_file"] and \
            base64.b64decode(driver.files.read("untitled.txt")["data"]).decode() == self.NOTE
        frame = driver.capture()
        return saved and frame.focus == "Notes" and self.NOTE in frame.text()

    def rate(self, procedure):
        wins = 0
        for trial in range(self.TRIALS):
            driver = noisy(seed=1000 + trial)
            try:
                procedure(driver)
            except (DeviceError, VerifyError):
                continue
            wins += self.succeeded(driver)
        return wins / self.TRIALS

    def test_verified_actions_are_reliable_where_raw_ones_are_not(self):
        raw, verified = self.rate(self.raw), self.rate(self.verified)
        print(f"\n  success on a world dropping 15% of input: raw {raw:.0%}, Body {verified:.0%}")
        self.assertGreaterEqual(verified, 0.95)
        self.assertLess(raw, 0.5)


class BodyComponentTest(unittest.TestCase):

    def run_body(self, driver, script):
        core = AetherCore(SecurityCore(Policy().allow("*", Operation.EXEC, "*").allow("*", Operation.READ, "*"),
                                       audit=AuditLog()))
        core.register(Body(driver))
        probe = Probe("AetherLM", subscribe=("Body.Acted",))
        core.register(probe)
        with core:
            results = script(probe)
            wait_until(lambda: len(probe.received) >= sum(1 for r in results if r is not None) - 1)
        return results, probe

    def test_actions_failures_and_events(self):
        def script(probe):
            ask = lambda name, **p: probe.request(name, p).wait(5)  # noqa: E731
            return [
                ask("Body.Type", text="hello"),
                ask("Body.Press", key="Ctrl+S", expect="saved"),
                ask("Body.ClickText", text="Files", expect="untitled.txt"),
                ask("Body.ClickText", text="Notes", expect="this will not appear"),
                ask("Body.ClickText", text="Nowhere"),
                ask("Body.MoveTo", x=5, y=5),
            ]

        results, probe = self.run_body(noisy(seed=5), script)
        typed, saved, files, wrong, missing, moved = results

        self.assertTrue(typed.ok and saved.ok and files.ok and moved.ok)
        self.assertEqual(files.value["focus"], "Files")
        self.assertEqual(wrong.code, "VERIFY_FAILED")
        self.assertIn("did not appear", wrong.message)
        self.assertIn("screen", wrong.value)  # the model still sees where things stand
        self.assertEqual(missing.code, "NOT_ON_SCREEN")
        self.assertGreater(len(moved.value["path"]), 1)
        outcomes = [v["ok"] for _, v in probe.received]
        self.assertIn(False, outcomes)
        self.assertIn(True, outcomes)

    def test_a_world_without_a_pointer(self):
        class Flat(SimulatedDriver):
            def capture(self):
                frame = super().capture()
                return Frame(kind=frame.kind, width=frame.width, height=frame.height, number=frame.number,
                             lines=frame.lines, focus=frame.focus)

        results, _ = self.run_body(Flat(), lambda probe: [probe.request("Body.MoveTo", {"x": 1, "y": 1}).wait(5)])
        self.assertEqual(results[0].code, "NO_POINTER")

    @unittest.skipUnless(sandbox_available(), "needs macOS sandbox-exec")
    def test_on_the_habitat(self):
        with tempfile.TemporaryDirectory() as tmp:
            habitat = Habitat(Path(tmp) / "world")
            habitat.start()
            try:
                driver = HabitatDriver(habitat)
                motor = Motor(driver)
                motor.type("habitat body")
                motor.press("Ctrl+S", expect="saved")
                motor.click_text("Files", expect="untitled.txt")
                outcome = motor.click_text("untitled.txt", expect="habitat body")
                self.assertEqual(driver.capture().focus, "Notes")
                self.assertEqual(outcome["attempts"], 1)
            finally:
                habitat.stop()


class ChatBodyTest(unittest.TestCase):

    def test_chat_is_offered_verified_actions_not_raw_devices(self):
        model = RoleModel(task_replies=[], chat_replies=[
            call("Body__Type", text="note"),
            call("Body__Press", key="Ctrl+S", expect="saved"),
            ModelReply("saved"),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            app = Application(model, workspace=Path(tmp) / "ws", data_dir=":memory:", body="simulated")
            with app:
                reply = app.chat("write 'note' and save", timeout=5)
                actions = list(app.ui.last_actions)

        offered = {t["function"]["name"] for t in model.chat_calls[0]["tools"]}
        self.assertTrue({"Body__ClickText", "Body__Type", "Body__Press", "Screen__Capture", "Eye__Describe"} <= offered)
        self.assertFalse({"Keyboard__Type", "Keyboard__Press", "Mouse__Click"} & offered)
        self.assertEqual(reply, "saved")
        self.assertEqual(actions, ["Body.Type:COMPLETED", "Body.Press:COMPLETED"])


if __name__ == "__main__":
    unittest.main()
