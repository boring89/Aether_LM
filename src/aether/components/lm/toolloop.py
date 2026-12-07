"""The model ↔ capability loop shared by AetherLM (chat) and Cognition (tasks).

The model only ever sees the capabilities its component is allowed to EXEC,
offered as OpenAI-style tools; every call goes through Core and SecurityCore.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ...core import Capability, Result
from .base import ModelBackend, ToolCall

if TYPE_CHECKING:
    from ...core import AbstractComponent


@dataclass
class LoopResult:
    text: str
    tool_uses: list[tuple[str, str]] = field(default_factory=list)  # (capability, status)
    rounds: int = 0
    expired: bool = False


class ToolLoop:

    def __init__(self, component: AbstractComponent, model: ModelBackend,
                 max_rounds: int = 4, capability_timeout: float = 30.0):
        self.component = component
        self.model = model
        self.max_rounds = max_rounds
        self.capability_timeout = capability_timeout

    def run(self, messages: list[dict], deadline: float | None = None) -> LoopResult:
        """Run until the model answers without tools. ``deadline`` is a time.monotonic() value.

        ``messages`` is extended in place with the assistant / tool turns.
        """

        tools, names = self.tool_specs()
        result = LoopResult("")

        for round_index in range(self.max_rounds + 1):
            expired = deadline is not None and time.monotonic() >= deadline
            last = round_index >= self.max_rounds or expired
            offered = tools if tools and not last else None
            if expired:
                result.expired = True
                messages.append({"role": "user", "content": "Time is up. Reply now with what you have."})
            elif last and tools and round_index > 0:
                messages.append({"role": "user", "content": (
                    "No more tool calls are possible now. Answer in plain text with what you have "
                    "done and found so far; do not write tool calls.")})

            reply = self.model.chat(messages, offered)
            result.rounds += 1

            if not (offered and reply.tool_calls):
                result.text = reply.content
                return result

            messages.append({
                "role": "assistant",
                "content": reply.content,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.raw_arguments},
                    }
                    for call in reply.tool_calls
                ],
            })

            for call in reply.tool_calls:
                capability, outcome = self.run_tool(call, names)
                status = str(outcome.status)
                if outcome.code and not outcome.ok:
                    status += f"({outcome.code})"
                result.tool_uses.append((capability, status))
                messages.append({"role": "tool", "tool_call_id": call.id, "content": describe(outcome)})

        return result

    def tool_specs(self) -> tuple[list[dict], dict[str, Capability]]:
        tools, names = [], {}

        for capability in self.component.capabilities():
            function_name = capability.name.replace(".", "__")
            names[function_name] = capability
            parameters = (
                capability.params.to_json_schema()
                if capability.params is not None
                else {"type": "object", "properties": {}}
            )
            tools.append({
                "type": "function",
                "function": {
                    "name": function_name,
                    "description": capability.description or capability.name,
                    "parameters": parameters,
                },
            })

        return tools, names

    def run_tool(self, call: ToolCall, names: dict[str, Capability]) -> tuple[str, Result]:
        capability = names.get(call.name)

        if capability is None:
            return call.name, Result.rejected("INVALID_CAPABILITY", f"unknown tool {call.name}")
        if call.arguments is None:
            return capability.name, Result.rejected("INVALID_TYPE", "arguments must be a JSON object")

        ticket = self.component.request(capability.name, call.arguments)
        if not ticket.ok:
            return capability.name, ticket.result

        timeout = self.capability_timeout
        pending = ticket.result.value
        if isinstance(pending, dict) and "approval_id" in pending:
            # HIGH risk: SecurityCore holds the request until the user answers.
            timeout += float(pending.get("timeout", 0))
        return capability.name, ticket.wait(timeout)


def describe(result: Result) -> str:
    payload: dict[str, Any] = {"status": str(result.status)}
    if result.code:
        payload["code"] = str(result.code)
    if result.message:
        payload["message"] = result.message
    if result.value is not None:
        payload["value"] = result.value
    return json.dumps(payload, ensure_ascii=False, default=str)
