"""DMZ: a component's public interface boundary (spec §34–36, §75)."""

from __future__ import annotations

from ..data.handle import DataSlot
from ..data.types import (
    DataType,
    Kind,
    Lifetime,
    Schema,
    as_schema,
    validate_component_name,
)
from ...security.risk import Risk
from .capability import Capability


class DMZ:
    """Declared once per registration; AetherCore scans it to build its registries.

    ::

        def define(self, dmz):
            dmz.current("Arm.Current.Position", Schema(float, 0, 180))
            dmz.target("Arm.Target.Position", Schema(float, 0, 180))
            dmz.event("Arm.Reached")
            dmz.capability("Arm.Reset")
            dmz.subscribe("Vision.*")
    """

    def __init__(self, owner: str):
        validate_component_name(owner)

        self.owner = owner
        self.types: dict[str, DataType] = {}
        self.slots: dict[str, DataSlot] = {}
        self.capabilities: dict[str, Capability] = {}
        self.subscriptions: list[str] = []

    def clear(self) -> None:
        self.types.clear()
        self.slots.clear()
        self.capabilities.clear()
        self.subscriptions.clear()

    def _check_free(self, name: str) -> None:
        if name in self.types or name in self.capabilities:
            raise ValueError(f"{name} is declared twice in {self.owner}'s DMZ")

    def _add(
        self,
        name: str,
        kind: Kind,
        lifetime: Lifetime,
        schema: Schema | type | None,
        description: str,
    ) -> DataType:
        self._check_free(name)

        data_type = DataType(name, self.owner, kind, lifetime, as_schema(schema), description)
        self.types[name] = data_type
        self.slots[name] = DataSlot(data_type)
        return data_type

    def current(self, name: str, schema: Schema | type | None = None, description: str = "") -> DataType:
        """Current State: what the component actually is right now. Read-only to others."""
        return self._add(name, Kind.CURRENT_STATE, Lifetime.CURRENT, schema, description)

    def target(self, name: str, schema: Schema | type | None = None, description: str = "") -> DataType:
        """Target State: what others ask the component to reach. Writable through set()."""
        return self._add(name, Kind.TARGET_STATE, Lifetime.CURRENT, schema, description)

    def data(
        self,
        name: str,
        schema: Schema | type | None = None,
        description: str = "",
        lifetime: Lifetime = Lifetime.CURRENT,
    ) -> DataType:
        """Data / Observation published with push()."""
        return self._add(name, Kind.DATA, lifetime, schema, description)

    def event(self, name: str, schema: Schema | type | None = None, description: str = "") -> DataType:
        """One-shot Data, only delivered through routing (get() cannot read it)."""
        return self._add(name, Kind.DATA, Lifetime.EVENT, schema, description)

    def capability(self, name: str, params: Schema | None = None, description: str = "",
                   risk: Risk = Risk.MEDIUM) -> Capability:
        self._check_free(name)

        capability = Capability(name, self.owner, params, description, Risk(risk))
        self.capabilities[name] = capability
        return capability

    def subscribe(self, *patterns: str) -> None:
        """Declare interest in DataTypes (fnmatch patterns such as ``Vision.*``)."""

        for pattern in patterns:
            if not isinstance(pattern, str) or not pattern:
                raise ValueError(f"invalid subscription pattern: {pattern!r}")
            if pattern not in self.subscriptions:
                self.subscriptions.append(pattern)
