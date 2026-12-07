"""UserInterface component: turns typed text into User.Input and collects replies."""

from __future__ import annotations

import queue

from ...core import AbstractComponent, DataHandle, Result, Schema


INPUT = "User.Input"


class UserInterface(AbstractComponent):
    name = "User"

    def __init__(self, response_type: str = "AetherLM.Response"):
        super().__init__()
        self.response_type = response_type
        self._replies: queue.Queue[str] = queue.Queue()

    def define(self, dmz):
        dmz.event(INPUT, Schema.struct(text=str), "Text typed by the user")
        dmz.subscribe(self.response_type)

    def say(self, text: str) -> Result:
        return self.push(INPUT, {"text": text})

    def on_data(self, handle: DataHandle):
        if handle.name == self.response_type:
            self._replies.put(handle.value["text"])

    def wait_reply(self, timeout: float | None = None) -> str | None:
        try:
            return self._replies.get(timeout=timeout)
        except queue.Empty:
            return None
