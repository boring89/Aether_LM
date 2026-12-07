import threading
import time
import unittest

from aether.core.runtime import Clock, RuntimeLoop, Worker


class CountingWorker(Worker):

    def __init__(self, interval: float):
        super().__init__(interval)
        self.count = 0

    def work(self) -> None:
        self.count += 1


class ClockTest(unittest.TestCase):

    def test_elapsed_is_monotonic(self):
        start = Clock.get_current_time_nanosecond()
        time.sleep(0.01)
        self.assertGreaterEqual(Clock.get_elapsed_time_nanosecond(start), 10_000_000)


class WorkerTest(unittest.TestCase):

    def test_start_stop(self):
        worker = CountingWorker(interval=0.05)
        worker.start()
        self.assertTrue(worker.running)
        time.sleep(0.3)
        worker.stop()
        self.assertFalse(worker.running)
        self.assertGreaterEqual(worker.count, 4)

        count = worker.count
        time.sleep(0.1)
        self.assertEqual(worker.count, count)

    def test_restart(self):
        worker = CountingWorker(interval=0.05)
        worker.start()
        worker.stop()
        worker.start()
        time.sleep(0.12)
        worker.stop()
        self.assertGreaterEqual(worker.count, 2)

    def test_invalid_interval(self):
        with self.assertRaises(ValueError):
            CountingWorker(interval=0)


class TickCountingLoop(RuntimeLoop):

    def __init__(self, tick_rate: float):
        super().__init__(tick_rate)
        self.ticks = 0

    def update(self) -> None:
        self.ticks += 1


class RuntimeLoopTest(unittest.TestCase):

    def test_runs_workers_and_stops(self):
        runtime = TickCountingLoop(tick_rate=20.0)
        worker = CountingWorker(interval=0.05)
        runtime.add_worker(worker)
        runtime.add_worker(worker)
        self.assertEqual(len(runtime.workers), 1)

        thread = threading.Thread(target=runtime.start)
        thread.start()
        time.sleep(0.5)
        runtime.stop()
        thread.join(timeout=1.0)

        self.assertFalse(thread.is_alive())
        self.assertFalse(worker.running)
        self.assertGreaterEqual(runtime.ticks, 7)
        self.assertGreaterEqual(worker.count, 7)

    def test_remove_worker_stops_it(self):
        runtime = RuntimeLoop()
        worker = CountingWorker(interval=0.05)
        runtime.add_worker(worker)
        worker.start()
        runtime.remove_worker(worker)
        self.assertFalse(worker.running)
        self.assertEqual(runtime.workers, [])


if __name__ == "__main__":
    unittest.main()
