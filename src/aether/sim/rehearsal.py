"""Rehearsal (M17): Aether imagines doing something before it does it.

A request that would change files is first carried out by a second,
isolated Aether (an AetherLM with the same model and the same conversation)
against a twin of the workspace. Nothing it does touches the real world.
Its effects are then judged:

- **rules** for the damage a model typically does by accident: deleting
  files that were not named, losing existing lines while "adding" one,
  shrinking a file by more than half, touching many files at once;
- **the LLM**, asked whether the effects do what was asked and nothing more.

The verdict is ``none`` (nothing would change), ``apply`` (the effects match
the request) or ``confirm`` (show the user what would happen first).
Applying replays the *effects* (not the model's actions) through the real
FileSystem, so what happens is exactly what was rehearsed and judged.

Faults can be injected into the twin (``faults``) to ask "what if a write
fails half-way?" before relying on a plan.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..components.filesystem import FileSystem
from ..components.lm import AetherLM
from ..components.memory import ConversationMemory, ConversationStorage
from ..core import AetherCore
from ..security import AuditLog, Budgets, Operation, Policy, Risk, SecurityCore
from .twin import Effects, Twin

DELETE_WORDS = re.compile(r"delete|remove|erase|clean|tidy|get rid|rename|move|刪|移除|清|整理|重新命名|改名|搬", re.I)
MOVE_WORDS = re.compile(r"\b(rename|move)\b|重新命名|改名|搬|移到", re.I)
ADD_WORDS = re.compile(r"\b(add|append|insert)\b|加|新增|補上|附加", re.I)
JUDGE_PROMPT = (
    "You check a plan before it is carried out. The user asked:\n{request}\n\n"
    "Carrying it out in a safe rehearsal would do exactly this to their files:\n{effects}\n\n"
    "Does that do what the user asked, and nothing more (no extra files changed or deleted, no existing "
    "content lost that the user did not ask to remove)? Answer with one word, MATCH or MISMATCH, then a "
    "colon and a short reason.")


class TwinFileSystem(FileSystem):
    """The twin's FileSystem: deleting needs no approval (nothing real is lost); faults can be injected."""

    def __init__(self, root: Path, faults: dict | None = None):
        super().__init__(root)
        self.faults = dict(faults or {})
        self.writes = 0

    def define(self, dmz):
        super().define(dmz)
        delete = dmz.capabilities["FileSystem.DeleteFile"]
        dmz.capabilities[delete.name] = replace(delete, risk=Risk.MEDIUM)

    def on_request(self, name, params):
        if name == "FileSystem.WriteFile":
            self.writes += 1
            fail_at = self.faults.get("write_fails_at")
            if fail_at is not None and self.writes >= fail_at:
                return self.reject("DISK_FULL", "no space left on device (simulated)")
        return super().on_request(name, params)


@dataclass
class Outcome:
    request: str
    effects: Effects
    reply: str
    tool_uses: list = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    judge: str = ""
    seconds: float = 0.0
    stale: bool = False
    retried: list[str] = field(default_factory=list)  # what the first try would have broken

    @property
    def verdict(self) -> str:
        if self.effects.empty:
            return "none"
        return "confirm" if self.flags else "apply"

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "effects": self.effects.as_dict(), "describe": self.effects.describe(),
                "flags": self.flags, "judge": self.judge, "reply": self.reply, "tool_uses": self.tool_uses,
                "retried": self.retried,
                "seconds": round(self.seconds, 1)}


