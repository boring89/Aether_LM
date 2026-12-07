"""DataSlot (producer-owned storage) and DataHandle (consumer reference), spec §16–19."""

from __future__ import annotations

import itertools
import threading
from types import MappingProxyType
from typing import Any

from ..runtime.clock import Clock
from .types import DataType, Lifetime


_slot_ids = itertools.count(1)


class DataSlot:
    """Latest value of one DataType. Lives in the provider's DMZ.

    Core keeps a reference to the slot; it never copies the payload.
    Producers must treat a pushed payload as immutable and push a new
    object for every update.
    """

    def __init__(self, data_type: DataType):
        self.data_type = data_type
        self.instance_id = next(_slot_ids)

        self._lock = threading.Lock()
        self._generation = 0
        self._latest: DataHandle | None = None
        self._released = False

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def released(self) -> bool:
        return self._released

    def write(self, value: Any) -> DataHandle:
        with self._lock:
            if self._released:
                raise RuntimeError(f"{self.data_type.name} slot was released")

            self._generation += 1
            handle = DataHandle(self, self._generation, value, Clock.get_current_time_nanosecond())

            if self.data_type.lifetime is not Lifetime.EVENT:
                self._latest = handle

            return handle

    def read(self) -> DataHandle | None:
        with self._lock:
            return self._latest

    def release(self) -> None:
        with self._lock:
            self._released = True
            self._latest = None


class DataHandle:
    """Read-only reference to one generation of a DataType."""

    __slots__ = ("_slot", "generation", "timestamp", "_value")

    def __init__(self, slot: DataSlot, generation: int, value: Any, timestamp: int):
        self._slot = slot
        self.generation = generation
        self.timestamp = timestamp
        self._value = value

    @property
    def data_type(self) -> DataType:
        return self._slot.data_type

    @property
    def name(self) -> str:
        return self._slot.data_type.name

    @property
    def instance_id(self) -> int:
        return self._slot.instance_id

    @property
    def value(self) -> Any:
        if isinstance(self._value, dict):
            return MappingProxyType(self._value)
        return self._value

    def is_stale(self) -> bool:
        return self._slot.generation != self.generation

    def is_valid(self) -> bool:
        return not self._slot.released

    def __repr__(self) -> str:
        return f"DataHandle({self.name}, generation={self.generation})"
