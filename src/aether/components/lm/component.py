"""AetherLM: the language / reasoning component (spec §53–58).

It only knows Data and Capabilities. It reads user input routed by Core,
and may *request* capabilities; SecurityCore decides whether it is
allowed and the owning component executes (spec §50, principle 5).
"""

from __future__ import annotations

from ...core import AbstractComponent, DataHandle, Schema
from ..memory import ConversationMemory
from .base import ModelBackend, ModelError
from .toolloop import ToolLoop


MEMORY_SEARCH = "Memory.Search"


STATUS_CHOICES = ("idle", "thinking", "error")


class AetherLM(AbstractComponent):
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

    def respond(self, text: str) -> str:
        assert self.memory is not None

        self.memory.add_user(text)
        messages = list(self.memory.get_messages())

        recalled = self.recall(text)
        if recalled:
            # Many chat templates (Qwen's included) accept one system message, first.
            if messages and messages[0]["role"] == "system":
                messages[0] = {"role": "system", "content": f"{messages[0]['content']}\n\n{recalled}"}
            else:
                messages.insert(0, {"role": "system", "content": recalled})

        result = self.loop.run(messages)
        # Ground truth for the user, independent of what the model says it did.
        self.last_actions = [f"{capability}:{status}" for capability, status in result.tool_uses]
        self.memory.add_assistant(result.text)
        return result.text

    def recall(self, text: str) -> str:
        """Long-term memories relevant to ``text``, as a prompt section ("" if none or not allowed)."""

        if self.retrieve <= 0 or not any(c.name == MEMORY_SEARCH for c in self.capabilities()):
            return ""

        ticket = self.request(MEMORY_SEARCH, {"query": text, "limit": self.retrieve})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        if not result.ok or not result.value:
            return ""

        lines = [f"- {hit['text']}" for hit in result.value]
        return "Possibly relevant long-term memories (may be outdated or unrelated):\n" + "\n".join(lines)
