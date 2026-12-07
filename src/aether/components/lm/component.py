"""AetherLM: the language / reasoning component (spec §53–58).

It only knows Data and Capabilities. It reads user input routed by Core,
and may *request* capabilities; SecurityCore decides whether it is
allowed and the owning component executes (spec §50, principle 5).
"""

from __future__ import annotations

import json
from typing import Any

from ...core import AbstractComponent, Capability, DataHandle, Result, Schema
from ..memory import ConversationMemory
from .base import ModelBackend, ModelError, ToolCall


STATUS_CHOICES = ("idle", "thinking", "error")


class AetherLM(AbstractComponent):
    name = "AetherLM"

    def __init__(
        self,
        model: ModelBackend,
        memory: ConversationMemory | None = None,
        *,
        input_type: str = "User.Input",
        max_tool_rounds: int = 4,
        capability_timeout: float = 30.0,
        name: str | None = None,
    ):
        super().__init__(name)
        self.model = model
        self.memory = memory
        self.input_type = input_type
        self.max_tool_rounds = max_tool_rounds
        self.capability_timeout = capability_timeout

        self.response_type = f"{self.name}.Response"
        self.status_type = f"{self.name}.Current.Status"

    def define(self, dmz):
        dmz.subscribe(self.input_type)
        dmz.event(self.response_type, Schema.struct(text=str), "Natural-language reply")
        dmz.current(self.status_type, Schema(str, choices=STATUS_CHOICES), "What AetherLM is doing")

    def on_initialize(self):
        if self.memory is None:
            self.memory = ConversationMemory()
        self.push(self.status_type, "idle")

    def on_data(self, handle: DataHandle):
        if handle.name != self.input_type:
            return

        value = handle.value
        text = value.get("text") if hasattr(value, "get") else value
        if not isinstance(text, str) or not text.strip():
            return

        self.push(self.status_type, "thinking")
        try:
            reply = self.respond(text)
        except ModelError as exc:
            # The model backend being down is an operational condition, not a bug.
            self._error_count += 1
            self.log.warning("model unavailable: %s", exc)
            self._report_error(exc)
            return
        except Exception as exc:
            self._report_error(exc)
            raise

        self.push(self.response_type, {"text": reply})
        self.push(self.status_type, "idle")

    def _report_error(self, exc: Exception) -> None:
        self.push(self.status_type, "error")
        self.push(self.response_type, {"text": f"[AetherLM error] {exc}"})

    def respond(self, text: str) -> str:
        assert self.memory is not None

        self.memory.add_user(text)
        messages = list(self.memory.get_messages())
        tools, names = self._tool_specs()

        reply_text = ""
        for round_index in range(self.max_tool_rounds + 1):
            offered = tools if tools and round_index < self.max_tool_rounds else None
            reply = self.model.chat(messages, offered)

            if not (offered and reply.tool_calls):
                reply_text = reply.content
                break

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
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": self._run_tool(call, names),
                })

        self.memory.add_assistant(reply_text)
        return reply_text

    def _tool_specs(self) -> tuple[list[dict], dict[str, Capability]]:
        tools, names = [], {}

        for capability in self.capabilities():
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

    def _run_tool(self, call: ToolCall, names: dict[str, Capability]) -> str:
        capability = names.get(call.name)

        if capability is None:
            result = Result.rejected("INVALID_CAPABILITY", f"unknown tool {call.name}")
        elif call.arguments is None:
            result = Result.rejected("INVALID_TYPE", "arguments must be a JSON object")
        else:
            ticket = self.request(capability.name, call.arguments)
            result = ticket.wait(self.capability_timeout) if ticket.ok else ticket.result

        return _describe(result)


def _describe(result: Result) -> str:
    payload: dict[str, Any] = {"status": str(result.status)}
    if result.code:
        payload["code"] = str(result.code)
    if result.message:
        payload["message"] = result.message
    if result.value is not None:
        payload["value"] = result.value
    return json.dumps(payload, ensure_ascii=False, default=str)
