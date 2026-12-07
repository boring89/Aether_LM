"""Routing table: DataType -> interested components (spec §80–81).

Built when components register; a push is a single dict lookup.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Iterable


class Router:

    def __init__(self):
        self._subscriptions: dict[str, tuple[str, ...]] = {}
        self._table: dict[str, tuple[str, ...]] = {}

    def set_subscriptions(self, component: str, patterns: Iterable[str]) -> None:
        self._subscriptions[component] = tuple(patterns)

    def remove(self, component: str) -> None:
        self._subscriptions.pop(component, None)

    def rebuild(self, data_types: Iterable[str]) -> None:
        subscriptions = list(self._subscriptions.items())

        self._table = {
            name: tuple(
                component
                for component, patterns in subscriptions
                if any(fnmatchcase(name, pattern) for pattern in patterns)
            )
            for name in data_types
        }

    def consumers(self, data_type: str) -> tuple[str, ...]:
        return self._table.get(data_type, ())
