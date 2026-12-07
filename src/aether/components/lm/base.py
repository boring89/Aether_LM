"""Model backend interface. AetherLM never depends on a specific model (spec §59)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class ModelError(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    #: parsed arguments, or None when the model produced invalid JSON
    arguments: dict[str, Any] | None
    raw_arguments: str = ""


@dataclass(frozen=True)
class ModelReply:
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = field(default_factory=tuple)


class ModelBackend(Protocol):

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> ModelReply:
        ...
