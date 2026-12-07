"""Wires the default Aether system.

Always: User <-> AetherLM, FileSystem, Memory.
With ``autonomy=True`` (M2): Tasks, Cognition, Attention, Reflection and the
Workspace watcher, so Aether creates, runs and finishes tasks on its own.

Safety (M3): risk levels, action filters, budgets, approvals for HIGH-risk
requests, a hash-chained audit log, the watchdog and journaled rollback.

Habitat (M4, ``habitat=True``): the workspace lives inside a sandboxed
process; files, screen and input are reached only through it.

HAL (M5, ``body``): Screen, Keyboard and Mouse components over a driver,
"habitat" or "simulated"; nothing above them knows which.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from aether.components.autonomy import Attention, Reflection, WorkspaceWatcher
from aether.components.filesystem import FileSystem, HabitatBackend, Journal
from aether.components.lm import AetherLM, Cognition, LlamaCppModel, ModelBackend
from aether.components.memory import ConversationMemory, ConversationStorage, Memory, MemoryStore
from aether.components.tasks import Tasks, TaskStore
from aether.components.ui import INPUT, UserInterface
from aether.config import settings
from aether.core import AetherCore
from aether.habitat import Habitat, HabitatComponent, Limits
from aether.body import Body
from aether.eye import Eye
from aether.hal import Driver, HabitatDriver, SimulatedDriver, build_devices
from aether.security import (
    DEFAULT_BUDGETS, AuditLog, Budgets, Operation, OverwriteFilter, PathFilter, Policy, SecurityCore, SizeFilter,
)


def default_policy() -> Policy:
    """Chat acts for the user; Cognition acts on Aether's own initiative and gets less.

    Internal work may read the workspace and read/write its own memory, and
    propose subtasks. It may not write files, reach the network or use any
    capability added later unless a rule here grants it. Chat may write files;
    deleting is HIGH risk, so SecurityCore asks the user every time.
    """

    return (
        Policy()
        # chat
        .allow("AetherLM", Operation.READ, INPUT)
        .allow("User", Operation.READ, "AetherLM.Response")
        .allow("User", Operation.READ, "Core.ApprovalRequested")
        .allow("User", Operation.EXEC, "FileSystem.Rollback")
        .allow("User", Operation.EXEC, "FileSystem.Journal")
        .allow("User", Operation.EXEC, "Habitat.*")
        .allow("AetherLM", Operation.EXEC, "Habitat.*")
        # the body: chat acts through verified Body actions (M7), not raw devices (M5);
        # internal work may only look
        .allow("AetherLM", Operation.EXEC, "Screen.Capture")
        .allow("AetherLM", Operation.EXEC, "Body.*")
        .allow("Cognition", Operation.EXEC, "Screen.Capture")
        # perception (M6)
        .allow("Eye", Operation.READ, "Screen.Current.Frame")
        .allow("AetherLM", Operation.EXEC, "Eye.*")
        .allow("Cognition", Operation.EXEC, "Eye.*")
        .allow("Attention", Operation.READ, "Eye.Event")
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
        approval_timeout: float = 120.0,
        habitat: bool = False,
        habitat_limits: Limits | None = None,
        body: str | Driver | None = "auto",
    ):
        """``data_dir``: where memory and tasks are stored; None uses the settings, ":memory:" keeps nothing."""

        model = model if model is not None else default_model()

        if data_dir == ":memory:":
            conversation_db = memory_db = tasks_db = ":memory:"
            workspace_index = audit_path = journal_dir = None
            snapshot_dir = Path(workspace).parent / "snapshots"
        else:
            data = Path(data_dir) if data_dir is not None else settings.DATA_DIR
            data.mkdir(parents=True, exist_ok=True)
            conversation_db, memory_db = data / "conversation.db", data / "memory.db"
            tasks_db, workspace_index = data / "tasks.db", data / "workspace_index.json"
            audit_path, journal_dir = data / "audit" / "audit.jsonl", data / "journal"
            snapshot_dir = data / "snapshots"

        self.security = SecurityCore(
            policy if policy is not None else default_policy(),
            audit=AuditLog(audit_path),
            filters=(
                PathFilter("FileSystem.*"),
                SizeFilter("FileSystem.WriteFile", "content", 100_000),
                SizeFilter("Keyboard.Type", "text", 1_000),
                SizeFilter("Body.Type", "text", 1_000),
                OverwriteFilter(workspace),
            ),
            budgets=Budgets(DEFAULT_BUDGETS),
            approval_timeout=approval_timeout,
        )
        self.core = AetherCore(self.security)

        if memory is None:
            memory = ConversationMemory(ConversationStorage(conversation_db))

        self.ui = UserInterface()
        components: list = []
        self.habitat: HabitatComponent | None = None
        if habitat:
            limits = habitat_limits or Limits(memory_mb=settings.HABITAT_MEMORY_MB, disk_mb=settings.HABITAT_DISK_MB)
            world = Habitat(workspace, snapshot_dir, limits=limits)
            self.habitat = HabitatComponent(world)
            components.append(self.habitat)  # registered first: FileSystem depends on it
            self.filesystem = FileSystem(backend=HabitatBackend(world), journal=Journal(journal_dir))
        else:
            self.filesystem = FileSystem(workspace, journal=Journal(journal_dir))

        # The body: "auto" means the habitat's devices when there is a habitat, none otherwise.
        if body == "auto":
            body = "habitat" if habitat else None
        if body == "habitat":
            if self.habitat is None:
                raise ValueError("body='habitat' needs habitat=True")
            body = HabitatDriver(self.habitat.habitat)
        elif body == "simulated":
            body = SimulatedDriver()
        self.driver: Driver | None = body
        self.devices = build_devices(body) if body is not None else []
        self.eye: Eye | None = None
        self.body: Body | None = None
        if body is not None:
            self.eye = Eye()
            self.body = Body(body)
            self.devices += [self.eye, self.body]
        self.memory = Memory(MemoryStore(memory_db))
        self.lm = AetherLM(model, memory)
        components += [*self.devices, self.ui, self.filesystem, self.memory, self.lm]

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

    def chat(self, message: str, timeout: float | None = None,
             on_approval: Callable[[dict[str, Any]], bool] | None = None) -> str:
        """Send a message and wait for the reply.

        ``on_approval`` is asked about each HIGH-risk request made while
        answering (True approves). Without it, such requests stay pending and
        expire as denied.
        """

        result = self.ui.say(message)
        if not result.ok:
            raise RuntimeError(f"input rejected: {result.code} {result.message}")

        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if on_approval is not None:
                request = self.ui.next_approval()
                while request is not None:
                    self.ui.approve(request["id"], bool(on_approval(request)))
                    request = self.ui.next_approval()

            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise TimeoutError("no reply from AetherLM")
            reply = self.ui.wait_reply(0.1 if remaining is None else min(0.1, remaining))
            if reply is not None:
                return reply
