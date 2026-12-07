from typing import Protocol


class ModelBackend(Protocol):

    def chat(self, messages: list[dict]) -> str:
        ...
