"""AetherLM: the language / reasoning component (spec §53–58).

It only knows Data and Capabilities. It reads user input routed by Core,
and may *request* capabilities; SecurityCore decides whether it is
allowed and the owning component executes (spec §50, principle 5).
"""

from __future__ import annotations

import time

from ...core import AbstractComponent, DataHandle, Schema
from ..memory import ConversationMemory
from .base import ModelBackend, ModelError
from .toolloop import ToolLoop


MEMORY_SEARCH = "Memory.Search"
MIND_ROUTE = "Mind.Route"
IDENTITY_WHO = "Identity.Who"
MIND_OBSERVE = "Mind.Observe"


STATUS_CHOICES = ("idle", "thinking", "error")


class AetherLM(AbstractComponent):
    hang_timeout = None  # M15: its work can take minutes; the model and devices have their own timeouts
    name = "AetherLM"

    def __init__(
        self,
        model: ModelBackend,
        memory: ConversationMemory | None = None,
        *,
        input_type: str = "User.Input",
        max_tool_rounds: int = 8,
        capability_timeout: float = 30.0,
        retrieve: int = 3,
        retrieve_timeout: float = 2.0,
        name: str | None = None,
    ):
        super().__init__(name)
        self.model = model
        self.memory = memory
        self.input_type = input_type
        self.capability_timeout = capability_timeout
        self.retrieve = retrieve
        self.retrieve_timeout = retrieve_timeout
        self.last_actions: list[str] = []
        self.last_route: dict | None = None
        self.loop = ToolLoop(self, model, max_tool_rounds, capability_timeout)

        self.response_type = f"{self.name}.Response"
        self.status_type = f"{self.name}.Current.Status"

    @property
    def max_tool_rounds(self) -> int:
        return self.loop.max_rounds

    @max_tool_rounds.setter
    def max_tool_rounds(self, value: int) -> None:
        self.loop.max_rounds = value

    def define(self, dmz):
        dmz.subscribe(self.input_type)
        dmz.event(
            self.response_type,
            Schema.struct(text=str, actions=Schema(list, optional=True)),
            "Natural-language reply, plus the capability calls that actually ran (capability:status)",
        )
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

        self.push(self.response_type, {"text": reply, "actions": self.last_actions})
        self.push(self.status_type, "idle")

    def _report_error(self, exc: Exception) -> None:
        self.push(self.status_type, "error")
        self.push(self.response_type, {"text": f"[AetherLM error] {exc}"})

    def _allowed(self, capability: str) -> bool:
        return any(c.name == capability for c in self.capabilities())

    def route(self, text: str) -> dict | None:
        """Ask the Mind (M11) how to handle ``text``; None when there is no Mind."""
        if not self._allowed(MIND_ROUTE):
            return None
        ticket = self.request(MIND_ROUTE, {"text": text})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        return result.value if result.ok else None

    def _observe(self, text: str, route: dict, used: list[str], widened: bool = False,
                 expert_failed: bool = False, failures: int = 0) -> None:
        if self._allowed(MIND_OBSERVE):
            self.request(MIND_OBSERVE, {"text": text, "route": route, "used": used, "widened": widened,
                                        "expert_failed": expert_failed, "failures": failures})

    def _run_expert(self, text: str, route: dict) -> str | None:
        """Make the expert's calls as AetherLM; None (back to the LLM) if any fails."""
        from ...mind.experts import render

        plan = route["expert"]
        results, actions = [], []
        for call in plan["calls"]:
            ticket = self.request(call["capability"], call["params"])
            outcome = ticket.wait(self.capability_timeout) if ticket.ok else ticket.result
            actions.append(f"{call['capability']}:{outcome.status}")
            if not outcome.ok:
                self.log.info("expert %s fell back to the LLM: %s %s", plan["expert"], outcome.code, outcome.message)
                return None
            results.append(outcome.value)
        self.last_actions = actions
        return render(plan["expert"], text, plan, results)

    def respond(self, text: str) -> str:
        assert self.memory is not None

        self.memory.add_user(text)
        route = self.route(text)
        self.last_route = route
        if route and route.get("expert"):
            reply = self._run_expert(text, route)
            if reply is not None:
                self._observe(text, route, [a.split(":")[0] for a in self.last_actions])
                self.memory.add_assistant(reply)
                return reply
            self._observe(text, route, [], expert_failed=True)
            route = {**route, "expert": None, "tools": None, "retrieve": self.retrieve, "max_rounds": None}

        messages = list(self.memory.get_messages())

        recalled = "\n\n".join(part for part in (self.who_am_i(),
                                                  self.recall(text, route["retrieve"] if route else None)) if part)
        if recalled:
            # Many chat templates (Qwen's included) accept one system message, first.
            if messages and messages[0]["role"] == "system":
                messages[0] = {"role": "system", "content": f"{messages[0]['content']}\n\n{recalled}"}
            else:
                messages.insert(0, {"role": "system", "content": recalled})

        if route:
            focus = tuple(route["tools"]) if route["tools"] is not None else None
            result = self.loop.run(messages, focus=focus, max_rounds=route["max_rounds"])
            failures = sum(1 for _, status in result.tool_uses if not status.startswith("COMPLETED"))
            self._observe(text, route, [capability for capability, _ in result.tool_uses], result.widened,
                          failures=failures)
        else:
            result = self.loop.run(messages)
        # Ground truth for the user, independent of what the model says it did.
        self.last_actions = [f"{capability}:{status}" for capability, status in result.tool_uses]
        self.memory.add_assistant(result.text)
        return result.text

    def who_am_i(self) -> str:
        """The self-model (M14) as a prompt section, cached for a minute ("" without Identity)."""
        if not self._allowed(IDENTITY_WHO):
            return ""
        cached = getattr(self, "_self_cache", None)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        ticket = self.request(IDENTITY_WHO, {"format": "prompt"})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        text = result.value if result.ok and isinstance(result.value, str) else ""
        self._self_cache = (time.monotonic(), text)
        return text

    def recall(self, text: str, limit: int | None = None) -> str:
        """Long-term memories relevant to ``text``, as a prompt section ("" if none or not allowed)."""

        limit = self.retrieve if limit is None else min(limit, max(self.retrieve, limit))
        if self.retrieve <= 0 or limit <= 0 or not self._allowed(MEMORY_SEARCH):
            return ""

        ticket = self.request(MEMORY_SEARCH, {"query": text, "limit": limit})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        if not result.ok or not result.value:
            return ""

        lines = [f"- {hit['text']}" for hit in result.value]
        return "Possibly relevant long-term memories (may be outdated or unrelated):\n" + "\n".join(lines)
