"""Several minds to think with (M20): Aether does not depend on one model.

``FallbackModel`` holds an ordered list of backends (e.g. the big local model,
a small local one, another machine's llama-server). Each request goes to
the first backend that is up; one that fails is rested for ``cooldown``
seconds (doubling while it keeps failing) and the next is used. Only when
every backend is down does the request fail, and then AetherLM defers the
message until one comes back (M18).

``current`` says which model answered last, so the self-model (M14) can say
what Aether is thinking with today.
"""

from __future__ import annotations

import threading
import time

from .base import ModelError, ModelReply


class FallbackModel:

    def __init__(self, backends: list, names: list[str] | None = None, cooldown: float = 30.0,
                 max_cooldown: float = 600.0, clock=time.monotonic):
        if not backends:
            raise ValueError("FallbackModel needs at least one backend")
        self.backends = list(backends)
        self.names = names or [getattr(b, "url", type(b).__name__) for b in backends]
        self.cooldown = cooldown
        self.max_cooldown = max_cooldown
        self.clock = clock
        self._down: dict[int, tuple[float, float]] = {}  # index -> (until, last cooldown)
        self._lock = threading.Lock()
        self.current: str | None = None
        self.switches = 0

    @property
    def url(self) -> str | None:  # for health checks and model naming: the primary
        return getattr(self.backends[0], "url", None)

    def status(self) -> list[dict]:
        now = self.clock()
        return [{"model": name, "up": index not in self._down or self._down[index][0] <= now}
                for index, name in enumerate(self.names)]

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> ModelReply:
        errors = []
        now = self.clock()
        order = sorted(range(len(self.backends)), key=lambda i: (i in self._down and self._down[i][0] > now, i))
        for index in order:
            try:
                reply = self.backends[index].chat(messages, tools)
            except ModelError as exc:
                with self._lock:
                    last = self._down.get(index, (0.0, self.cooldown / 2))[1]
                    wait = min(self.max_cooldown, last * 2)
                    self._down[index] = (self.clock() + wait, wait)
                errors.append(f"{self.names[index]}: {exc}")
                continue
            with self._lock:
                self._down.pop(index, None)
                if self.current is not None and self.current != self.names[index]:
                    self.switches += 1
                self.current = self.names[index]
            return reply
        raise ModelError("; ".join(errors))
