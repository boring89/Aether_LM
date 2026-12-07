"""Wires the default Aether system: User <-> AetherLM, plus FileSystem."""

from __future__ import annotations

from pathlib import Path

from aether.components.filesystem import FileSystem
from aether.components.lm import AetherLM, LlamaCppModel, ModelBackend
from aether.components.memory import ConversationMemory
from aether.components.ui import INPUT, UserInterface
from aether.config.settings import MODEL_THINKING, MODEL_URL, WORKSPACE_DIR
from aether.core import AetherCore
from aether.security import Operation, Policy, SecurityCore


def default_policy() -> Policy:
    return (
        Policy()
        .allow("AetherLM", Operation.READ, INPUT)
        .allow("User", Operation.READ, "AetherLM.Response")
        .allow("AetherLM", Operation.EXEC, "FileSystem.*")
    )


class Application:

    def __init__(
        self,
        model: ModelBackend | None = None,
        memory: ConversationMemory | None = None,
        workspace: str | Path = WORKSPACE_DIR,
        policy: Policy | None = None,
    ):
        self.core = AetherCore(SecurityCore(policy if policy is not None else default_policy()))

        self.ui = UserInterface()
        self.filesystem = FileSystem(workspace)
        self.lm = AetherLM(model if model is not None else LlamaCppModel(MODEL_URL, chat_template_kwargs={"enable_thinking": MODEL_THINKING}), memory)

        for component in (self.ui, self.filesystem, self.lm):
            self.core.register(component)

    def start(self) -> None:
        self.core.start()

    def stop(self) -> None:
        self.core.stop()

    def __enter__(self) -> Application:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def chat(self, message: str, timeout: float | None = None) -> str:
        result = self.ui.say(message)
        if not result.ok:
            raise RuntimeError(f"input rejected: {result.code} {result.message}")

        reply = self.ui.wait_reply(timeout)
        if reply is None:
            raise TimeoutError("no reply from AetherLM")
        return reply
