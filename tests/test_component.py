import threading
import unittest

from aether.core import AbstractComponent, AetherCore, LifecycleError, LifecycleState, Schema
from aether.core.component.lifecycle import Lifecycle

from helpers import wait_until


S = LifecycleState


class LifecycleTest(unittest.TestCase):

    def test_normal_path_and_invalid_transition(self):
        changes = []
        lifecycle = Lifecycle(lambda prev, new: changes.append((prev, new)))

        for state in (S.INITIALIZING, S.READY, S.RUNNING, S.PAUSED, S.RUNNING, S.STOPPING, S.STOPPED, S.INITIALIZING):
            lifecycle.transition(state)

        self.assertEqual(len(changes), 8)
        with self.assertRaises(LifecycleError):
            lifecycle.transition(S.RUNNING)

    def test_any_state_can_fail(self):
        lifecycle = Lifecycle()
        lifecycle.transition(S.INITIALIZING)
        lifecycle.transition(S.ERROR)
        lifecycle.transition(S.INITIALIZING)


class Ticker(AbstractComponent):
    name = "Ticker"
    tick_interval = 0.02

    def __init__(self):
        super().__init__()
        self.ticks = 0
        self.hooks = []

    def define(self, dmz):
        dmz.current("Ticker.Count", Schema(int))

    def on_initialize(self):
        self.hooks.append("initialize")

    def on_start(self):
        self.hooks.append("start")

    def on_pause(self):
        self.hooks.append("pause")

    def on_resume(self):
        self.hooks.append("resume")

    def on_stop(self):
        self.hooks.append("stop")

    def tick(self):
        self.ticks += 1


class Broken(AbstractComponent):
    name = "Broken"

    def on_initialize(self):
        raise RuntimeError("no hardware")


class ComponentLifecycleTest(unittest.TestCase):

    def test_start_pause_resume_stop_restart(self):
        core = AetherCore()
        ticker = Ticker()
        core.register(ticker)

        with core:
            self.assertEqual(ticker.state, S.RUNNING)
            self.assertTrue(wait_until(lambda: ticker.ticks >= 3))

            core.pause("Ticker")
            self.assertEqual(ticker.state, S.PAUSED)
            paused_at = ticker.ticks
            threading.Event().wait(0.1)
            self.assertLessEqual(ticker.ticks, paused_at + 1)

            core.resume("Ticker")
            self.assertTrue(wait_until(lambda: ticker.ticks >= paused_at + 3))

            core.restart("Ticker")
            self.assertEqual(ticker.state, S.RUNNING)

        self.assertEqual(ticker.state, S.STOPPED)
        self.assertEqual(
            ticker.hooks,
            ["initialize", "start", "pause", "resume", "stop", "initialize", "start", "stop"],
        )

    def test_failed_initialize_goes_to_error(self):
        core = AetherCore()
        broken = Broken()
        core.register(broken)

        with self.assertLogs("aether", "ERROR"):
            core.start()
        try:
            self.assertEqual(broken.state, S.ERROR)
            health = core.health()["Broken"]
            self.assertFalse(health.healthy)
            self.assertEqual(health.error_count, 1)
        finally:
            core.stop()
        self.assertEqual(broken.state, S.STOPPED)

    def test_api_requires_registration(self):
        with self.assertRaises(RuntimeError):
            Ticker().push("Ticker.Count", 1)

    def test_tick_exception_counts_as_error(self):
        class Faulty(AbstractComponent):
            name = "Faulty"
            tick_interval = 0.01

            def tick(self):
                raise ValueError("boom")

        core = AetherCore()
        faulty = Faulty()
        core.register(faulty)
        with self.assertLogs("aether.Faulty", "ERROR"), core:
            self.assertTrue(wait_until(lambda: faulty.error_count >= 2))
            self.assertEqual(faulty.state, S.RUNNING)


if __name__ == "__main__":
    unittest.main()
