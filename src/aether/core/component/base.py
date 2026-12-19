"""AbstractComponent (spec §37–39).

Each component processes everything addressed to it (deliveries, set
requests, capability requests) on its own thread, in arrival order. That
thread is the single writer of the component's Target State, which gives
updates to the same Writable Data a defined order (spec §45).
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from ...infrastructure.logging import get_logger
from ..data.handle import DataHandle
from ..data.types import validate_component_name
from ..result import CORE, ComponentError, CoreError, Result, Ticket
from ..runtime.clock import Clock
from .capability import Capability
from .dmz import DMZ
from .health import Health
from .lifecycle import ACTIVE, Lifecycle, LifecycleError, LifecycleState

if TYPE_CHECKING:
    from ..core import CoreClient


S = LifecycleState

StateListener = Callable[[str, LifecycleState, LifecycleState], None]


@dataclass(frozen=True)
class Delivery:
    handle: DataHandle


@dataclass(frozen=True)
class SetRequest:
    name: str
    value: Any
    ticket: Ticket
    requester: str


@dataclass(frozen=True)
class CapabilityRequest:
    name: str
    params: Any
    ticket: Ticket
    requester: str


_WAKE = object()


class AbstractComponent:
    """Base class for every Aether component.

    Override ``define`` to declare the DMZ and the ``on_*`` hooks for
    behaviour. Use ``push / get / set / request`` to talk to the rest of
    Aether; never call another component directly.
    """

    name: str = ""

    #: seconds between ``tick()`` calls on the component thread, or None.
    tick_interval: float | None = None

    #: longest the component thread blocks before refreshing its heartbeat.
    poll_interval: float = 0.2

    #: M15: this many handler exceptions within ``error_window`` seconds make the component unhealthy.
    error_storm: int = 8
    error_window: float = 60.0
    #: M15: a handler running longer than this counts as stuck and the component is restarted.
    #: None for components whose work legitimately takes minutes (the LLM has its own timeouts).
    hang_timeout: float | None = 120.0
    #: 12-19: while a handler runs, the thread is alive and ``hang_timeout`` judges it; a heartbeat lapse counts
    #: only past this many seconds (a backstop for components without a hang timeout). The VM, busy in one
    #: program run or story turn, was called unhealthy after 30 s four times on 12-19.
    busy_heartbeat_timeout: float = 600.0

    def __init__(self, name: str | None = None):
        self.name = name or type(self).name or type(self).__name__
        validate_component_name(self.name)

        self.dmz = DMZ(self.name)
        self.log = get_logger(self.name)

        self._lifecycle = Lifecycle(self._on_lifecycle_change)
        self._client: CoreClient | None = None
        self._state_listener: StateListener | None = None

        self._inbox: queue.Queue = queue.Queue()
        self._held: deque = deque()
        self._inbox_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._not_paused = threading.Event()
        self._stopping = threading.Event()

        self._error_count = 0
        self._error_times: deque = deque(maxlen=64)
        self._generation = 0
        self._busy: tuple[Any, int] | None = None
        self._requester: str | None = None
        self._started_ns: int | None = None
        self._heartbeat_ns: int | None = None

    # ------------------------------------------------------------------
    # Hooks for subclasses
    # ------------------------------------------------------------------

    def define(self, dmz: DMZ) -> None:
        """Declare DataTypes, Capabilities and subscriptions."""

    def on_initialize(self) -> None:
        pass

    def on_start(self) -> None:
        pass

    def on_pause(self) -> None:
        pass

    def on_resume(self) -> None:
        pass

    def on_stop(self) -> None:
        pass

    def on_data(self, handle: DataHandle) -> None:
        """A subscribed DataType was pushed."""

    def on_set(self, name: str, value: Any) -> Result | None:
        """Runtime validation of a Target State change (stage-2 rejection).

        Return None or an ok Result to accept, ``self.reject(...)`` to refuse.
        """
        return None

    def on_request(self, name: str, params: Any) -> Result | None:
        """Execute a declared Capability. Return the final Result."""
        return self.reject(CoreError.INVALID_CAPABILITY, f"{name} is not implemented")

    def tick(self) -> None:
        """Periodic work, called every ``tick_interval`` seconds while running."""

    # ------------------------------------------------------------------
    # Core API, for use inside the component
    # ------------------------------------------------------------------

    def push(self, name: str, value: Any) -> Result:
        return self._core().push(name, value)

    def get(self, name: str) -> Result:
        return self._core().get(name)

    def set(self, name: str, value: Any) -> Ticket:
        return self._core().set(name, value)

    def request(self, name: str, params: Any = None) -> Ticket:
        return self._core().request(name, params)

    def capabilities(self) -> list[Capability]:
        """Capabilities of other components that this component may request."""
        return self._core().capabilities()

    def read(self, name: str) -> Any:
        """Read one of this component's own DataTypes without going through Core."""
        handle = self.dmz.slots[name].read()
        return None if handle is None else handle.value

    @property
    def requester(self) -> str | None:
        """Inside on_request: the component that made the request (verified by Core)."""
        return self._requester

    def reject(self, code: str, message: str = "") -> Result:
        return Result.rejected(code, message, source=self.name)

    def _core(self) -> CoreClient:
        if self._client is None:
            raise RuntimeError(f"{self.name} is not registered with AetherCore")
        return self._client

    # ------------------------------------------------------------------
    # State and health
    # ------------------------------------------------------------------

    @property
    def state(self) -> LifecycleState:
        return self._lifecycle.state

    @property
    def error_count(self) -> int:
        return self._error_count

    def health(self, heartbeat_timeout: float = 30.0) -> Health:
        state = self.state
        now = Clock.get_current_time_nanosecond()

        heartbeat_age = None
        if self._heartbeat_ns is not None and state in ACTIVE:
            heartbeat_age = (now - self._heartbeat_ns) / 1e9

        uptime = None
        if self._started_ns is not None and state in ACTIVE:
            uptime = (now - self._started_ns) / 1e9

        healthy, reason = True, ""
        thread = self._thread

        busy = self._busy
        recent_errors = sum(1 for t in list(self._error_times) if now - t <= self.error_window * 1e9)
        if state is S.ERROR:
            healthy, reason = False, "component is in ERROR state"
        elif state in ACTIVE and (thread is None or not thread.is_alive()):
            healthy, reason = False, "component thread is not running"
        elif (
            state is S.RUNNING
            and busy is not None
            and self.hang_timeout is not None
            and (now - busy[1]) / 1e9 > self.hang_timeout
        ):
            healthy, reason = False, f"stuck in {_label(busy[0])} for {(now - busy[1]) / 1e9:.1f}s"
        elif state in ACTIVE and recent_errors >= self.error_storm:
            healthy, reason = False, f"{recent_errors} errors in {self.error_window:.0f}s"
        elif (
            state is S.RUNNING
            and heartbeat_age is not None
            # an idle thread only beats every poll_interval
            and heartbeat_age > max(heartbeat_timeout if busy is None else self.busy_heartbeat_timeout,
                                    2 * self.poll_interval)
        ):
            healthy, reason = False, f"no heartbeat for {heartbeat_age:.1f}s"

        return Health(
            component=self.name,
            state=state,
            healthy=healthy,
            heartbeat_age=heartbeat_age,
            uptime=uptime,
            error_count=self._error_count,
            pending=self._inbox.qsize() + len(self._held),
            reason=reason,
        )

    # ------------------------------------------------------------------
    # Lifecycle, driven by AetherCore
    # ------------------------------------------------------------------

    def attach(self, client: CoreClient, listener: StateListener | None = None) -> None:
        self._client = client
        self._state_listener = listener

    def detach(self) -> None:
        self._client = None
        self._state_listener = None

    def initialize(self) -> None:
        self._lifecycle.transition(S.INITIALIZING)
        self._error_count = 0
        self._error_times.clear()

        try:
            self.on_initialize()
        except Exception as exc:
            self._fail("on_initialize", exc)
            raise

        self._lifecycle.transition(S.READY)

    def start(self) -> None:
        if self.state is not S.READY:
            raise LifecycleError(f"{self.name} must be READY to start, is {self.state}")

        self._stopping.clear()
        self._not_paused.set()
        self._started_ns = self._heartbeat_ns = Clock.get_current_time_nanosecond()

        try:
            self.on_start()
        except Exception as exc:
            self._fail("on_start", exc)
            raise

        self._lifecycle.transition(S.RUNNING)

        self._generation += 1
        self._busy = None
        self._thread = threading.Thread(target=self._run, args=(self._generation,), name=f"aether-{self.name}",
                                        daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self._lifecycle.transition(S.PAUSED)
        self._not_paused.clear()
        self._safe(self.on_pause, "on_pause")

    def resume(self) -> None:
        self._lifecycle.transition(S.RUNNING)
        self._safe(self.on_resume, "on_resume")
        self._not_paused.set()

    def stop(self, timeout: float = 5.0) -> None:
        if self.state in (S.CREATED, S.STOPPED):
            return

        self._lifecycle.transition(S.STOPPING)

        self._stopping.set()
        self._not_paused.set()
        self._inbox.put(_WAKE)

        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                # M15: stuck in a handler. Abandon that thread (it exits when the handler returns,
                # see the generation check) and fail the request it holds instead of leaving it hanging.
                self.log.warning("thread did not stop within %.1fs", timeout)
                busy, self._busy = self._busy, None
                self._generation += 1
                if busy is not None and isinstance(busy[0], (SetRequest, CapabilityRequest)):
                    busy[0].ticket.resolve(Result.failed(
                        ComponentError.INTERNAL_ERROR, f"{self.name} was restarted while handling this",
                        source=self.name))
        self._thread = None

        self._safe(self.on_stop, "on_stop")
        self._drain()

        self._lifecycle.transition(S.STOPPED)

    # ------------------------------------------------------------------
    # Inbox, used by AetherCore
    # ------------------------------------------------------------------

    def enqueue(self, message: Delivery | SetRequest | CapabilityRequest) -> bool:
        with self._inbox_lock:
            if self.state not in ACTIVE:
                return False
            self._inbox.put(message)
            return True

    def _drain(self) -> None:
        with self._inbox_lock:
            while True:
                if self._held:
                    message = self._held.popleft()
                else:
                    try:
                        message = self._inbox.get_nowait()
                    except queue.Empty:
                        return

                if isinstance(message, (SetRequest, CapabilityRequest)):
                    message.ticket.resolve(
                        Result.rejected(
                            CoreError.COMPONENT_UNAVAILABLE,
                            f"{self.name} stopped before handling the request",
                            source=CORE,
                        )
                    )

    # ------------------------------------------------------------------
    # Component thread
    # ------------------------------------------------------------------

    def _run(self, generation: int = 0) -> None:
        interval = self.tick_interval
        next_tick = time.monotonic() + interval if interval else None

        while not self._stopping.is_set() and generation == self._generation:
            if not self._not_paused.is_set():
                self._beat()
                self._not_paused.wait(self.poll_interval)
                if next_tick is not None:
                    next_tick = max(next_tick, time.monotonic())
                continue

            timeout = self.poll_interval
            if next_tick is not None:
                timeout = max(0.0, min(timeout, next_tick - time.monotonic()))

            if self._held:
                message = self._held.popleft()
            else:
                try:
                    message = self._inbox.get(timeout=timeout)
                except queue.Empty:
                    message = None

            self._beat()

            if message is _WAKE:
                message = None

            if self._stopping.is_set():
                if message is not None:
                    self._held.appendleft(message)
                break

            if message is not None and not self._not_paused.is_set():
                # Paused while waiting: keep it for after resume.
                self._held.appendleft(message)
                continue

            if message is not None:
                self._busy = (message, Clock.get_current_time_nanosecond())
                try:
                    self._dispatch(message)
                finally:
                    if generation == self._generation:
                        self._busy = None
                if generation != self._generation:
                    return  # abandoned while stuck: a newer thread owns the component now

            if next_tick is not None and interval is not None:
                now = time.monotonic()
                if now >= next_tick:
                    self._busy = ("tick", Clock.get_current_time_nanosecond())
                    try:
                        self._safe(self.tick, "tick")
                    finally:
                        if generation == self._generation:
                            self._busy = None
                    if generation != self._generation:
                        return
                    next_tick += interval
                    if next_tick < now:
                        next_tick = now + interval

    def _dispatch(self, message: Any) -> None:
        if isinstance(message, Delivery):
            self._safe(self.on_data, "on_data", message.handle)

        elif isinstance(message, SetRequest):
            self._handle_set(message)

        elif isinstance(message, CapabilityRequest):
            self._handle_request(message)

    def _handle_set(self, message: SetRequest) -> None:
        try:
            verdict = self.on_set(message.name, message.value)
        except Exception as exc:
            self._error("on_set", exc)
            message.ticket.resolve(
                Result.failed(ComponentError.INTERNAL_ERROR, str(exc), source=self.name)
            )
            return

        if verdict is not None and not verdict.ok:
            message.ticket.resolve(verdict)
            return

        handle = self.dmz.slots[message.name].write(message.value)
        message.ticket.resolve(Result.accepted(source=self.name, value=handle))

        if self._client is not None:
            self._client.route(handle)

    def _handle_request(self, message: CapabilityRequest) -> None:
        self._requester = message.requester
        try:
            result = self.on_request(message.name, message.params)
        except Exception as exc:
            self._error("on_request", exc)
            result = Result.failed(ComponentError.INTERNAL_ERROR, str(exc), source=self.name)
        finally:
            self._requester = None

        if result is None:
            result = Result.completed(source=self.name)

        message.ticket.resolve(result)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _beat(self) -> None:
        self._heartbeat_ns = Clock.get_current_time_nanosecond()

    def wait_alive(self, ticket: Any, timeout: float, step: float = 1.0) -> Any:
        """Wait for ``ticket`` up to ``timeout`` seconds, beating meanwhile when called on this component's own
        thread (12-18: her reading's library searches take about 10 s each, one after another, and the thread went
        quiet for 40-60 s although it was only waiting). The wait is bounded, so a stuck thread still goes quiet;
        a call from another thread never beats for this one."""
        own = threading.current_thread() is self._thread
        end = time.monotonic() + timeout
        while not ticket.done():
            left = end - time.monotonic()
            if left <= 0:
                break
            ticket.wait(min(step, left))
            if own:
                self._beat()
        return ticket.wait(0)

    def _safe(self, fn: Callable[..., Any], label: str, *args: Any) -> None:
        try:
            fn(*args)
        except Exception as exc:
            self._error(label, exc)

    def _error(self, label: str, exc: BaseException) -> None:
        self._error_count += 1
        self._error_times.append(Clock.get_current_time_nanosecond())
        self.log.error("%s failed: %s", label, exc, exc_info=exc)

    def _fail(self, label: str, exc: BaseException) -> None:
        self._error(label, exc)
        try:
            self._lifecycle.transition(S.ERROR)
        except LifecycleError:
            pass

    def _on_lifecycle_change(self, previous: LifecycleState, state: LifecycleState) -> None:
        listener = self._state_listener
        if listener is not None:
            listener(self.name, previous, state)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name} {self.state}>"


def _label(message: Any) -> str:
    if isinstance(message, str):
        return message
    name = getattr(message, "name", None) or getattr(getattr(message, "handle", None), "name", None)
    return f"{type(message).__name__}({name})" if name else type(message).__name__
