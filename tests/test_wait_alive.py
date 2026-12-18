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
