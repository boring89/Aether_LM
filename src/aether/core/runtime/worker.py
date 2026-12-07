from __future__ import annotations

import threading
import time


class Worker:
    """Background worker for the Aether runtime."""

    def __init__(self, interval: float = 1.0):

        if interval <= 0:
            raise ValueError("interval must be greater than zero")

        self.interval = interval

        self._running = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:

        if self._running:
            return

        self._stop_event.clear()
        self._running = True

        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
        )

        self._thread.start()

    def _run(self) -> None:

        try:

            while not self._stop_event.is_set():

                start = time.monotonic()

                self.work()

                elapsed = time.monotonic() - start
                remaining = self.interval - elapsed

                if remaining > 0:
                    self._stop_event.wait(remaining)

        finally:

            self._running = False

    def work(self) -> None:

        raise NotImplementedError

    def stop(self) -> None:

        if not self._running:
            return

        self._stop_event.set()

        if self._thread is not None:
            self._thread.join()

        self._thread = None
        self._running = False
