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
from .base import ModelBackend, ModelError, ToolCall

if TYPE_CHECKING:
    from ...core import AbstractComponent


@dataclass
class LoopResult:
    text: str
    tool_uses: list[tuple[str, str]] = field(default_factory=list)  # (capability, status)
    rounds: int = 0
    expired: bool = False
    widened: bool = False
    offered_chars: int = 0        # size of the tool specs sent, summed over rounds (bandwidth)


MORE_TOOLS = "Mind__MoreTools"
INTERNAL = frozenset({"Mind.Route", "Mind.Observe"})  # plumbing, never offered to the model


class ToolLoop:

    def __init__(self, component: AbstractComponent, model: ModelBackend,
                 max_rounds: int = 4, capability_timeout: float = 30.0, context_tokens: int | None = None,
                 reply_tokens: int = 1536):
        """``context_tokens``: the model's context; each prompt is fitted into it, minus ``reply_tokens``
        (found in the long run, 12-09: a long conversation outgrew 8k and Aether could not answer)."""
        self.context_tokens = context_tokens
        self.reply_tokens = reply_tokens
        self.component = component
        self.model = model
        self.max_rounds = max_rounds
        self.capability_timeout = capability_timeout

    def run(self, messages: list[dict], deadline: float | None = None, *,
            focus: tuple[str, ...] | None = None, max_rounds: int | None = None) -> LoopResult:
        """Run until the model answers without tools. ``deadline`` is a time.monotonic() value.

        ``messages`` is extended in place with the assistant / tool turns.

        ``focus`` (M11): offer only capabilities whose names start with one of
        these prefixes, plus ``Mind__MoreTools``, which widens to everything.
        ``()`` offers no tools but the widening one; None offers all.
        """

        tools, names = self.tool_specs(focus)
        result = LoopResult("")
        anchor = messages[-1] if messages else None  # the message being answered (and all after it) stays
        rounds = self.max_rounds if max_rounds is None else max_rounds
        if focus is not None and tools:
            rounds = max(rounds, 1)  # room to widen, then act

        round_index = 0
        while round_index <= rounds:
            expired = deadline is not None and time.monotonic() >= deadline
            last = round_index >= rounds or expired
            offered = tools if tools and not last else None
            if expired:
                result.expired = True
                messages.append({"role": "user", "content": "Time is up. Reply now with what you have."})
            elif last and tools and round_index > 0:
                messages.append({"role": "user", "content": (
                    "No more tool calls are possible now. Answer in plain text with what you have "
                    "done and found so far; do not write tool calls.")})

            reply = self._chat(messages, offered, anchor)
            result.rounds += 1
            round_index += 1
            if offered:
                result.offered_chars += len(json.dumps(offered, ensure_ascii=False))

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
                if call.name == MORE_TOOLS:
                    tools, names = self.tool_specs(None)
                    result.widened = True
                    rounds = max(rounds, self.max_rounds)
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "content": json.dumps({"status": "COMPLETED",
                                                            "message": "all your tools are available now"})})
                    continue
                if call.name not in names and focus is not None and not result.widened:
                    # a real tool that was only hidden by the focus: widen and run it (focus saves
                    # bandwidth; it is not a permission, SecurityCore still judges the call)
                    tools, full = self.tool_specs(None)
                    if call.name in full:
                        names, result.widened = full, True
                        rounds = max(rounds, self.max_rounds)
                capability, outcome = self.run_tool(call, names)
                status = str(outcome.status)
                if outcome.code and not outcome.ok:
                    status += f"({outcome.code})"
                result.tool_uses.append((capability, status))
                messages.append({"role": "tool", "tool_call_id": call.id, "content": describe(outcome)})

        return result

    def _chat(self, messages: list[dict], offered: list[dict] | None, anchor: dict | None):
        if self.context_tokens is None:
            return self.model.chat(messages, offered)
        budget = self.context_tokens - self.reply_tokens
        # found by identity each round: earlier rounds may already have dropped messages before it
        keep_from = next((i for i, m in enumerate(messages) if m is anchor), len(messages))
        keep_from -= fit(messages, offered, budget, keep_from)
        try:
            return self.model.chat(messages, offered)
        except ModelError as exc:
            if "context" not in str(exc):
                raise
            fit(messages, offered, int(budget * 0.7), keep_from)  # the estimate was short: once, tighter
            return self.model.chat(messages, offered)

    def tool_specs(self, focus: tuple[str, ...] | None = None) -> tuple[list[dict], dict[str, Capability]]:
        tools, names = [], {}
        everything = [c for c in self.component.capabilities() if c.name not in INTERNAL]
        chosen = [c for c in everything if focus is None or c.name.startswith(tuple(focus))]
        hidden = len(everything) - len(chosen)

        for capability in chosen:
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

        if hidden and focus is not None:
            tools.append({"type": "function", "function": {
                "name": MORE_TOOLS,
                "description": f"Unlock your other {hidden} tools (files, screen, memory, web...) if the ones "
                               "offered are not enough for this request",
                "parameters": {"type": "object", "properties": {}}}})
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


def estimate_tokens(value: Any) -> int:
    """A cautious token count: UTF-8 bytes / 3 (about right for Chinese, generous for English)."""
    return len(json.dumps(value, ensure_ascii=False).encode()) // 3 + 1


def fit(messages: list[dict], tools: list[dict] | None, budget: int, keep_from: int) -> int:
    """Drop the oldest conversation (after the system message, before ``keep_from``) until the prompt
    fits ``budget`` tokens; if that is not enough, shorten the system message from its end (where recalled
    memories are). Changes ``messages`` in place; returns how many messages were dropped."""
    used = estimate_tokens(tools or []) + sum(estimate_tokens(m) for m in messages)
    first = 1 if messages and messages[0].get("role") == "system" else 0
    keep_from = min(keep_from, len(messages))
    dropped = 0
    while used > budget and first < keep_from - dropped:
        used -= estimate_tokens(messages.pop(first))
        dropped += 1
    while dropped and first < keep_from - dropped and messages[first].get("role") in ("tool", "assistant"):
        used -= estimate_tokens(messages.pop(first))  # never start the history with an answer to nothing
        dropped += 1
    if used > budget and first:
        system = str(messages[0].get("content") or "")
        cut = max(200, len(system) - (used - budget) * 3)
        if cut < len(system):
            messages[0] = {**messages[0], "content": system[:cut] + "\n…"}
            used = estimate_tokens(tools or []) + sum(estimate_tokens(m) for m in messages)
    # 12-10: tool results of this turn (after the anchor) are never dropped, and one big result alone could
    # overflow the context, so the request failed again at the same size. Shorten the longest ones instead.
    while used > budget:
        results = [i for i, m in enumerate(messages) if m.get("role") == "tool" and len(str(m.get("content") or "")) > 400]
        if not results:
            break
        i = max(results, key=lambda k: len(str(messages[k]["content"])))
        content = str(messages[i]["content"])
        before = estimate_tokens(messages[i])
        keep = max(300, len(content) - (used - budget) * 3)
        messages[i] = {**messages[i], "content": content[:keep] + " …(cut to fit)"}
        used += estimate_tokens(messages[i]) - before
    return dropped
