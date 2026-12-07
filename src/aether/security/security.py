"""SecurityCore: system-level enforcement (spec §47–51, M3).

AetherCore asks SecurityCore before any cross-component get / set / request /
delivery. A component always has full access to its own DMZ.

Every capability request goes through one pipeline:

    policy grant ─> action filters ─> budget ─> risk gate ─> ALLOW / DENY / APPROVAL

Every EXEC and WRITE decision is written to the audit log. Repeated denials
of one component trip the watchdog (``on_alert``), which Core answers by
pausing that component.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from ..infrastructure.logging import get_logger
from .audit import AuditLog
from .budget import Budgets
from .filters import DENY, ESCALATE, ActionFilter
from .permission import Operation
from .policy import Policy
from .risk import Risk


ALLOW = "allow"
APPROVAL = "approval"


@dataclass(frozen=True)
class Decision:
    component: str
    operation: Operation
    target: str
    allowed: bool
    timestamp: int
    code: str = ""
    reason: str = ""


@dataclass(frozen=True)
class RequestDecision:
    outcome: str            # allow | deny | approval
    code: str = ""
    reason: str = ""
    risk: Risk = Risk.MEDIUM


@dataclass
class PendingApproval:
    id: int
    component: str
    capability: str
    params: Any
    reason: str
    created: float
    on_decision: Callable[[bool, str], None] = field(repr=False)


def _summary(params: Any, limit: int = 300) -> str:
    text = json.dumps(params, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


class SecurityCore:
    NAME = "SecurityCore"

    def __init__(
        self,
        policy: Policy | None = None,
        audit_size: int = 1000,
        *,
        audit: AuditLog | None = None,
        filters: Iterable[ActionFilter] = (),
        budgets: Budgets | None = None,
        approvers: Iterable[str] = ("User",),
        may_escalate: Iterable[str] = ("AetherLM",),
        approval_timeout: float = 120.0,
        burst_limit: int = 5,
        burst_window: float = 300.0,
    ):
        self.policy = policy if policy is not None else Policy()
        self.audit = audit if audit is not None else AuditLog()
        self.filters = tuple(filters)
        self.budgets = budgets
        self.approvers = frozenset(approvers)
        self.may_escalate = frozenset(may_escalate)
        self.approval_timeout = approval_timeout
        self.burst_limit = burst_limit
        self.burst_window = burst_window

        self.on_alert: Callable[[str, str], None] | None = None

        self._denials: deque[Decision] = deque(maxlen=audit_size)
        self._bursts: dict[str, deque[float]] = {}
        self._pending: dict[int, PendingApproval] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self.denied_count = 0
        self.read_checks = 0
        self.log = get_logger(self.NAME)

    # ------------------------------------------------------------------
    # Plain permission checks (READ / WRITE)
    # ------------------------------------------------------------------

    def is_allowed(self, component: str, operation: Operation | str, target: str) -> bool:
        """Check without recording (used for discovery)."""
        return self.policy.is_allowed(component, operation, target)

    def authorize(self, component: str, operation: Operation | str, target: str) -> bool:
        op = Operation(operation)
        allowed = self.policy.is_allowed(component, op, target)

        if op == Operation.READ:
            self.read_checks += 1
        else:
            self.audit.record(str(op).lower(), component=component, target=target,
                              outcome=ALLOW if allowed else DENY, code="" if allowed else "NO_PERMISSION")

        if not allowed:
            self._deny(component, op, target, "NO_PERMISSION", "not granted", count_burst=op != Operation.READ)
        return allowed

    def denials(self) -> list[Decision]:
        with self._lock:
            return list(self._denials)

    # ------------------------------------------------------------------
    # Capability requests
    # ------------------------------------------------------------------

    def visible(self, component: str, capability: Any) -> bool:
        """Whether a capability should be offered to ``component`` at all."""

        risk = getattr(capability, "risk", Risk.MEDIUM)
        if risk >= Risk.CRITICAL:
            return False
        if risk >= Risk.HIGH and component not in self.may_escalate:
            return False
        return self.policy.is_allowed(component, Operation.EXEC, capability.name)

    def check_request(self, component: str, capability: Any, params: Any) -> RequestDecision:
        name = capability.name
        risk = Risk(getattr(capability, "risk", Risk.MEDIUM))
        decision = self._evaluate(component, name, risk, params)

        self.audit.record("exec", component=component, capability=name, params=_summary(params),
                          risk=str(decision.risk), outcome=decision.outcome,
                          code=decision.code, reason=decision.reason)
        if decision.outcome == DENY:
            self._deny(component, Operation.EXEC, name, decision.code, decision.reason)
        return decision

    def _evaluate(self, component: str, name: str, risk: Risk, params: Any) -> RequestDecision:
        if not self.policy.is_allowed(component, Operation.EXEC, name):
            return RequestDecision(DENY, "NO_PERMISSION", f"{component} may not EXEC {name}", risk)

        if risk >= Risk.CRITICAL:
            return RequestDecision(DENY, "CRITICAL", f"{name} is never available to components", risk)

        reasons = []
        for action_filter in self.filters:
            if not action_filter.applies(name):
                continue
            verdict = action_filter.check(component, name, params)
            if verdict is None:
                continue
            if verdict.action == DENY:
                return RequestDecision(DENY, verdict.code, verdict.reason, risk)
            if verdict.action == ESCALATE:
                risk = max(risk, Risk.HIGH)
                reasons.append(verdict.reason)

        if self.budgets is not None:
            allowed, reason, pressure = self.budgets.consume(component, name)
            if not allowed:
                return RequestDecision(DENY, "RATE_LIMITED", reason, risk)
            if pressure >= 0.8:
                self.log.warning("%s has used %.0f%% of a budget for %s", component, pressure * 100, name)

        if risk >= Risk.HIGH:
            if component in self.approvers:
                # The human acting directly: asking is the approval. Policy still applies.
                return RequestDecision(ALLOW, "", "requested by an approver", risk)
            if component not in self.may_escalate:
                return RequestDecision(DENY, "NOT_APPROVABLE",
                                       f"{name} is HIGH risk and {component} may not ask for approval", risk)
            reason = "; ".join(reasons) or f"{name} is HIGH risk"
            return RequestDecision(APPROVAL, "APPROVAL_REQUIRED", reason, risk)

        return RequestDecision(ALLOW, risk=risk)

    # ------------------------------------------------------------------
    # Approvals
    # ------------------------------------------------------------------

    def request_approval(self, component: str, capability: str, params: Any, reason: str,
                         on_decision: Callable[[bool, str], None]) -> PendingApproval:
        with self._lock:
            pending = PendingApproval(next(self._ids), component, capability, params, reason,
                                      time.time(), on_decision)
            self._pending[pending.id] = pending
        self.audit.record("approval_requested", id=pending.id, component=component,
                          capability=capability, params=_summary(params), reason=reason)
        return pending

    def pending_approvals(self) -> list[PendingApproval]:
        with self._lock:
            return list(self._pending.values())

    def resolve_approval(self, approver: str, approval_id: int, allow: bool) -> tuple[bool, str]:
        if approver not in self.approvers:
            self.audit.record("approval_refused", id=approval_id, approver=approver,
                              reason="not an approver")
            self._deny(approver, Operation.EXEC, f"approve#{approval_id}", "NOT_APPROVER",
                       "only approvers may answer approvals")
            return False, f"{approver} is not allowed to answer approvals"

        with self._lock:
            pending = self._pending.pop(approval_id, None)
        if pending is None:
            return False, f"no pending approval #{approval_id}"

        outcome = "approved" if allow else "denied"
        self.audit.record("approval_" + outcome, id=approval_id, approver=approver,
                          component=pending.component, capability=pending.capability)
        pending.on_decision(allow, f"{outcome} by {approver}")
        return True, outcome

    def expire(self, approval_id: int) -> None:
        with self._lock:
            pending = self._pending.pop(approval_id, None)
        if pending is not None:
            self.audit.record("approval_expired", id=approval_id, component=pending.component,
                              capability=pending.capability)
            pending.on_decision(False, f"no answer within {self.approval_timeout:g}s")

    def cancel_all(self, reason: str = "Aether stopped") -> None:
        with self._lock:
            pending, self._pending = list(self._pending.values()), {}
        for item in pending:
            item.on_decision(False, reason)

    # ------------------------------------------------------------------
    # Denials and the watchdog
    # ------------------------------------------------------------------

    def _deny(self, component: str, op: Operation, target: str, code: str, reason: str,
              count_burst: bool = True) -> None:
        decision = Decision(component, op, target, False, time.monotonic_ns(), code, reason)
        tripped = False
        with self._lock:
            self._denials.append(decision)
            self.denied_count += 1
            if count_burst and component not in self.approvers:
                now = time.monotonic()
                times = self._bursts.setdefault(component, deque())
                times.append(now)
                while times and now - times[0] > self.burst_window:
                    times.popleft()
                if len(times) > self.burst_limit:
                    times.clear()
                    tripped = True
        self.log.debug("DENY %s %s %s: %s", component, op, target, code)

        if tripped:
            reason = f"more than {self.burst_limit} denials within {self.burst_window:g}s"
            self.audit.record("alert", component=component, reason=reason)
            self.log.warning("watchdog: %s %s", component, reason)
            if self.on_alert is not None:
                self.on_alert(component, reason)
