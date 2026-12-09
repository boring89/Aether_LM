"""Where the model's time goes (M30).

Aether makes model calls from many places (reading, play, the quiz, chat, sleep), and until now none of
them was counted: it was not known whether the model works 5% of the day or 50%, nor which activity costs
the most. ``Metered`` wraps a model backend and counts every call under the name of the component that
made it (its thread is ``aether-<Name>``): calls, seconds, prompt tokens, how many of those came from the
server's cache, and tokens written. ``METER.report()`` is in the daemon's ``status``.

Counting only: it changes no request and no reply.
"""

from __future__ import annotations

import threading
import time


class ModelMeter:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.since = clock()
        self._lock = threading.Lock()
        self._by: dict[str, dict] = {}
        self.in_flight = 0
        self.last_end = 0.0

    def started(self) -> None:
        with self._lock:
            self.in_flight += 1

    def ended(self) -> None:
        with self._lock:
            self.in_flight = max(0, self.in_flight - 1)
            self.last_end = self.clock()

    def active(self, within: float = 90.0) -> bool:
        """Is Aether using its model now, or was it a moment ago? On Apple silicon the model's work is on the
        GPU and its CPU stays low, so the GPU load alone cannot tell Aether from someone else (12-09: the
        yielder stopped the model server in the middle of Aether's own chess game)."""
        with self._lock:
            return self.in_flight > 0 or self.clock() - self.last_end < within

    def add(self, who: str, seconds: float, stats: dict | None, failed: bool = False) -> None:
        stats = stats or {}
        timings, usage = stats.get("timings") or {}, stats.get("usage") or {}
        cached = timings.get("cache_n")
        if cached is None:
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        prompt = usage.get("prompt_tokens")
        if prompt is None:  # llama-server's timings count only the part it had to read again
            prompt = int(timings.get("prompt_n", 0)) + int(cached or 0)
        written = usage.get("completion_tokens", timings.get("predicted_n", 0))
        with self._lock:
            row = self._by.setdefault(who, {"calls": 0, "failed": 0, "seconds": 0.0, "prompt_tokens": 0,
                                            "cached_tokens": 0, "written_tokens": 0, "longest_s": 0.0})
            row["calls"] += 1
            row["failed"] += int(failed)
            row["seconds"] += seconds
            row["prompt_tokens"] += int(prompt or 0)
            row["cached_tokens"] += int(cached or 0)
            row["written_tokens"] += int(written or 0)
            row["longest_s"] = max(row["longest_s"], seconds)

    def report(self) -> dict:
        """Totals since the start, and for each caller, the busiest first."""
        with self._lock:
            by = {who: dict(row) for who, row in self._by.items()}
        elapsed = max(1.0, self.clock() - self.since)
        seconds = sum(row["seconds"] for row in by.values())
        for row in by.values():
            row["seconds"], row["longest_s"] = round(row["seconds"], 1), round(row["longest_s"], 1)
        return {"hours": round(elapsed / 3600, 2), "calls": sum(row["calls"] for row in by.values()),
                "busy_seconds": round(seconds, 1), "busy_share": round(seconds / elapsed, 4),
                "by": dict(sorted(by.items(), key=lambda item: item[1]["seconds"], reverse=True))}


METER = ModelMeter()


class Metered:
    """A model backend that counts its calls in ``meter``. Everything else is the backend's own."""

    def __init__(self, backend, meter: ModelMeter = METER):
        self.backend, self.meter = backend, meter

    def chat(self, messages, tools=None):
        who = threading.current_thread().name.removeprefix("aether-")
        start = time.monotonic()
        self.meter.started()
        try:
            reply = self.backend.chat(messages, tools)
        except Exception:
            self.meter.add(who, time.monotonic() - start, None, failed=True)
            raise
        finally:
            self.meter.ended()
        self.meter.add(who, time.monotonic() - start, getattr(reply, "stats", None))
        return reply

    def __getattr__(self, name):  # url, options, names...: the backend's
        if name in ("backend", "meter"):
            raise AttributeError(name)
        return getattr(self.backend, name)
