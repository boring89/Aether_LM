"""AetherCore: discovery, registries, routing, lifecycle, scheduling and health.

AetherCore coordinates; it does not interpret what the data means
(spec §7–8, principle 3).
"""

from __future__ import annotations

import json
import threading
from typing import Any

from ..infrastructure.logging import get_logger
from ..security import Operation, SecurityCore
from .component.base import AbstractComponent, CapabilityRequest, Delivery, SetRequest
from .component.capability import Capability
from .component.dmz import DMZ
from .component.health import Health
from .supervisor import RestartPolicy, Supervisor
from .component.lifecycle import ACTIVE, LifecycleState
from .component.registry import ComponentRegistry
from .data.handle import DataHandle
from .data.registry import DataRegistry
from .data.types import Lifetime, Schema
from .result import CORE, SECURITY, CoreError, Result, Ticket
from .routing.router import Router
from .runtime.loop import RuntimeLoop
from .scheduler.scheduler import ScheduledTask, Scheduler


S = LifecycleState

RESERVED_NAMES = frozenset({"Core", CORE, SECURITY})


class CoreClient:
    """The Core API as seen by one component. Carries the caller's identity."""

    __slots__ = ("_core", "_name")

    def __init__(self, core: AetherCore, name: str):
        self._core = core
        self._name = name

    def push(self, name: str, value: Any) -> Result:
        return self._core._push(self._name, name, value)

    def get(self, name: str) -> Result:
        return self._core._get(self._name, name)

    def set(self, name: str, value: Any) -> Ticket:
        return self._core._set(self._name, name, value)

    def request(self, name: str, params: Any = None) -> Ticket:
        return self._core._request(self._name, name, params)

    def capabilities(self) -> list[Capability]:
        return self._core._capabilities_for(self._name)

    def approve(self, approval_id: int, allow: bool = True) -> Result:
        return self._core._approve(self._name, approval_id, allow)

    def route(self, handle: DataHandle) -> None:
        self._core._route(handle)


class _CoreLoop(RuntimeLoop):

    def __init__(self, scheduler: Scheduler, tick_rate: float):
        super().__init__(tick_rate)
        self._scheduler = scheduler

    def update(self) -> None:
        self._scheduler.run_due()


