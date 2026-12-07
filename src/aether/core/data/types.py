"""DataType and Schema (spec §13–14, §20, §28)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping

from ..result import CoreError


_COMPONENT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_QUALIFIED_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")


def validate_component_name(name: str) -> None:
    if not isinstance(name, str) or not _COMPONENT_NAME.match(name):
        raise ValueError(f"invalid component name: {name!r}")


def validate_qualified_name(name: str, provider: str) -> None:
    """DataType / Capability names are ``<Provider>.<Name>[.<Name>...]``."""

    if not isinstance(name, str) or not _QUALIFIED_NAME.match(name):
        raise ValueError(f"invalid name: {name!r} (expected e.g. 'Vision.SceneChanged')")

    if name.split(".", 1)[0] != provider:
        raise ValueError(f"{name!r} must start with its provider name {provider!r}")


class Lifetime(StrEnum):
    CURRENT = "CURRENT"
    EVENT = "EVENT"
    PERSISTENT = "PERSISTENT"


class Kind(StrEnum):
    CURRENT_STATE = "CURRENT_STATE"
    TARGET_STATE = "TARGET_STATE"
    DATA = "DATA"


_JSON_TYPES = {
    int: "integer",
    float: "number",
    str: "string",
    bool: "boolean",
    dict: "object",
    list: "array",
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass(frozen=True, eq=False)
class Schema:
    """Minimal structural schema, validated by Core (stage-1 rejection)."""

    type: type = object
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple | None = None
    fields: Mapping[str, Schema] | None = None
    optional: bool = False
    description: str = ""

    @classmethod
    def struct(cls, description: str = "", **fields: Schema | type) -> Schema:
        converted = {
            key: value if isinstance(value, Schema) else Schema(value)
            for key, value in fields.items()
        }
        return cls(dict, fields=MappingProxyType(converted), description=description)

    def validate(self, value: Any, path: str = "value") -> tuple[CoreError, str] | None:
        expected = self.type

        if expected is not object:
            if expected is float:
                matches = _is_number(value)
            elif expected is int:
                matches = isinstance(value, int) and not isinstance(value, bool)
            else:
                matches = isinstance(value, expected)

            if not matches:
                return (
                    CoreError.INVALID_TYPE,
                    f"{path}: expected {expected.__name__}, got {type(value).__name__}",
                )

        if _is_number(value):
            if self.minimum is not None and value < self.minimum:
                return CoreError.INVALID_RANGE, f"{path}: {value} < minimum {self.minimum}"
            if self.maximum is not None and value > self.maximum:
                return CoreError.INVALID_RANGE, f"{path}: {value} > maximum {self.maximum}"

        if self.choices is not None and value not in self.choices:
            return CoreError.INVALID_RANGE, f"{path}: {value!r} not in {list(self.choices)}"

        if self.fields is not None:
            if not isinstance(value, Mapping):
                return CoreError.INVALID_TYPE, f"{path}: expected an object"

            unknown = set(value) - set(self.fields)
            if unknown:
                return CoreError.INVALID_TYPE, f"{path}: unknown fields {sorted(unknown)}"

            for key, schema in self.fields.items():
                if key not in value:
                    if schema.optional:
                        continue
                    return CoreError.INVALID_TYPE, f"{path}.{key}: missing"

                error = schema.validate(value[key], f"{path}.{key}")
                if error is not None:
                    return error

        return None

    def to_json_schema(self) -> dict:
        result: dict[str, Any] = {}

        if self.type in _JSON_TYPES:
            result["type"] = _JSON_TYPES[self.type]
        if self.description:
            result["description"] = self.description
        if self.minimum is not None:
            result["minimum"] = self.minimum
        if self.maximum is not None:
            result["maximum"] = self.maximum
        if self.choices is not None:
            result["enum"] = list(self.choices)
        if self.fields is not None:
            result["type"] = "object"
            result["properties"] = {k: s.to_json_schema() for k, s in self.fields.items()}
            result["required"] = [k for k, s in self.fields.items() if not s.optional]

        return result


ANY = Schema()


def as_schema(value: Schema | type | None) -> Schema:
    if value is None:
        return ANY
    if isinstance(value, Schema):
        return value
    if isinstance(value, type):
        return Schema(value)
    raise TypeError(f"expected Schema or type, got {value!r}")


@dataclass(frozen=True, eq=False)
class DataType:
    name: str
    provider: str
    kind: Kind = Kind.DATA
    lifetime: Lifetime = Lifetime.CURRENT
    schema: Schema = ANY
    description: str = ""

    def __post_init__(self) -> None:
        validate_component_name(self.provider)
        validate_qualified_name(self.name, self.provider)

    @property
    def writable(self) -> bool:
        return self.kind is Kind.TARGET_STATE

    def __repr__(self) -> str:
        return f"DataType({self.name}, {self.kind}, {self.lifetime})"
