"""Two lanes for the drives (12-13): Aether can do one thing in the foreground (read, quiz, write, think) while
another runs in the background (play and make things in its VM, look, listen, watch, draw, compose, garden,
experiment).

Both lanes share one lock. A lane holds it while it runs its own Python code and lets it go only while it
waits: for the model (``LockedModel``) or for another component (``ReleasingTicket``). So the two lanes never
change Aether's inner state at the same moment, and the model's spare slots on the G16 do the overlapping.
What a lane reads before such a wait may have changed after it, as when the user talks in between: an activity
that must not mix with another one is kept out of the background (``BACKGROUND``).
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

# The activities that may run in the background lane, in the order the drives consider them.
BACKGROUND = ("making", "tend", "look", "draw", "listen", "compose", "watch", "play", "desktop", "online",
              "experiment")
BACKGROUND_THREAD = "aether-Drives.background"  # the model meter counts its calls as "Drives.background"


class LaneLock:
    """A lock a thread can take again while it holds it, and give up completely while it waits."""

    def __init__(self):
        self._lock = threading.Lock()
        self._local = threading.local()

    def held(self) -> bool:
        return getattr(self._local, "depth", 0) > 0

    @contextmanager
    def hold(self, timeout: float | None = None):
        """Hold the lock; yields True. With ``timeout``, yields False if it is not free in time (for starting and
        stopping: a lane stuck holding it must not stop the supervisor too); the caller then leaves the state alone."""
        if self.held():
            self._local.depth += 1
            try:
                yield True
            finally:
                self._local.depth -= 1
            return
        if not self._lock.acquire(timeout=-1 if timeout is None else timeout):
            yield False
            return
        self._local.depth = 1
        try:
            yield True
        finally:
            self._local.depth = 0
            self._lock.release()

    @contextmanager
    def released(self):
        """Give the lock up for the duration (if this thread holds it), then take it back."""
        depth = getattr(self._local, "depth", 0)
        if depth == 0:
            yield
            return
        self._local.depth = 0
        self._lock.release()
        try:
            yield
        finally:
            self._lock.acquire()
            self._local.depth = depth


class LockedModel:
    """The model, with the lane's lock given up during every call."""

    def __init__(self, model, lane: LaneLock):
        self._model, self._lane = model, lane

    @property
    def wrapped(self):
        return self._model

    def chat(self, *args, **kwargs):
        with self._lane.released():
            return self._model.chat(*args, **kwargs)

    def __getattr__(self, name):
        value = getattr(self._model, name)
        if not callable(value):
            return value

        def call(*args, **kwargs):
            with self._lane.released():
                return value(*args, **kwargs)
        return call


class ReleasingTicket:
    """A request's ticket whose ``wait`` gives up the lane's lock until the answer comes."""

    def __init__(self, ticket, lane: LaneLock):
        self._ticket, self._lane = ticket, lane

    def wait(self, timeout: float | None = None):
        with self._lane.released():
            return self._ticket.wait(timeout)

    def __getattr__(self, name):
        return getattr(self._ticket, name)
