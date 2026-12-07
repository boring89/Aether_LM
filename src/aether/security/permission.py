"""Permission = component + operation + DataType/Capability (spec §48)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase


class Operation(StrEnum):
    READ = "READ"
    WRITE = "WRITE"
    EXEC = "EXEC"


@dataclass(frozen=True)
class Permission:
    """``component`` and ``target`` are fnmatch patterns, e.g. ``Vision.*``."""

    component: str
    operation: Operation
    target: str

    def matches(self, component: str, operation: Operation, target: str) -> bool:
        return (
            self.operation == operation
            and fnmatchcase(component, self.component)
            and fnmatchcase(target, self.target)
        )
