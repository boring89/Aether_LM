"""UserInterface component: the user's identity in Aether.

Turns typed text into User.Input, collects replies, and carries the user's
answers to approval requests (M3). Only this identity is an approver by
default; Core verifies it.
"""

from __future__ import annotations

import queue
from typing import Any

from ...core import AbstractComponent, DataHandle, Result, Schema


INPUT = "User.Input"
APPROVAL_REQUESTED = "Core.ApprovalRequested"


class UserInterface(AbstractComponent):
    name = "User"

    def __init__(self, response_type: str = "AetherLM.Response"):
        super().__init__()
        self.response_type = response_type
        self._replies: queue.Queue[str] = queue.Queue()
        self._approvals: queue.Queue[dict[str, Any]] = queue.Queue()
        self.last_actions: list[str] = []

    def define(self, dmz):
        dmz.event(INPUT, Schema.struct(text=str, visitor=Schema(str, optional=True)),
                  "Text typed by the user (or, with visitor, by someone else who talks with Aether)")
        dmz.subscribe(self.response_type, APPROVAL_REQUESTED)

    def say(self, text: str, visitor: str | None = None) -> Result:
        return self.push(INPUT, {"text": text, **({"visitor": visitor} if visitor else {})})

    def on_data(self, handle: DataHandle):
        if handle.name == self.response_type:
            self.last_actions = list(handle.value.get("actions") or [])
            self._replies.put(handle.value["text"])
        elif handle.name == APPROVAL_REQUESTED:
            self._approvals.put(dict(handle.value))

    def wait_reply(self, timeout: float | None = None) -> str | None:
        try:
            return self._replies.get(timeout=timeout)
        except queue.Empty:
            return None

    def next_approval(self, timeout: float | None = 0) -> dict[str, Any] | None:
        try:
            return self._approvals.get(timeout=timeout) if timeout else self._approvals.get_nowait()
        except queue.Empty:
            return None

    def approve(self, approval_id: int, allow: bool = True) -> Result:
        return self._core().approve(approval_id, allow)
