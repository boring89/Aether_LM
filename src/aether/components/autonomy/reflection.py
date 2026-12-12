"""Reflection: says when the recent conversation is worth consolidating (M2).

It watches the conversation and, after enough turns and once the user has
been quiet for a while, emits ``Reflection.Due`` with a transcript. It never
interrupts an ongoing conversation.
"""

from __future__ import annotations

import time

from ...core import AbstractComponent, DataHandle, Schema


DUE = "Reflection.Due"


class Reflection(AbstractComponent):
    name = "Reflection"
    tick_interval = 1.0

    def __init__(self, *, min_turns: int = 4, idle_seconds: float = 120.0, max_chars: int = 6000,
                 user_input: str = "User.Input", response: str = "AetherLM.Response"):
        super().__init__()
        self.min_turns = min_turns
        self.idle_seconds = idle_seconds
        self.max_chars = max_chars
        self.user_input = user_input
        self.response = response
        self._lines: list[str] = []
        self._user_turns = 0
        self._last_activity = time.monotonic()

    def define(self, dmz):
        dmz.subscribe(self.user_input, self.response)
        dmz.event(DUE, Schema.struct(turns=int, transcript=str), "Recent conversation to consolidate")

    def on_data(self, handle: DataHandle):
        value = handle.value
        text = value.get("text") if hasattr(value, "get") else None
        if not isinstance(text, str) or not text.strip():
            return

        if handle.name == self.user_input:
            # A visitor (Claude, 12-10) is not the user: written as "使用者" its words became facts about the user
            # (12-12 10:37 "使用者 Claude …"; 13 of 17 facts from the visits).
            visitor = value.get("visitor") if hasattr(value, "get") else None
            who = f"{str(visitor).strip()[:40]}（訪客，不是使用者）" if visitor and str(visitor).strip() else "使用者"
            self._lines.append(f"{who}：{text.strip()}")
            self._user_turns += 1
        elif handle.name == self.response:
            self._lines.append(f"Aether：{text.strip()}")
        self._last_activity = time.monotonic()

    def tick(self):
        if self._user_turns < self.min_turns:
            return
        if time.monotonic() - self._last_activity < self.idle_seconds:
            return

        transcript = "\n".join(self._lines)
        if len(transcript) > self.max_chars:
            transcript = "…" + transcript[-self.max_chars:]
        self.push(DUE, {"turns": self._user_turns, "transcript": transcript})
        self._lines.clear()
        self._user_turns = 0