class AetherCore:
    NAME = "Core"

    HEALTH = "Core.Health"
    HEALTH_ALERT = "Core.HealthAlert"
    COMPONENT_STATE = "Core.ComponentState"
    APPROVAL_REQUESTED = "Core.ApprovalRequested"
    APPROVAL_RESOLVED = "Core.ApprovalResolved"
    SECURITY_ALERT = "Core.SecurityAlert"

    def __init__(
        self,
        security: SecurityCore | None = None,
        *,
        tick_rate: float = 10.0,
        health_interval: float = 1.0,
        heartbeat_timeout: float = 30.0,
        restart_policy: RestartPolicy | None = None,
    ):
        self.security = security if security is not None else SecurityCore()
        self.components = ComponentRegistry()
        self.data = DataRegistry()
        self.router = Router()
        self.scheduler = Scheduler()

        self.health_interval = health_interval
        self.heartbeat_timeout = heartbeat_timeout

        self.log = get_logger(self.NAME)

        self._capabilities: dict[str, Capability] = {}
        self._lock = threading.RLock()
        self._running = False

        self._loop = _CoreLoop(self.scheduler, tick_rate)
        self._loop_thread: threading.Thread | None = None
        self._health_task: ScheduledTask | None = None
        self._unhealthy: set[str] = set()
        self._suspended: dict[str, str] = {}
        self.supervisor = Supervisor(restart_policy)
        self._supervise_lock = threading.RLock()
        self.security.on_alert = self._on_security_alert

        self._dmz = DMZ(self.NAME)
        self._dmz.current(self.HEALTH, Schema(dict), "Health report of every component")
        self._dmz.event(
            self.HEALTH_ALERT,
            Schema.struct(component=str, state=str, reason=str),
            "A component became unhealthy",
        )
        self._dmz.event(
            self.COMPONENT_STATE,
            Schema.struct(component=str, previous=str, state=str),
            "A component changed lifecycle state",
        )
        self._dmz.event(
            self.APPROVAL_REQUESTED,
            Schema.struct(id=int, component=str, capability=str, params=str, reason=str, timeout=float),
            "A HIGH-risk request is waiting for the user's approval",
        )
        self._dmz.event(
            self.APPROVAL_RESOLVED,
            Schema.struct(id=int, outcome=str),
            "An approval was answered or expired",
        )
        self._dmz.event(
            self.SECURITY_ALERT,
            Schema.struct(component=str, reason=str, action=str),
            "The watchdog acted on a component",
        )
        for name, data_type in self._dmz.types.items():
            self.data.register(data_type, self._dmz.slots[name])

        self.router.rebuild(self.data.names())

    @property
    def running(self) -> bool:
        return self._running

    # ------------------------------------------------------------------
    # Registration and DMZ discovery
    # ------------------------------------------------------------------

    def register(self, component: AbstractComponent) -> None:
        name = component.name

        with self._lock:
            if name in RESERVED_NAMES:
                raise ValueError(f"{name} is a reserved name")
            if name in self.components:
                raise ValueError(f"component {name} is already registered")
            if component.state not in (S.CREATED, S.STOPPED):
                raise ValueError(f"{name} must be CREATED or STOPPED to register")

            dmz = component.dmz
            dmz.clear()
            component.define(dmz)

            for item in [*dmz.types, *dmz.capabilities]:
                if item in self.data or item in self._capabilities:
                    raise ValueError(f"{item} is already declared by another component")

            for item, data_type in dmz.types.items():
                self.data.register(data_type, dmz.slots[item])
            self._capabilities.update(dmz.capabilities)

            self.router.set_subscriptions(name, dmz.subscriptions)
            self.components.add(component)
            component.attach(CoreClient(self, name), self._on_component_state)
            self.router.rebuild(self.data.names())

            self.log.info(
                "registered %s: %d data types, %d capabilities, %d subscriptions",
                name, len(dmz.types), len(dmz.capabilities), len(dmz.subscriptions),
            )

            running = self._running

        if running:
            self._start_component(component)

    def unregister(self, name: str) -> None:
        component = self._component(name)
        component.stop()

        with self._lock:
            self.data.unregister_provider(name)
            for capability in [c for c in self._capabilities.values() if c.provider == name]:
                del self._capabilities[capability.name]
            self.router.remove(name)
            self.components.remove(name)
            component.detach()
            self.router.rebuild(self.data.names())
            self._unhealthy.discard(name)

        self.log.info("unregistered %s", name)

    def _component(self, name: str) -> AbstractComponent:
        component = self.components.get(name)
        if component is None:
            raise KeyError(f"no component named {name}")
        return component

    # ------------------------------------------------------------------
    # Runtime
    # ------------------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            components = self.components.all()

        # Nothing at runtime may grant itself more (M3).
        self.security.policy.freeze()

        for component in components:
            self._start_component(component)

        self._health_task = self.scheduler.call_every(self.health_interval, self.check_health)

        self._loop.running = True
        self._loop_thread = threading.Thread(target=self._loop.run, name="aether-core", daemon=True)
        self._loop_thread.start()

        self.log.info("started with %d components", len(components))

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            components = list(reversed(self.components.all()))

        if self._health_task is not None:
            self._health_task.cancel()
            self._health_task = None

        self._loop.stop()
        if self._loop_thread is not None:
            self._loop_thread.join()
            self._loop_thread = None

        self.security.cancel_all()

        for component in components:
            try:
                component.stop()
            except Exception as exc:
                self.log.error("failed to stop %s: %s", component.name, exc, exc_info=exc)

        self.log.info("stopped")

    def _start_component(self, component: AbstractComponent) -> None:
        try:
            if component.state in (S.CREATED, S.STOPPED, S.ERROR):
                component.initialize()
            component.start()
        except Exception as exc:
            self.log.error("failed to start %s: %s", component.name, exc)
            return

        self._deliver_current(component)

    def _deliver_current(self, component: AbstractComponent) -> None:
        """Give a newly started subscriber the latest value of retained data.

        CURRENT / PERSISTENT data exists until replaced, so a component that
        starts after the provider pushed still sees it. EVENTs are not replayed.
        """
        for name in self.data.names():
            if component.name not in self.router.consumers(name):
                continue

            entry = self.data.lookup(name)
            if entry is None or entry.data_type.provider == component.name:
                continue

            handle = entry.slot.read()
            if handle is None:
                continue

            if self.security.authorize(component.name, Operation.READ, name):
                component.enqueue(Delivery(handle))

    def pause(self, name: str) -> None:
        self._component(name).pause()

    def resume(self, name: str) -> None:
        """Resume a paused component; also lifts a watchdog suspension (the user's decision)."""
        component = self._component(name)
        if self._suspended.pop(name, None) is not None:
            self.security.audit.record("resumed", component=name)
        if component.state is S.PAUSED:
            component.resume()

    def suspended(self) -> dict[str, str]:
        return dict(self._suspended)

    def _on_security_alert(self, name: str, reason: str) -> None:
        """Watchdog: stop a component that keeps being denied. Only the user can resume it."""
        if name not in self.components or name in self._suspended:
            return
        self._suspended[name] = reason
        self.scheduler.call_later(0, lambda: self._suspend(name, reason))

    def _suspend(self, name: str, reason: str) -> None:
        component = self.components.get(name)
        if component is not None and component.state is S.RUNNING:
            component.pause()
        self.log.warning("suspended %s: %s", name, reason)
        self._push(self.NAME, self.SECURITY_ALERT, {"component": name, "reason": reason, "action": "suspended"})

    def restart(self, name: str, *, by_user: bool = True) -> None:
        with self._supervise_lock:  # never at the same time as the Supervisor acting on it
            component = self._component(name)
            if by_user and name in self.supervisor.quarantined:
                self.supervisor.release(name)
                self.security.audit.record("released", component=name)
            component.stop(timeout=1.0 if not by_user else 5.0)
            self._start_component(component)

    def replace(self, old, new) -> None:
        """M43 S4: put ``new`` in place of the running component ``old`` (hot swap; see core/hotswap.py)."""
        from .hotswap import swap
        with self._supervise_lock:  # never at the same time as the Supervisor acting on it
            swap(self, old, new)
            self._unhealthy.discard(new.name)
        self.security.audit.record("swapped", component=new.name)

    def __enter__(self) -> AetherCore:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    def health(self) -> dict[str, Health]:
        return {c.name: c.health(self.heartbeat_timeout) for c in self.components.all()}

    def check_health(self) -> dict[str, Health]:
        report = self.health()

        for name in self.supervisor.probation_due():
            self.security.audit.record("probation", component=name)
            self.log.warning("trying quarantined %s again", name)
            try:
                self.restart(name, by_user=False)
            except Exception as exc:
                self.log.error("restart of %s failed: %s", name, exc)
            report[name] = self.components.get(name).health(self.heartbeat_timeout)

        for name, health in report.items():
            if name in self.supervisor.quarantined:
                continue
            if not health.healthy and name not in self._unhealthy:
                self._unhealthy.add(name)
                self.log.warning("%s is unhealthy: %s", name, health.reason)
                self.security.audit.record("unhealthy", component=name, state=str(health.state),
                                           reason=health.reason)
                self._push(self.NAME, self.HEALTH_ALERT, {
                    "component": name,
                    "state": str(health.state),
                    "reason": health.reason,
                })
            if not health.healthy:
                self._supervise(name, health)
            else:
                self._unhealthy.discard(name)
                if health.state is S.RUNNING:
                    self.supervisor.healthy(name)

        self._push(self.NAME, self.HEALTH, {n: h.as_dict() for n, h in report.items()})
        return report

    def _supervise(self, name: str, health: Health) -> None:
        """M15: restart with backoff; past the budget, quarantine (see ``Supervisor``)."""
        if not health.restartable or name in self._suspended or health.state is S.PAUSED:
            return
        with self._supervise_lock:
            self._supervise_locked(name, health)

    def _supervise_locked(self, name: str, health: Health) -> None:
        if self.components.get(name) is None or self.components.get(name).health(self.heartbeat_timeout).healthy:
            return  # restarted by someone else meanwhile
        decision = self.supervisor.decide(name, health.reason)
        if decision == "restart":
            attempt = self.supervisor.attempts(name)
            self.security.audit.record("restart", component=name, attempt=attempt, reason=health.reason)
            self.log.warning("restarting %s (attempt %d): %s", name, attempt, health.reason)
            try:
                self.restart(name, by_user=False)
            except Exception as exc:
                self.log.error("restart of %s failed: %s", name, exc)
            self._unhealthy.discard(name)
        elif decision == "quarantine":
            self.security.audit.record("quarantined", component=name, reason=health.reason)
            self.log.error("quarantined %s after %d restarts: %s", name, self.supervisor.policy.max_restarts,
                           health.reason)
            component = self.components.get(name)
            if component is not None:
                try:
                    component.stop(timeout=1.0)
                except Exception as exc:
                    self.log.error("failed to stop %s: %s", name, exc)
            self._push(self.NAME, self.SECURITY_ALERT, {"component": name, "reason": health.reason,
                                                        "action": "quarantined"})

    def _on_component_state(self, name: str, previous: LifecycleState, state: LifecycleState) -> None:
        self.log.debug("%s: %s -> %s", name, previous, state)
        self._push(self.NAME, self.COMPONENT_STATE, {
            "component": name,
            "previous": str(previous),
            "state": str(state),
        })

    # ------------------------------------------------------------------
    # Core API (called through CoreClient)
    # ------------------------------------------------------------------

    def _suspension(self, caller: str) -> Result | None:
        reason = self._suspended.get(caller)
        if reason is None:
            return None
        return Result.rejected("SUSPENDED", f"{caller} is suspended by the watchdog: {reason}", SECURITY)

    def _push(self, caller: str, name: str, value: Any) -> Result:
        suspended = self._suspension(caller)
        if suspended is not None:
            return suspended
        entry = self.data.lookup(name)
        if entry is None:
            return Result.rejected(CoreError.UNKNOWN_DATA, f"unknown DataType {name}")

        if entry.data_type.provider != caller:
            return Result.rejected(CoreError.NOT_OWNER, f"{caller} does not provide {name}")

        error = entry.data_type.schema.validate(value)
        if error is not None:
            return Result.rejected(*error)

        handle = entry.slot.write(value)
        self._route(handle)
        return Result.accepted(value=handle)

    def _get(self, caller: str, name: str) -> Result:
        entry = self.data.lookup(name)
        if entry is None:
            return Result.rejected(CoreError.UNKNOWN_DATA, f"unknown DataType {name}")

        data_type = entry.data_type
        if data_type.lifetime is Lifetime.EVENT:
            return Result.rejected(CoreError.NOT_AVAILABLE, f"{name} is an EVENT; subscribe to it instead")

        if data_type.provider != caller and not self.security.authorize(caller, Operation.READ, name):
            return Result.rejected(CoreError.NO_PERMISSION, f"{caller} may not READ {name}", SECURITY)

        handle = entry.slot.read()
        if handle is None:
            return Result.rejected(CoreError.NOT_AVAILABLE, f"{name} has no data yet")

        return Result.completed(value=handle)

    def _set(self, caller: str, name: str, value: Any) -> Ticket:
        suspended = self._suspension(caller)
        if suspended is not None:
            return Ticket(suspended)
        entry = self.data.lookup(name)
        if entry is None:
            return Ticket(Result.rejected(CoreError.UNKNOWN_DATA, f"unknown DataType {name}"))

        data_type = entry.data_type
        if not data_type.writable:
            return Ticket(Result.rejected(CoreError.NOT_WRITABLE, f"{name} is not a Target State"))

        error = data_type.schema.validate(value)
        if error is not None:
            return Ticket(Result.rejected(*error))

        if data_type.provider != caller and not self.security.authorize(caller, Operation.WRITE, name):
            return Ticket(Result.rejected(CoreError.NO_PERMISSION, f"{caller} may not WRITE {name}", SECURITY))

        ticket = Ticket(Result.accepted(message=f"queued for {data_type.provider}"))
        if not self._enqueue(data_type.provider, SetRequest(name, value, ticket, caller)):
            return Ticket(Result.rejected(
                CoreError.COMPONENT_UNAVAILABLE, f"{data_type.provider} is not running"
            ))
        return ticket

    def _request(self, caller: str, name: str, params: Any) -> Ticket:
        if not self._running:  # a component still finishing work after stop() gets nothing more done
            return Ticket(Result.rejected(CoreError.COMPONENT_UNAVAILABLE, "Aether is stopped"))
        capability = self._capabilities.get(name)
        if capability is None:
            return Ticket(Result.rejected(CoreError.INVALID_CAPABILITY, f"unknown capability {name}"))

        params = capability.normalize(params)
        error = capability.validate(params)
        if error is not None:
            return Ticket(Result.rejected(*error))

        suspended = self._suspension(caller)
        if suspended is not None:
            return Ticket(suspended)

        if capability.provider != caller:
            decision = self.security.check_request(caller, capability, params)
            if decision.outcome == "deny":
                code = CoreError.NO_PERMISSION if decision.code == "NO_PERMISSION" else decision.code
                return Ticket(Result.rejected(code, decision.reason, SECURITY))
            if decision.outcome == "approval":
                return self._await_approval(caller, capability, params, decision.reason)

        ticket = Ticket(Result.accepted(message=f"queued for {capability.provider}"))
        if not self._enqueue(capability.provider, CapabilityRequest(name, params, ticket, caller)):
            return Ticket(Result.rejected(
                CoreError.COMPONENT_UNAVAILABLE, f"{capability.provider} is not running"
            ))
        return ticket

    def _await_approval(self, caller: str, capability: Capability, params: Any, reason: str) -> Ticket:
        """Hold a HIGH-risk request until an approver answers, or deny it on timeout."""

        holder: list[Ticket] = []
        message_params = params

        def decided(allowed: bool, why: str) -> None:
            ticket = holder[0]
            self._push(self.NAME, self.APPROVAL_RESOLVED, {"id": pending.id, "outcome": why})
            if not allowed:
                ticket.resolve(Result.rejected("NOT_APPROVED", why, SECURITY))
                return
            if not self._enqueue(capability.provider,
                                 CapabilityRequest(capability.name, message_params, ticket, caller)):
                ticket.resolve(Result.rejected(
                    CoreError.COMPONENT_UNAVAILABLE, f"{capability.provider} is not running"))

        pending = self.security.request_approval(caller, capability.name, params, reason, decided)
        timeout = self.security.approval_timeout
        holder.append(Ticket(Result.accepted(
            message="waiting for the user's approval",
            value={"approval_id": pending.id, "timeout": timeout},
        )))
        self.scheduler.call_later(timeout, lambda: self.security.expire(pending.id))
        self.log.warning("approval #%d: %s wants %s (%s)", pending.id, caller, capability.name, reason)
        self._push(self.NAME, self.APPROVAL_REQUESTED, {
            "id": pending.id,
            "component": caller,
            "capability": capability.name,
            "params": json.dumps(params, ensure_ascii=False, default=str),
            "reason": reason,
            "timeout": float(timeout),
        })
        return holder[0]

    def _approve(self, caller: str, approval_id: int, allow: bool) -> Result:
        ok, message = self.security.resolve_approval(caller, approval_id, allow)
        if ok:
            return Result.completed(message=message, source=SECURITY)
        return Result.rejected(CoreError.NO_PERMISSION, message, SECURITY)

    def _capabilities_for(self, caller: str) -> list[Capability]:
        if caller in self._suspended:
            return []
        down = self.supervisor.quarantined
        return [
            c for c in list(self._capabilities.values())
            if c.provider != caller and c.provider not in down and self.security.visible(caller, c)
        ]

    def _enqueue(self, name: str, message: SetRequest | CapabilityRequest) -> bool:
        component = self.components.get(name)
        return component is not None and component.enqueue(message)

    def _route(self, handle: DataHandle) -> None:
        name = handle.name
        provider = handle.data_type.provider

        for consumer in self.router.consumers(name):
            if consumer == provider:
                continue

            component = self.components.get(consumer)
            if component is None or component.state not in ACTIVE:
                continue

            if not self.security.authorize(consumer, Operation.READ, name):
                continue

            component.enqueue(Delivery(handle))
