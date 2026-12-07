"""Policy: the set of granted permissions. Anything not granted is denied.

A policy is frozen when Core starts (M3): from then on nothing at runtime,
including code holding a reference to it, can grant or revoke anything.
"""

from __future__ import annotations

import threading
from typing import Iterable, Mapping

from .permission import Operation, Permission


class Policy:

    def __init__(self, grants: Iterable[Permission] = ()):
        self._grants: list[Permission] = list(grants)
        self._lock = threading.Lock()
        self._frozen = False

    def freeze(self) -> None:
        self._frozen = True

    @property
    def frozen(self) -> bool:
        return self._frozen

    def _check_mutable(self) -> None:
        if self._frozen:
            raise PermissionError("the policy is frozen while Aether runs")

    @classmethod
    def from_dict(cls, data: Mapping[str, Mapping[str, Iterable[str]]]) -> Policy:
        """``{"AetherLM": {"READ": ["User.Input"], "EXEC": ["FileSystem.*"]}}``"""

        policy = cls()
        for component, operations in data.items():
            for operation, targets in operations.items():
                policy.allow(component, operation, *targets)
        return policy

    def allow(self, component: str, operation: Operation | str, *targets: str) -> Policy:
        self._check_mutable()
        op = Operation(operation)
        with self._lock:
            for target in targets:
                permission = Permission(component, op, target)
                if permission not in self._grants:
                    self._grants.append(permission)
        return self

    def revoke(
        self,
        component: str,
        operation: Operation | str | None = None,
        target: str | None = None,
    ) -> int:
        self._check_mutable()
        op = None if operation is None else Operation(operation)

        with self._lock:
            keep = [
                p for p in self._grants
                if not (
                    p.component == component
                    and (op is None or p.operation == op)
                    and (target is None or p.target == target)
                )
            ]
            removed = len(self._grants) - len(keep)
            self._grants = keep
            return removed

    def is_allowed(self, component: str, operation: Operation | str, target: str) -> bool:
        op = Operation(operation)
        with self._lock:
            return any(p.matches(component, op, target) for p in self._grants)

    def grants(self) -> list[Permission]:
        with self._lock:
            return list(self._grants)
