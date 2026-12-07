"""Cognition: runs internal tasks with the language model (M2).

It is a separate component from AetherLM on purpose. SecurityCore identifies
callers by component, so work Aether starts on its own runs under
Cognition's identity, with a narrower policy than chat. Each task gets a
fresh context; nothing enters the user conversation.
"""

from __future__ import annotations

import time

from ...core import AbstractComponent, ComponentError, Result, Schema
from .base import ModelBackend, ModelError
from .toolloop import ToolLoop


RUN_TASK = "Cognition.RunTask"
STATUS = "Cognition.Current.Status"

TASK_PROMPT = (
    "You are Aether's internal task executor. You are running in the background; "
    "no user is reading this conversation and nobody can answer questions. "
    "Complete the task with the tools you have. Use only the tools; do not invent results. "
    "When you are done, reply with a short summary (one to three sentences) of what you did "
    "and what you found. If the task cannot be done, say why in one sentence."
)


class Cognition(AbstractComponent):
    name = "Cognition"

    def __init__(self, model: ModelBackend, *, max_tool_rounds: int = 6,
                 capability_timeout: float = 30.0, default_deadline: float = 180.0,
                 system_prompt: str = TASK_PROMPT):
        super().__init__()
        self.loop = ToolLoop(self, model, max_tool_rounds, capability_timeout)
        self.default_deadline = default_deadline
        self.system_prompt = system_prompt

    def define(self, dmz):
        dmz.capability(
            RUN_TASK,
            Schema.struct(
                task_id=int,
                goal=str,
                context=Schema(str, optional=True),
                deadline=Schema(float, minimum=1, optional=True, description="Seconds"),
            ),
            "Run one internal task to completion",
        )
        dmz.current(STATUS, Schema(str, choices=("idle", "working", "error")), "What Cognition is doing")

    def on_initialize(self):
        self.push(STATUS, "idle")

    def on_request(self, name, params):
        if name != RUN_TASK:
            return super().on_request(name, params)

        deadline = time.monotonic() + float(params.get("deadline", self.default_deadline))
        task = f"Task #{params['task_id']}: {params['goal']}"
        if params.get("context"):
            task += f"\n\nContext:\n{params['context']}"
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": task},
        ]

        self.push(STATUS, "working")
        try:
            result = self.loop.run(messages, deadline)
        except ModelError as exc:
            self._error_count += 1
            self.log.warning("model unavailable: %s", exc)
            self.push(STATUS, "error")
            return Result.failed(ComponentError.UNAVAILABLE, str(exc), source=self.name)

        self.push(STATUS, "idle")
        uses = [f"{capability}:{status}" for capability, status in result.tool_uses]
        summary = result.text.strip() or "(no summary)"
        return Result.completed(source=self.name, value={
            "ok": not result.expired,
            "summary": summary if not result.expired else f"deadline reached: {summary}",
            "tool_uses": uses,
            "rounds": result.rounds,
        })
