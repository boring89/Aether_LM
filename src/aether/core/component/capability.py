"""Capability: a discrete operation a component declares (spec §30–33)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...security.risk import Risk
from ..data.types import Schema, validate_qualified_name
from ..result import CoreError


@dataclass(frozen=True, eq=False)
class Capability:
    name: str
    provider: str
    params: Schema | None = None
    description: str = ""
    risk: Risk = Risk.MEDIUM

    def __post_init__(self) -> None:
        validate_qualified_name(self.name, self.provider)

    def normalize(self, params: Any) -> Any:
        if params is None and self.params is not None and self.params.fields is not None:
            return {}
        return params

    def validate(self, params: Any) -> tuple[CoreError, str] | None:
        if self.params is None:
            if params not in (None, {}):
                return CoreError.INVALID_TYPE, f"{self.name} takes no parameters"
            return None

        return self.params.validate(params, "params")

    def __repr__(self) -> str:
        return f"Capability({self.name})"
