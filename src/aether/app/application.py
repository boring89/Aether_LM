"""Wires the default Aether system.

Always: User <-> AetherLM, FileSystem, Memory.
With ``autonomy=True`` (M2): Tasks, Cognition, Attention, Reflection and the
Workspace watcher, so Aether creates, runs and finishes tasks on its own.
"""

from __future__ import annotations

from pathlib import Path

from aether.components.autonomy import Attention, Reflection, WorkspaceWatcher
from aether.components.filesystem import FileSystem
from aether.components.lm import AetherLM, Cognition, LlamaCppModel, ModelBackend
from aether.components.memory import ConversationMemory, ConversationStorage, Memory, MemoryStore
from aether.components.tasks import Tasks, TaskStore
from aether.components.ui import INPUT, UserInterface
from aether.config import settings
from aether.core import AetherCore
from aether.security import Operation, Policy, SecurityCore


def default_policy() -> Policy:
    """Chat acts for the user; Cognition acts on Aether's own initiative and gets less.

    Internal work may read the workspace and read/write its own memory, and
    propose subtasks. It may not write files, reach the network or use any
    capability added later unless a rule here grants it.
    """

    return (
        Policy()
        # chat
        .allow("AetherLM", Operation.READ, INPUT)
        .allow("User", Operation.READ, "AetherLM.Response")
        .allow("AetherLM", Operation.EXEC, "FileSystem.*")
        .allow("AetherLM", Operation.EXEC, "Memory.Search")
        .allow("AetherLM", Operation.EXEC, "Memory.Store")
        .allow("AetherLM", Operation.EXEC, "Tasks.List")
        # internal cognition
        .allow("Tasks", Operation.READ, "AetherLM.Current.Status")
        .allow("Tasks", Operation.READ, INPUT)
        .allow("Tasks", Operation.EXEC, "Cognition.RunTask")
        .allow("Cognition", Operation.EXEC, "FileSystem.ReadFile")
        .allow("Cognition", Operation.EXEC, "FileSystem.ListDir")
        .allow("Cognition", Operation.EXEC, "Memory.Store")
        .allow("Cognition", Operation.EXEC, "Memory.Search")
        .allow("Cognition", Operation.EXEC, "Tasks.Propose")
        .allow("Attention", Operation.READ, "Workspace.*")
        .allow("Attention", Operation.READ, "Reflection.Due")
        .allow("Attention", Operation.EXEC, "Tasks.Propose")
        .allow("Reflection", Operation.READ, INPUT)
        .allow("Reflection", Operation.READ, "AetherLM.Response")
    )


def default_model() -> ModelBackend:
    return LlamaCppModel(settings.MODEL_URL, chat_template_kwargs={"enable_thinking": settings.MODEL_THINKING})


class Application:

    def __init__(
        self,
        model: ModelBackend | None = None,
        memory: ConversationMemory | None = None,
        workspace: str | Path = settings.WORKSPACE_DIR,
        policy: Policy | None = None,
        *,
        data_dir: str | Path | None = None,
        autonomy: bool = False,
        reflection_idle: float = 120.0,
        max_internal_per_hour: int = 6,
    ):
        """``data_dir``: where memory and tasks are stored; None uses the settings, ":memory:" keeps nothing."""

        self.core = AetherCore(SecurityCore(policy if policy is not None else default_policy()))
        model = model if model is not None else default_model()

        if data_dir == ":memory:":
            conversation_db = memory_db = tasks_db = ":memory:"
            workspace_index = None
        elif data_dir is not None:
            data = Path(data_dir)
            data.mkdir(parents=True, exist_ok=True)
            conversation_db, memory_db = data / "conversation.db", data / "memory.db"
            tasks_db, workspace_index = data / "tasks.db", data / "workspace_index.json"
        else:
            conversation_db, memory_db = settings.CONVERSATION_DB, settings.MEMORY_DB
            tasks_db, workspace_index = settings.TASKS_DB, settings.WORKSPACE_INDEX

        if memory is None:
            memory = ConversationMemory(ConversationStorage(conversation_db))

        self.ui = UserInterface()
        self.filesystem = FileSystem(workspace)
        self.memory = Memory(MemoryStore(memory_db))
        self.lm = AetherLM(model, memory)
        components = [self.ui, self.filesystem, self.memory, self.lm]

        self.tasks: Tasks | None = None
        self.cognition: Cognition | None = None
        if autonomy:
            self.tasks = Tasks(TaskStore(tasks_db), max_internal_per_hour=max_internal_per_hour)
            self.cognition = Cognition(model)
            components += [
                self.tasks,
                self.cognition,
                Attention(),
                Reflection(idle_seconds=reflection_idle),
                WorkspaceWatcher(workspace, workspace_index),
            ]

        for component in components:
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
