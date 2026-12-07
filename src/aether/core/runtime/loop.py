from __future__ import annotations

import time

from .clock import Clock
from .worker import Worker


class RuntimeLoop:
    """Main runtime loop for the Aether system."""

    def __init__(self, tick_rate: float = 10.0):

        if tick_rate <= 0:
            raise ValueError("tick_rate must be greater than zero")

        self.clock = Clock()

        self.tick_rate = tick_rate
        self.tick_interval = 1.0 / tick_rate

        self.running = False

        self.workers: list[Worker] = []

    def add_worker(self, worker: Worker) -> None:

        if worker in self.workers:
            return

        self.workers.append(worker)

    def remove_worker(self, worker: Worker) -> None:

        if worker not in self.workers:
            return

        if worker.running:
            worker.stop()

        self.workers.remove(worker)

    def start(self) -> None:
        """Start all workers, then block running the main loop until stop()."""

        if self.running:
            return

        self.running = True

        for worker in self.workers:
            worker.start()

        self.run()

    def run(self) -> None:

        while self.running:

            loop_start = self.clock.get_current_time_nanosecond()

            self.update()

            elapsed = self.clock.get_elapsed_time_nanosecond(loop_start)
            elapsed_seconds = elapsed / 1_000_000_000

            sleep_time = self.tick_interval - elapsed_seconds

            if sleep_time > 0:
                time.sleep(sleep_time)

    def update(self) -> None:

        pass

    def stop(self) -> None:

        if not self.running:
            return

        self.running = False

        for worker in self.workers:
            worker.stop()
