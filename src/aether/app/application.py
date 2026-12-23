"""Wires the default Aether system.

Always: User <-> AetherLM, FileSystem, Memory.
With ``autonomy=True`` (M2): Tasks, Cognition, Attention, Reflection and the
Workspace watcher, so Aether creates, runs and finishes tasks on its own.

Safety (M3): risk levels, action filters, budgets, approvals for HIGH-risk
requests, a hash-chained audit log, the watchdog and journaled rollback.

Habitat (M4, ``habitat=True``): the workspace lives inside a sandboxed
process; files, screen and input are reached only through it.

HAL (M5, ``body``): Screen, Keyboard and Mouse components over a driver,
"habitat" or "simulated"; nothing above them knows which. Eye (M6) perceives
it and Body (M7) acts on it with verified actions.

Controlled world (M8, autonomy and a body): an Operator executor acts in the
world on its own, for missions from the user and for mail arriving in the
world, with a checkpoint of the habitat before each task.

Network (M9, ``network=True``): a read-only gateway with firewall and DNS
control. Only chat may use it; internal identities stay offline.

Mind (M11, on by default): small neural modules route each chat request to a
reflex expert (no LLM), to the LLM with only the relevant tools, or to the LLM
with everything, and learn from what the LLM does.

Identity (M14, on unless nothing is kept): an Ed25519 key, a signed life log
and a self-model, so Aether stays the same being across models and machines.

Self-maintenance (M15, on unless nothing is kept): damaged state files are
repaired from snapshots before anything opens them; a Maintenance component
checks and snapshots Aether's state; the core's Supervisor restarts failed
components with backoff and quarantines the ones that keep failing.

Self-modification (M16, ``selfmod=True``): Aether may propose changes to its
own code on a git branch; governance review and sandboxed tests decide if a
proposal is ready, and only the user can apply one (HIGH risk).

Cognitive simulation (M17, ``rehearse=True``): a request that would change
files is first carried out by an isolated Aether on a copy-on-write twin of
the workspace; its effects are judged and applied exactly as rehearsed, or
shown to the user first when they look wrong.

Distributed (M19, ``nodes`` or AETHER_NODES): a daily replica of Aether's
state, sealed and erasure-coded across directories on other devices; any k
of them bring Aether back (``python -m aether.distributed recover``).

VM (M8 VM, ``body="vm"``): a Linux desktop in a Virtualization.framework VM
with no network device; Eye reads its pixels with OCR and Body drives it.

Perception (M10, on by default): images and recordings are read on-device
(Vision OCR and classification, Whisper); the LLM only when they are not
enough. New media in the workspace goes to memory with no LLM task.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from aether.components.autonomy import DEFAULT_RULES, WORLD_RULES, Attention, Reflection, WorkspaceWatcher
from aether.components.filesystem import FileSystem, HabitatBackend, Journal
from aether.drives import Drives
from aether.components.lm import OPERATOR_PROMPT, AetherLM, Cognition, LlamaCppModel, ModelBackend
from aether.components.memory import ConversationMemory, ConversationStorage, Memory, MemoryStore
from aether.components.tasks import Executor, Tasks, TaskStore
from aether.components.ui import INPUT, UserInterface
from aether.config import settings
from aether.core import AetherCore
from aether.habitat import Habitat, HabitatComponent, Limits
from aether.body import Body
from aether.body.motor import Motor
from aether.eye import Eye
from aether.network import Firewall, Gateway, Network
from aether.perception import DesktopAnalyzer, Perception, PerceptionRouter
from aether.vm import VirtualMachine, VMComponent, VMDriver
from aether.mind import Mind, Router
from aether.identity import Identity
from aether.maintenance import Maintenance, StateKeeper
from aether.selfmod import SelfMod, Workspace
from aether.sim import Rehearsal, Sim
from aether.mind.learning import SalienceModel, ValueModel
from aether.components.memory.embed import Embedder
from aether.hal import Driver, HabitatDriver, SimulatedDriver, build_devices
from aether.security import (
    DEFAULT_BUDGETS, AuditLog, BudgetRule, Budgets, Operation, OverwriteFilter, PathFilter, Policy, SecurityCore, SizeFilter,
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
        .allow("User", Operation.EXEC, "VM.*")
        .allow("AetherLM", Operation.EXEC, "VM.*")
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
        .allow("AetherLM", Operation.EXEC, "Memory.Timeline")
        # persistent memory (M12): Aether's own history is kept as episodes
        .allow("Memory", Operation.READ, INPUT)
        .allow("Memory", Operation.READ, "AetherLM.Response")
        .allow("Memory", Operation.READ, "Tasks.Completed")
        .allow("Memory", Operation.READ, "Tasks.Failed")
        .allow("User", Operation.EXEC, "Memory.*")
        .allow("Cognition", Operation.EXEC, "Memory.Timeline")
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
        # the controlled world (M8): the Operator lives in it. It sees through Eye and
        # Screen and changes things only through verified Body actions: no FileSystem,
        # no Habitat, no Tasks. Only the user and Attention (mail) may hand it work,
        # and the world is checkpointed before each of its tasks.
        .allow("Tasks", Operation.EXEC, "Operator.RunTask")
        .allow("Tasks", Operation.EXEC, "Habitat.Checkpoint")
        .allow("Tasks", Operation.EXEC, "VM.Checkpoint")
        .allow("User", Operation.EXEC, "Tasks.Propose")
        .allow("User", Operation.EXEC, "Tasks.List")
        .allow("Operator", Operation.EXEC, "Body.*")
        .allow("Operator", Operation.EXEC, "Screen.Capture")
        .allow("Operator", Operation.EXEC, "Eye.*")
        .allow("Operator", Operation.EXEC, "Memory.Search")
        .allow("Operator", Operation.EXEC, "Memory.Store")
        # the network (M9): chat only, where the user sees what is fetched. Internal work
        # stays offline, so memory and files cannot leak out through URLs on their own.
        .allow("AetherLM", Operation.EXEC, "Network.*")
        .allow("User", Operation.EXEC, "Network.Status")
        # modular cognition (M11): the router decides how much LLM a request needs
        .allow("AetherLM", Operation.EXEC, "Mind.Route")
        .allow("AetherLM", Operation.EXEC, "Mind.Observe")
        .allow("User", Operation.EXEC, "Mind.Stats")
        # cognitive learning (M13): the Mind reads the next message for praise or correction
        .allow("Mind", Operation.READ, INPUT)
        .allow("Attention", Operation.READ, "Mind.Surprise")
        # identity (M14): anyone may ask who Aether is; only the user may have it sign things
        .allow("AetherLM", Operation.EXEC, "Identity.Who")
        .allow("AetherLM", Operation.EXEC, "Identity.History")
        .allow("AetherLM", Operation.EXEC, "Identity.Search")  # 12-10: look before saying what it did
        .allow("AetherLM", Operation.EXEC, "Identity.Verify")
        .allow("User", Operation.EXEC, "Identity.*")
        # drives (M22): Aether's needs. It senses through events, may check itself and keep lessons,
        # nothing else: no files, no network, no body
        .allow("Drives", Operation.READ, INPUT)
        .allow("Drives", Operation.READ, "Mind.Surprise")
        .allow("Drives", Operation.READ, "Mind.Outcome")
        .allow("Drives", Operation.READ, "Maintenance.Problem")
        .allow("Drives", Operation.EXEC, "Maintenance.Check")
        .allow("Drives", Operation.EXEC, "Memory.Store")
        # M24: asleep it tidies memory and dreams over it; its own goals become read-only tasks
        # or proposals for a self-change, which only the user can apply
        .allow("Drives", Operation.EXEC, "Memory.Consolidate")
        .allow("Drives", Operation.EXEC, "Memory.Timeline")
        .allow("Drives", Operation.EXEC, "Memory.Search")
        .allow("Drives", Operation.EXEC, "Memory.Associate")  # M30: the subconscious
        .allow("Drives", Operation.EXEC, "Sight.*")   # M28 (the components exist only with AETHER_SIGHT=1)
        .allow("Drives", Operation.EXEC, "Garden.*")
        .allow("User", Operation.EXEC, "Sight.*")
        .allow("User", Operation.EXEC, "Garden.*")
        .allow("Drives", Operation.EXEC, "Toolbox.*")  # its own modules (AETHER_CRAFT=1)
        .allow("Drives", Operation.EXEC, "Knowledge.*")  # M31: the knowledge map
        .allow("Drives", Operation.EXEC, "Hearing.*")  # M31 (exists only with AETHER_HEARING=1)
        .allow("User", Operation.EXEC, "Hearing.*")
        .allow("Drives", Operation.EXEC, "Video.*")  # M35 (exists only with AETHER_VIDEO=1)
        .allow("User", Operation.EXEC, "Video.*")
        # web reading (M32, only with AETHER_WEB=1): an allowlist of encyclopedia sites, and no URLs
        # from the model: it sends a few search words and reads refs a search returned
        .allow("Drives", Operation.EXEC, "Web.Search")
        .allow("Drives", Operation.EXEC, "Web.Read")
        .allow("Drives", Operation.EXEC, "Web.Weather")  # M33: a fixed place, no words from the model
        .allow("Drives", Operation.EXEC, "Web.Nature")   # M34: a photo seen near that place, for Sight.Keep
        .allow("User", Operation.EXEC, "Web.*")
        .allow("User", Operation.EXEC, "Knowledge.*")
        .allow("AetherLM", Operation.EXEC, "Knowledge.About")
        .allow("User", Operation.EXEC, "Toolbox.List")
        .allow("Drives", Operation.READ, "Tasks.Completed")
        .allow("Drives", Operation.READ, "Tasks.Failed")
        .allow("Drives", Operation.EXEC, "Tasks.Propose")
        .allow("Drives", Operation.EXEC, "Self.Propose")
        # M27: the offline library: read-only, so chat, internal work and the drives may all use it
        .allow("Drives", Operation.EXEC, "Library.*")
        .allow("Drives", Operation.EXEC, "VM.Run")  # M29: its own programs, in the VM's workshop
        .allow("Drives", Operation.EXEC, "VM.Story")  # M30: text adventures
        .allow("Drives", Operation.EXEC, "VM.Chess")  # M30: chess against Stockfish
        .allow("Drives", Operation.EXEC, "VM.Desktop")  # M39 (12-13): using the workshop's desktop
        # M43 S1: the daily exam through Guard: questions, checks, the mark; the key and kept marks stay Guard's
        .allow("Drives", Operation.EXEC, "Guard.Paper")
        .allow("Drives", Operation.EXEC, "Guard.Check")
        .allow("Drives", Operation.EXEC, "Guard.Mark")
        .allow("Drives", Operation.EXEC, "Guard.Scores")
        .allow("User", Operation.EXEC, "Guard.Scores")
        # M43 S3: planning, and the check that a claim comes from what was read
        .allow("Drives", Operation.EXEC, "Guard.Ground")
        .allow("Drives", Operation.EXEC, "Spine.Plan")
        .allow("Drives", Operation.EXEC, "Spine.Step")
        .allow("Drives", Operation.EXEC, "Spine.Report")
        .allow("Drives", Operation.EXEC, "Spine.Learn")  # M43 S5: body habits, learned from her world commands
        .allow("Drives", Operation.EXEC, "Spine.Habit")
        .allow("Drives", Operation.EXEC, "Spine.Look")  # M43 S6: her chess look-ahead
        .allow("Drives", Operation.EXEC, "Spine.Practise")  # M43 S7: her walking practice, at sleep
        .allow("Drives", Operation.EXEC, "Spine.Decode")  # her decoding look, for shifted messages
        .allow("Drives", Operation.EXEC, "World.*")  # M45: the 3D world (exists only with AETHER_WORLD=1)
        .allow("User", Operation.EXEC, "World.*")
        # M42 (docs/m42.md §5): the online VM (exists only with AETHER_VM_NET=1). Its own runs for the drives,
        # status for chat, both for the user; nothing for Cognition, the Operator or Tasks
        .allow("Drives", Operation.EXEC, "Online.Run")
        .allow("User", Operation.EXEC, "Online.*")
        .allow("AetherLM", Operation.EXEC, "Online.Status")
        .allow("AetherLM", Operation.EXEC, "Library.*")
        .allow("Cognition", Operation.EXEC, "Library.*")
        .allow("User", Operation.EXEC, "Library.*")
        .allow("User", Operation.EXEC, "Drives.*")
        .allow("User", Operation.READ, "Drives.Note")
        .allow("AetherLM", Operation.EXEC, "Drives.Status")
        .allow("AetherLM", Operation.EXEC, "Drives.Program")  # 12-11: its real code, before it talks about it
        # self-maintenance (M15): chat may look and snapshot; a rollback is HIGH risk and asks the user
        .allow("AetherLM", Operation.EXEC, "Maintenance.*")
        .allow("User", Operation.EXEC, "Maintenance.*")
        .allow("Attention", Operation.READ, "Maintenance.Problem")
        # self-modification (M16): chat may propose; applying is HIGH risk, so the user decides each time
        .allow("AetherLM", Operation.EXEC, "Self.*")
        .allow("User", Operation.EXEC, "Self.*")
        # cognitive simulation (M17): chat rehearses file changes on a twin before making them
        .allow("AetherLM", Operation.EXEC, "Sim.Rehearse")
        .allow("User", Operation.EXEC, "Sim.*")
        # perception (M10): local and read-only, so chat and internal work may both use it
        .allow("AetherLM", Operation.EXEC, "Perception.*")
        .allow("Cognition", Operation.EXEC, "Perception.Look")
        .allow("Cognition", Operation.EXEC, "Perception.Listen")
        .allow("User", Operation.EXEC, "Perception.Stats")
        .allow("Perception", Operation.READ, "Workspace.FileAdded")
        .allow("Perception", Operation.EXEC, "Memory.Store")
    )


CONSOLIDATE_PROMPT = (
    "You compress Aether's memories. Below are events from one day, oldest first. Write 1 to 3 sentences "
    "that keep what matters later: names, numbers, dates, decisions, preferences, unfinished work. "
    "Write in the language most of the events use. No preamble.")


def consolidator(model: ModelBackend):
    """Memory consolidation by the LLM (M12): a day of episodes -> a short summary."""
    def summarize(texts: list[str]) -> str:
        reply = model.chat([{"role": "system", "content": CONSOLIDATE_PROMPT},
                            {"role": "user", "content": "\n".join(f"- {t}" for t in texts[:40])}])
        return reply.content.strip()
    return summarize


ENCODE_PROMPT = (
    "You index Aether's memories so they can be found later with different words. For the memory below, "
    "give 8 to 14 index terms: synonyms, broader category words, the people/places/things involved, and "
    "translations of the key words into English and Traditional Chinese. Comma-separated, nothing else.")


def encoder(model: ModelBackend):
    """Elaborative encoding by the LLM (M12): a memory -> index terms in both languages."""
    def encode(text: str) -> str:
        reply = model.chat([{"role": "system", "content": ENCODE_PROMPT}, {"role": "user", "content": text[:600]}])
        return reply.content.strip().replace("\n", ", ")
    return encode


def model_name(model: ModelBackend) -> str:
    """What the model calls itself: llama-server's /v1/models id, else the backend's class."""
    if getattr(model, "current", None):  # M20: a FallbackModel names the model that answered last
        url = model.current
    else:
        url = getattr(model, "url", None)
    if url:
        import json
        import urllib.request
        try:
            base = url.split("/v1/")[0]
            request = urllib.request.Request(f"{base}/v1/models")
            if not settings.is_local_url(url) and settings.model_key():
                request.add_header("Authorization", f"Bearer {settings.model_key()}")
            with urllib.request.urlopen(request, timeout=2) as response:
                name = json.load(response)["data"][0]["id"]
                return Path(name).name.removesuffix(".gguf")
        except Exception:
            pass
    return type(getattr(model, "backend", model)).__name__  # the backend under the meter


def workshop_vm(golden: VirtualMachine, host: str | None = None):
    """The workshop's VM (12-13). With AETHER_VM_HOST=local (the default) the Mac's own, exactly as before;
    otherwise the G16's when it answers, with the Mac's as stand-in unless AETHER_VM_FALLBACK=none."""
    host = settings.VM_HOST if host is None else host
    local = VirtualMachine(golden.dir.parent / "vm-work", memory_mb=768)
    if host == "local":
        return local
    import logging
    from aether.vm.machine import VMError
    from aether.vm.remote import RemoteVirtualMachine, SelectingVM, SSHTransport
    fallback = settings.VM_FALLBACK
    if fallback not in ("local", "none"):
        logging.getLogger("aether.vm").warning("AETHER_VM_FALLBACK=%r is neither local nor none: using local", fallback)
        fallback = "local"
    try:
        transport = SSHTransport(host, settings.VM_KEY, settings.VM_KNOWN_HOSTS)
    except VMError as exc:  # a mistyped host must not stop the daemon from starting
        logging.getLogger("aether.vm").error("%s; the G16's VM is not used", exc)
        return SelectingVM(local, None, fallback=fallback, golden=golden)
    remote = RemoteVirtualMachine(transport, "workshop", directory=golden.dir.parent / "vm-work-remote")
    return SelectingVM(local, remote, fallback=fallback, golden=golden)


def online_vm(host: str | None = None):
    """M42: the online VM, ``online`` on the G16 with net=True, or None. Never on this Mac: a Mac VM has no proxy,
    so with AETHER_VM_HOST=local (or a host that is not user@host) there is no online VM at all."""
    import logging
    from aether.vm.machine import VMError, vm_dir
    from aether.vm.online import CALL_TIMEOUT
    from aether.vm.remote import RemoteVirtualMachine, SSHTransport
    host = settings.VM_HOST if host is None else host
    if host == "local":
        logging.getLogger("aether.vm").warning("AETHER_VM_NET=1 needs AETHER_VM_HOST to name the G16: no online VM")
        return None
    try:
        transport = SSHTransport(host, settings.VM_KEY, settings.VM_KNOWN_HOSTS)
    except VMError as exc:
        logging.getLogger("aether.vm").error("%s; no online VM", exc)
        return None
    return RemoteVirtualMachine(transport, "online", directory=vm_dir().parent / "vm-online-remote",
                                call_timeout=CALL_TIMEOUT, net=True)


def workshop_possible(host: str | None = None) -> bool:
    """May the daemon keep a workshop VM? 12-13: as before, only with a provisioned VM on this Mac, unless
    AETHER_VM_HOST names the G16 (which has its own golden image)."""
    host = settings.VM_HOST if host is None else host
    return host != "local" or VirtualMachine().provisioned()


def default_model() -> ModelBackend:
    def backend(url):
        return LlamaCppModel(url, chat_template_kwargs={"enable_thinking": settings.MODEL_THINKING},
                             max_tokens=settings.MODEL_MAX_TOKENS,
                             api_key=None if settings.is_local_url(url) else settings.model_key())
    from aether.components.lm.meter import Metered  # M30: every call is counted, by who made it
    if not settings.MODEL_FALLBACK_URLS:
        return Metered(backend(settings.MODEL_URL))
    from aether.components.lm import FallbackModel  # M20: no single model is required
    urls = [settings.MODEL_URL, *settings.MODEL_FALLBACK_URLS]
    return Metered(FallbackModel([backend(u) for u in urls], names=urls))


class Application:

    def __init__(
        self,
        model: ModelBackend | None = None,
        memory: ConversationMemory | None = None,
        workspace: str | Path = settings.WORKSPACE_DIR,
        policy: Policy | None = None,
        *,
        model_context: int | None = None,
        data_dir: str | Path | None = None,
        autonomy: bool = False,
        reflection_idle: float = 120.0,
        max_internal_per_hour: int = 6,
        approval_timeout: float = 120.0,
        habitat: bool = False,
        habitat_limits: Limits | None = None,
        body: str | Driver | None = "auto",
        task_timeout: float = 300.0,
        operator_rounds: int = 14,
        network: bool | Gateway = False,
        perception: bool | PerceptionRouter = True,
        mind: bool | Router = True,
        vectors: bool | None = None,
        budgets: Budgets | None = None,
        identity: bool | str | Path | None = None,
        maintenance: bool | None = None,
        selfmod: bool | str | Path = False,
        rehearse: bool = False,
        nodes: list | None = None,
        nodes_k: int = 0,
        drives: bool | None = None,
        library: bool | str | Path | None = None,
        workshop: bool = False,
        sight: bool | None = None,
        knowledge: bool | None = None,
        guard: bool | None = None,
        hearing: bool | None = None,
        web: bool | None = None,
        video: bool | None = None,
        craft: bool | None = None,
        world=None,
        world_mirror: bool | None = None,
        online: bool | None = None,
    ):
        """``data_dir``: where memory and tasks are stored; None uses the settings, ":memory:" keeps nothing.

        ``vectors``: sentence vectors for memory search (M12); None means on, unless nothing is kept.
        ``identity``: a directory for Aether's key and life log (M14); None means ``<data>/identity``,
        unless nothing is kept.
        """

        if model is None:  # the real model server: prompts are fitted into its context
            model, model_context = default_model(), model_context or settings.MODEL_CONTEXT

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
        self.keeper: StateKeeper | None = None
        self.boot: dict = {}
        if maintenance is None:
            maintenance = data_dir != ":memory:"
        if maintenance and data_dir != ":memory:":
            # M15: before any store opens its files, apply a staged rollback and repair damage
            self.keeper = StateKeeper(Path(data_dir) if data_dir is not None else settings.DATA_DIR)
            self.boot = self.keeper.preflight()
        mind_path = None if data_dir == ":memory:" else (Path(data_dir) if data_dir is not None
                                                          else settings.DATA_DIR) / "mind" / "intent.json"

        self.security = SecurityCore(
            policy if policy is not None else default_policy(),
            audit=AuditLog(audit_path),
            filters=(
                PathFilter("FileSystem.*"),
                PathFilter("Perception.*"),
                SizeFilter("FileSystem.WriteFile", "content", 100_000),
                SizeFilter("Keyboard.Type", "text", 1_000),
                SizeFilter("Body.Type", "text", 1_000),
                SizeFilter("VM.Desktop", "text", 400),  # M39: the guest's xdotool has 15 s for a type
                SizeFilter("Network.Fetch", "url", 2_000),
                SizeFilter("Online.Run", "code", 20_000),  # M42
                OverwriteFilter(workspace),
            ),
            budgets=budgets if budgets is not None else Budgets(DEFAULT_BUDGETS + (
                BudgetRule("Operator", "Body.*", 300, 3600),
                BudgetRule("*", "Network.Fetch", 120, 3600),
                BudgetRule("Drives", "VM.Desktop", 240, 3600),  # M39: a session is at most ~50 requests
                BudgetRule("Drives", "Online.Run", 20, 3600),  # M42: a session is at most 4 runs
            )),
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
        # "vm" is a real Linux desktop in a virtual machine with no network: pixels, not text.
        if body == "auto":
            body = "habitat" if habitat else None
        self.vm: VMComponent | None = None
        if body == "vm":
            self.vm = VMComponent(VirtualMachine())
            components.append(self.vm)  # registered before the devices that talk to it
            body = VMDriver(self.vm.vm)
        elif workshop and workshop_possible():
            # M29: the VM only as a workshop for Aether's own programs (VM.Run), not as a body:
            # headless, no apps opened, a smaller memory, still no network device; every boot from a fresh
            # clone of the provisioned disk, so nothing that happens at run time can damage it (M30);
            # 12-13: on the G16 when AETHER_VM_HOST names it (workshop_vm)
            golden = VirtualMachine()
            self.vm = VMComponent(workshop_vm(golden), open_apps=(),
                                  fresh_from=golden, on_demand=True, boot_timeout=480.0,
                                  arcade=settings.VM_ARCADE)
            components.append(self.vm)
        self.online = None
        if online is None:  # M42: off unless AETHER_VM_NET=1, and only with the G16 (online_vm says why not)
            online = settings.VM_NET and data_dir != ":memory:"
        if online:
            from aether.vm.online import OnlineComponent
            remote = online_vm()
            if remote is not None:
                base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
                self.online = OnlineComponent(remote, runs_daily=settings.VM_NET_RUNS_DAILY,
                                              state_path=base / "vm-net" / "runs.json",
                                              mirror_path=base / "vm-net" / "log.jsonl")
                components.append(self.online)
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
        if self.vm is not None and isinstance(body, VMDriver):
            # a pixel desktop: OCR scenes, and a pointer that crosses 1024 px in a few steps
            driver = body
            self.eye = Eye(DesktopAnalyzer(lambda frame: driver.last if driver.last and driver.last.number >= frame.number
                                           else driver.capture()))
            self.body = Body(body, Motor(body, max_speed=160.0))
        elif body is not None:
            self.eye = Eye()
            self.body = Body(body)
        if self.body is not None:
            self.devices += [self.eye, self.body]
        if vectors is None:
            vectors = data_dir != ":memory:"
        self.memory = Memory(MemoryStore(memory_db, embedder=Embedder() if vectors else None), episodes=True,
                             summarize=consolidator(model), encode=encoder(model) if vectors else None,
                             salience_model=SalienceModel(mind_path.with_name("salience.json") if mind_path else None))
        self.lm = AetherLM(model, memory, context_tokens=model_context)
        components += [*self.devices, self.ui, self.filesystem, self.memory, self.lm]

        self.perception: Perception | None = None
        if perception:
            router = perception if isinstance(perception, PerceptionRouter) else PerceptionRouter()
            self.perception = Perception(self.filesystem.backend.read_bytes, router)
            components.append(self.perception)

        self.mind: Mind | None = None
        if mind:
            if isinstance(mind, Router):
                self.mind = Mind(mind)
            else:
                value = ValueModel(mind_path.with_name("value.json") if mind_path else None)
                self.mind = Mind(Router(mind_path, value=value))
            components.append(self.mind)

        self.library = None
        hybrid = None
        if library is None:  # M27: the offline library, when one has been built
            library = data_dir != ":memory:" and (Path(data_dir) if data_dir is not None
                                                   else settings.DATA_DIR) / "library" / "library.db"
            library = library if library and Path(library).exists() else False
            if library and settings.LIBRARY_HYBRID:  # 12-18: her own library, searched by meaning too
                from aether.library.hybrid import Hybrid
                hybrid = Hybrid()
        if library:
            from aether.library.component import LibraryComponent
            self.library = LibraryComponent(Path(library), hybrid=hybrid)
            components.append(self.library)

        self.sight = self.garden = None
        if web is None:  # M32: off unless AETHER_WEB=1 (decided here: sight keeps the photos it downloads)
            web = settings.WEB and data_dir != ":memory:"
        nature = ((Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR) / "web" / "nature"
                  if web else None)
        if sight is None:  # M28: off unless AETHER_SIGHT=1
            sight = settings.SIGHT and data_dir != ":memory:"
        if sight:
            from aether.sight.component import GardenComponent, SightComponent
            base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            images = base / "images" if data_dir not in (None, ":memory:") else settings.IMAGES_DIR
            self.sight = SightComponent(images, base / "drawings", keep_from=nature)
            self.garden = GardenComponent(base / "mind" / "garden.json")
            components += [self.sight, self.garden]

        self.hearing = None
        if hearing is None:  # M31: off unless AETHER_HEARING=1
            hearing = settings.HEARING and data_dir != ":memory:"
        if hearing:
            from aether.hearing.component import HearingComponent
            base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            sounds = base / "sounds" if data_dir not in (None, ":memory:") else settings.SOUNDS_DIR
            self.hearing = HearingComponent(sounds, base / "music")
            components.append(self.hearing)

        self.web = None
        if web:
            from aether.web import WebComponent
            base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            self.web = WebComponent(base / "web" / "log.jsonl", daily=settings.WEB_DAILY,
                                    place=(settings.WEATHER_PLACE, settings.WEATHER_LAT, settings.WEATHER_LON),
                                    nature_dir=nature if self.sight is not None else None)
            components.append(self.web)

        self.video = None
        if video is None:  # M35: off unless AETHER_VIDEO=1
            video = settings.VIDEO and data_dir != ":memory:"
        if video:
            from aether.video.component import VideoComponent
            base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            videos = base / "videos" if data_dir not in (None, ":memory:") else settings.VIDEOS_DIR
            hearing_component = self.hearing
            ears = (lambda: hearing_component.kit) if hearing_component is not None else None  # the same ears
            self.video = VideoComponent(videos, base / "video_frames", base / "animations", ears=ears)
            components.append(self.video)

        self.world = None
        if world is None:  # M45: the 3D world, off unless AETHER_WORLD=1; a callable gives the transport (tests)
            from aether import world as world_settings
            world = world_settings.WORLD and data_dir != ":memory:"
        if world:
            from aether import world as world_settings
            from aether.world.bridge import connect as world_connect
            from aether.world.component import WorldComponent
            if world_mirror is None:  # M52: her mirror's picture to her eyes, off unless AETHER_WORLD_MIRROR_SIGHT=1
                world_mirror = world_settings.WORLD_MIRROR_SIGHT
            self.world = WorldComponent(world if callable(world) else (lambda: world_connect(
                world_settings.WORLD_ADDR, world_settings.WORLD_SSH_KEY, world_settings.WORLD_SSH_KNOWN_HOSTS,
                world_settings.WORLD_SSH_COMMAND)),
                drawings=self.sight.drawings if world_mirror and self.sight is not None else None)
            components.append(self.world)

        self.knowledge = None
        if knowledge is None:  # M31: the knowledge map (on unless AETHER_KNOWLEDGE=0)
            knowledge = settings.KNOWLEDGE and data_dir != ":memory:"
        if knowledge:
            from aether.knowledge.component import KnowledgeComponent
            base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            self.knowledge = KnowledgeComponent(base / "mind" / "knowledge.db")
            components.append(self.knowledge)

        self.guard = self.spine = None
        if guard is None:  # M43 S1: the exam's key and marks, out of her reach (on unless AETHER_GUARD=0)
            guard = settings.GUARD and data_dir != ":memory:"
        if guard:
            from aether.guard import GuardComponent
            base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            self.guard = GuardComponent(base / "guard")
            components.append(self.guard)
            from aether.spine import SpineComponent  # M43 S3: the planner, next to the Guard that checks its steps
            self.spine = SpineComponent(base / "spine")
            components.append(self.spine)

        self.toolbox = None
        if craft is None:  # 12-09: off unless AETHER_CRAFT=1
            craft = settings.CRAFT and data_dir != ":memory:"
        if craft:
            from aether.vm.toolbox import ToolboxComponent
            base = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            self.toolbox = ToolboxComponent(base / "toolbox")
            components.append(self.toolbox)

        self.drives: Drives | None = None  # set below; the self-model asks it lazily
        self.identity: Identity | None = None
        if identity is None:
            identity = data_dir != ":memory:"
        if identity:
            directory = Path(identity) if not isinstance(identity, bool) else (
                Path(data_dir) if data_dir is not None else settings.DATA_DIR) / "identity"
            store = self.memory.store
            mind_ref = self.mind
            self.identity = Identity(
                directory, model_name=lambda: model_name(model),
                body=body if isinstance(body, str) else ("vm" if isinstance(body, VMDriver) else type(body).__name__ if body else ""),
                memory_digest=store.digest,
                feelings=lambda: ("\n".join(part for part in (self.drives.feeling(), self.drives.recently()) if part)
                                  if self.drives is not None else None),
                stats=lambda: {"memory": store.stats(),
                               **({"experience": mind_ref.value.experience} if mind_ref and mind_ref.value else {})})
            components.append(self.identity)

        self.replicator = None
        if nodes is None:
            nodes = settings.NODES if data_dir is None else []
        if nodes and self.keeper is not None and self.identity is not None:
            from aether.distributed import Replicator
            keeper = self.keeper
            self.replicator = Replicator(keeper.data, self.identity.keys, list(nodes),
                                         k=nodes_k or max(1, (len(nodes) + 1) // 2),
                                         snapshot=lambda: keeper.root / keeper.snapshot("replica")["name"])

        self.maintenance: Maintenance | None = None
        if self.keeper is not None:
            identity_ref = self.identity
            self.maintenance = Maintenance(
                self.keeper, supervisor_status=self.core.supervisor.status,
                model_url=getattr(model, "url", None),
                verify_life=identity_ref.log.verify if identity_ref else None,
                record=(lambda kind, data: identity_ref.log.append(kind, data)) if identity_ref else None,
                boot=self.boot, upkeep=self._upkeep_jobs())
            components.append(self.maintenance)

        if drives is None:
            drives = data_dir != ":memory:"
        if drives:  # M22: needs, a mood, and behaviour that answers them
            core, lm, maint = self.core, self.lm, self.maintenance

            def health() -> dict:
                states = core.health()
                return {"total": len(states), "unhealthy": sum(not h.healthy for h in states.values()),
                        "quarantined": len(core.supervisor.quarantined)}

            def energy() -> float:
                report = maint.report if maint is not None else {}
                offline = 0.8 if report.get("model_server") is False else 0.0
                return min(1.0, max(offline, len(lm.deferred) / max(1, lm.max_deferred))
                           + 0.3 * bool(report.get("leaks")))

            identity_ref = self.identity
            self.drives = Drives(
                model=model, health=health, energy=energy,
                record=(lambda kind, value: identity_ref.log.append(kind, value)) if identity_ref else None,
                path=None if mind_path is None else mind_path.with_name("drives.json"))
            if mind_path is not None:  # M25: its temperament, inherited and mutated at birth
                from aether.lineage import genome
                genome.apply(self.drives, genome.load(mind_path.parent.parent))
            # M43 S7: her body practises walking at sleep, when she has a body in a real world
            self.drives.walk_practice = bool(self.world is not None and not callable(world)
                                             and settings.WALK_PRACTICE)
            components.append(self.drives)

        self.sim: Sim | None = None
        if rehearse:  # the twin is a clone of the workspace directory, habitat or not
            self.sim = Sim(Rehearsal(model, Path(workspace)))
            components.append(self.sim)

        self.selfmod: SelfMod | None = None
        if selfmod:
            repo = Path(selfmod) if not isinstance(selfmod, bool) else settings.PROJECT_ROOT
            data = Path(data_dir) if data_dir not in (None, ":memory:") else settings.DATA_DIR
            identity_log = self.identity
            mind_ref = self.mind
            self.selfmod = SelfMod(
                Workspace(repo, data / "selfmod", settings.DATA_DIR / "bin"), model,
                store=data / "selfmod" / "proposals.json",
                record=(lambda kind, value: identity_log.log.append(kind, value)) if identity_log else None,
                experts=(lambda: mind_ref.router.experts) if mind_ref else None)
            components.append(self.selfmod)

        self.network: Network | None = None
        if network:
            gateway = network if isinstance(network, Gateway) else Gateway(
                Firewall(allow_domains=settings.NET_ALLOW, deny_domains=settings.NET_DENY))
            self.network = Network(gateway)
            components.append(self.network)

        self.tasks: Tasks | None = None
        self.cognition: Cognition | None = None
        self.operator: Cognition | None = None
        if autonomy:
            executors, rules = {}, DEFAULT_RULES
            if self.body is not None:  # a world to act in (M8)
                self.operator = Cognition(model, name="Operator", system_prompt=OPERATOR_PROMPT,
                                          max_tool_rounds=operator_rounds, default_deadline=task_timeout,
                                          context_tokens=model_context)
                executors["Operator"] = Executor("Operator.RunTask", ("User", "Attention"),
                                                 prepare="VM.Checkpoint" if isinstance(self.driver, VMDriver) else
                                                 "Habitat.Checkpoint" if self.habitat else None)
                rules = DEFAULT_RULES + WORLD_RULES
            self.tasks = Tasks(TaskStore(tasks_db), max_internal_per_hour=max_internal_per_hour,
                               executors=executors, task_timeout=task_timeout)
            self.cognition = Cognition(model, context_tokens=model_context)
            components += [
                self.tasks,
                self.cognition,
                *([self.operator] if self.operator else []),
                Attention(rules),
                Reflection(idle_seconds=reflection_idle),
                WorkspaceWatcher(workspace, workspace_index),
            ]

        for component in components:
            self.core.register(component)

    def _upkeep_jobs(self) -> dict:
        """M18: daily housekeeping, so a life of weeks does not fill the disk or slow every start."""
        def optimize():
            store = self.memory.store
            with store._lock:
                store.conn.execute("PRAGMA optimize")
            return "ok"
        jobs = {
            "journal_pruned": lambda: self.filesystem.journal.prune(),
            "sqlite": optimize,
        }
        if self.replicator is not None:  # M19: a fresh sealed, erasure-coded replica on the nodes, daily
            jobs["replicated"] = lambda: {k: v for k, v in self.replicator.replicate().items() if k != "failed"}
        return jobs

    def start(self) -> None:
        self.core.start()

    def stop(self) -> None:
        self.core.stop()

    def __enter__(self) -> Application:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def mission(self, goal: str, priority: int = 7) -> int:
        """Hand the Operator a goal to complete in the world on its own (M8); returns the task id."""
        if self.operator is None:
            raise RuntimeError("missions need autonomy=True and a body")
        result = self.ui.request("Tasks.Propose", {"goal": goal, "source": "User", "priority": priority,
                                                   "executor": "Operator"}).wait(5)
        if not result.ok:
            raise RuntimeError(f"mission rejected: {result.code} {result.message}")
        return result.value["id"]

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
