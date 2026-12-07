"""Data Registry: DataType name -> provider slot (spec §15)."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from .handle import DataSlot
from .types import DataType


@dataclass(frozen=True)
class DataEntry:
    data_type: DataType
    slot: DataSlot


class DataRegistry:

    def __init__(self):
        self._entries: dict[str, DataEntry] = {}
        self._lock = threading.Lock()

    def register(self, data_type: DataType, slot: DataSlot) -> None:
        with self._lock:
            existing = self._entries.get(data_type.name)
            if existing is not None:
                raise ValueError(
                    f"{data_type.name} is already provided by {existing.data_type.provider}"
                )
            self._entries[data_type.name] = DataEntry(data_type, slot)

    def unregister_provider(self, provider: str) -> list[str]:
        with self._lock:
            names = [n for n, e in self._entries.items() if e.data_type.provider == provider]
            for name in names:
                self._entries.pop(name).slot.release()
            return names

    def lookup(self, name: str) -> DataEntry | None:
        return self._entries.get(name)

    def names(self) -> list[str]:
        return list(self._entries)

    def __contains__(self, name: object) -> bool:
        return name in self._entries
