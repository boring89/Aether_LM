"""12-18: a component thread waiting on a bounded request keeps its heartbeat; another thread never beats for it."""

import threading
import time
import unittest

from aether.core import AbstractComponent
from aether.core.result import Result, Status


class Slow:
    """A ticket that resolves after ``after`` seconds (or never)."""

    def __init__(self, after=None):
        self.at = None if after is None else time.monotonic() + after
        self.ok = Result.completed(source="Library", value=["page"])

    def done(self):
        return self.at is not None and time.monotonic() >= self.at

    def wait(self, timeout=None):
        if self.done():
            return self.ok
        left = None if self.at is None else self.at - time.monotonic()
        time.sleep(min(timeout or 0, left) if left is not None else (timeout or 0))
        return self.ok if self.done() else Result(Status.TIMEOUT, None, "no final result within timeout")


class Waiter(AbstractComponent):
    name = "Waiter"


class WaitAliveTest(unittest.TestCase):
    def test_the_own_thread_beats_while_it_waits(self):
        comp = Waiter()
        comp._thread = threading.current_thread()
        comp._heartbeat_ns = 0
        result = comp.wait_alive(Slow(after=0.3), timeout=5, step=0.05)
        self.assertTrue(result.ok)
        self.assertEqual(result.value, ["page"])
        self.assertGreater(comp._heartbeat_ns, 0)

    def test_another_thread_does_not_beat_and_the_wait_is_bounded(self):
        comp = Waiter()
        comp._thread = threading.Thread(target=lambda: None)  # not this one
        comp._heartbeat_ns = 0
        start = time.monotonic()
        result = comp.wait_alive(Slow(after=None), timeout=0.3, step=0.05)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(result.status, Status.TIMEOUT)
        self.assertEqual(comp._heartbeat_ns, 0)


if __name__ == "__main__":
    unittest.main()


class VMBootBeatTest(unittest.TestCase):
    def test_a_slow_boot_keeps_the_vm_component_beating(self):
        import threading
        import time
        from aether.vm.component import VMComponent

        class SlowVM:
            def wait_agent(self, timeout):
                time.sleep(2.5)
                return {"pid": 1}
        component = VMComponent.__new__(VMComponent)
        component.vm = SlowVM()
        beats = []
        component._beat = lambda: beats.append(time.monotonic())
        result = {}

        def own_thread():
            result["value"] = component._wait_agent(60)
        thread = threading.Thread(target=own_thread)
        component._thread = thread
        thread.start()
        thread.join(10)
        self.assertEqual(result["value"], {"pid": 1})
        self.assertGreaterEqual(len(beats), 2)  # a beat a second while the agent was awaited

    def test_its_error_comes_back_on_the_component_thread(self):
        import threading
        from aether.vm.component import VMComponent
        from aether.vm.machine import VMError

        class DeadVM:
            def wait_agent(self, timeout):
                raise VMError("AGENT_TIMEOUT", "no answer")
        component = VMComponent.__new__(VMComponent)
        component.vm = DeadVM()
        component._beat = lambda: None
        caught = {}

        def own_thread():
            try:
                component._wait_agent(5)
            except VMError as exc:
                caught["code"] = exc.code
        thread = threading.Thread(target=own_thread)
        component._thread = thread
        thread.start()
        thread.join(10)
        self.assertEqual(caught["code"], "AGENT_TIMEOUT")


class BusyHeartbeatTest(unittest.TestCase):
    """12-19: a component busy in a handler is judged by its hang timeout, not by the 30 s heartbeat."""

    def make(self, busy, age):
        from aether.core.component.lifecycle import LifecycleState
        from aether.core.runtime.clock import Clock

        class Running(Waiter):
            state = property(lambda self: LifecycleState.RUNNING)
        comp = Running()
        comp._thread = threading.current_thread()
        comp.hang_timeout = None
        comp._busy = ("work", Clock.get_current_time_nanosecond()) if busy else None
        comp._heartbeat_ns = Clock.get_current_time_nanosecond() - int(age * 1e9)
        return comp

    def test_busy_past_thirty_seconds_is_still_healthy(self):
        self.assertTrue(self.make(busy=True, age=60).health(30.0).healthy)

    def test_idle_past_thirty_seconds_is_unhealthy(self):
        health = self.make(busy=False, age=60).health(30.0)
        self.assertFalse(health.healthy)
        self.assertIn("no heartbeat", health.reason)

    def test_busy_past_the_backstop_is_unhealthy(self):
        self.assertFalse(self.make(busy=True, age=700).health(30.0).healthy)
