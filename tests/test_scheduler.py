import unittest

from aether.core.runtime import Clock
from aether.core.scheduler import Scheduler


class SchedulerTest(unittest.TestCase):

    def test_call_later_runs_once_when_due(self):
        scheduler = Scheduler()
        calls = []
        scheduler.call_later(1.0, lambda: calls.append(1))

        now = Clock.get_current_time_nanosecond()
        self.assertEqual(scheduler.run_due(now), 0)
        self.assertEqual(scheduler.run_due(now + 2_000_000_000), 1)
        self.assertEqual(scheduler.run_due(now + 4_000_000_000), 0)
        self.assertEqual(calls, [1])

    def test_call_every_reschedules_without_catch_up_storm(self):
        scheduler = Scheduler()
        calls = []
        scheduler.call_every(1.0, lambda: calls.append(1))

        now = Clock.get_current_time_nanosecond()
        self.assertEqual(scheduler.run_due(now + 10_000_000_000), 1)
        self.assertEqual(scheduler.run_due(now + 11_500_000_000), 1)
        self.assertEqual(len(scheduler), 1)

    def test_cancel_and_failing_task(self):
        scheduler = Scheduler()
        task = scheduler.call_every(1.0, lambda: 1 / 0, immediately=True)
        with self.assertLogs("aether.Scheduler", "ERROR"):
            self.assertEqual(scheduler.run_due(), 1)
        task.cancel()
        self.assertEqual(scheduler.run_due(Clock.get_current_time_nanosecond() + 5_000_000_000), 0)
        self.assertEqual(len(scheduler), 0)


if __name__ == "__main__":
    unittest.main()
