"""Component Registry."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import AbstractComponent


class ComponentRegistry:

    def __init__(self):
        self._components: dict[str, AbstractComponent] = {}
        self._lock = threading.Lock()

    def add(self, component: AbstractComponent) -> None:
        with self._lock:
            if component.name in self._components:
                raise ValueError(f"component {component.name} is already registered")
            self._components[component.name] = component

    def remove(self, name: str) -> AbstractComponent:
        with self._lock:
            return self._components.pop(name)

    def get(self, name: str) -> AbstractComponent | None:
        return self._components.get(name)

    def all(self) -> list[AbstractComponent]:
        with self._lock:
            return list(self._components.values())

    def names(self) -> list[str]:
        with self._lock:
            return list(self._components)

    def __contains__(self, name: object) -> bool:
        return name in self._components

    def __len__(self) -> int:
        return len(self._components)