def rule_flags(request: str, effects: Effects) -> list[str]:
    flags = []
    named = request.lower()
    for path in effects.deleted:
        if not DELETE_WORDS.search(request):
            flags.append(f"deletes {path}, but nothing was said about deleting")
        elif Path(path).name.lower() not in named and Path(path).stem.lower() not in named:
            flags.append(f"deletes {path}, which the request does not name")
    for path, (old, new) in effects.modified.items():
        old_lines = [l for l in old.splitlines() if l.strip()]
        lost = [l for l in old_lines if l not in new.splitlines()]
        if ADD_WORDS.search(request) and not DELETE_WORDS.search(request) and lost:
            flags.append(f"{path}: {len(lost)} existing line(s) lost while adding")
        if len(old) > 40 and len(new) < len(old) / 2:
            flags.append(f"{path}: shrinks from {len(old)} to {len(new)} characters")
    if MOVE_WORDS.search(request):  # a rename or move must carry the content over, line for line
        kept = {line for text in [*effects.created.values(), *(new for _, new in effects.modified.values())]
                for line in text.splitlines()}
        for path, old in effects.deleted.items():
            lost = [line for line in old.splitlines() if line.strip() and line not in kept]
            if lost:
                flags.append(f"{path}: {len(lost)} line(s) of its content are not in the renamed or moved file")
    if len(effects.paths()) > 5:
        flags.append(f"touches {len(effects.paths())} files")
    return flags


class Rehearsal:

    def __init__(self, model, workspace: Path, *, judge: bool = True, max_rounds: int = 8,
                 timeout: float = 600.0, retry: bool = True):
        self.retry = retry
        self.model = model
        self.workspace = Path(workspace)
        self.judge = judge
        self.max_rounds = max_rounds
        self.timeout = timeout

    def run(self, request: str, history: list[dict] | None = None, faults: dict | None = None) -> Outcome:
        """Rehearse; if the rules find accidental damage, think again once with that damage pointed out."""
        started = time.monotonic()
        outcome = self._attempt(request, request, history, faults)
        outcome.flags = rule_flags(request, outcome.effects)
        if outcome.flags and self.retry:
            hint = (f"{request}\n\n(Careful: a first try at this would have done the following, which was not "
                    f"asked for: {'; '.join(outcome.flags)}. Do exactly what was asked and keep everything else. "
                    "To add to a file, append instead of rewriting it.)")
            second = self._attempt(request, hint, history, faults)
            second.flags = rule_flags(request, second.effects)
            if not second.flags and not second.effects.empty:  # doing nothing is not a fix: then ask
                second.retried = outcome.flags
                outcome = second
        if self.judge and not outcome.effects.empty:
            outcome.judge = self._judge(request, outcome.effects)
            if outcome.judge.upper().startswith("MISMATCH"):
                outcome.flags.append("judge: " + outcome.judge.split(":", 1)[-1].strip()[:200])
        outcome.seconds = time.monotonic() - started
        return outcome

    def _attempt(self, request: str, prompt: str, history: list[dict] | None, faults: dict | None) -> Outcome:
        twin = Twin(self.workspace)
        policy = Policy().allow("Rehearsal", Operation.EXEC, "FileSystem.*")
        core = AetherCore(SecurityCore(policy, audit=AuditLog(None), budgets=Budgets(()),
                                       may_escalate=()))
        memory = ConversationMemory(ConversationStorage(":memory:"))
        for message in (history or [])[-8:]:
            if message.get("role") in ("user", "assistant") and isinstance(message.get("content"), str):
                memory._add(message["role"], message["content"])
        filesystem = TwinFileSystem(twin.dir, faults)
        actor = AetherLM(self.model, memory, name="Rehearsal", retrieve=0, max_tool_rounds=self.max_rounds)
        core.register(filesystem)
        core.register(actor)
        try:
            core.start()
            reply = actor.respond(prompt)
            return Outcome(request, twin.effects(), reply, list(actor.last_actions))
        finally:
            core.stop()
            twin.close()

    def _judge(self, request: str, effects: Effects) -> str:
        try:
            reply = self.model.chat([{"role": "user", "content": JUDGE_PROMPT.format(
                request=request, effects=effects.describe())}])
            return reply.content.strip().splitlines()[0][:300] if reply.content.strip() else ""
        except Exception as exc:
            return f"(judge unavailable: {exc})"
