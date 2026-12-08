"""SelfMod component (M16): Aether proposes changes to its own code; a human decides.

``Self.Propose {goal, files}``:
1. make a worktree on a new branch from the current commit;
2. the LLM writes SEARCH/REPLACE edits for the files;
3. governance review (``governance.review``): protected paths, escapes,
   weaker tests and new powers are blocked before anything runs;
4. the test suite runs sandboxed; the change must add no failing test;
5. the proposal is kept as ``ready`` (or ``rejected`` / ``failed``, with why).

``Self.Apply {id}`` is HIGH risk, so SecurityCore asks the user every time.
It reviews the branch again (it could have been changed meanwhile), checks
that the files it touches have no uncommitted edits in the user's checkout,
merges the branch, and **hot-swaps** what can be swapped while running
(the reflex experts); anything else takes effect at the next start.
Every proposal and application is signed into the life log (M14).
"""

from __future__ import annotations

import importlib
import json
import time
from pathlib import Path
from typing import Callable

from ..components.lm.base import ModelError
from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from . import grounding
from .governance import PROTECTED, review
from .workspace import SelfModError, Workspace, apply_edits, git

PROPOSED = "Self.Proposed"
APPLIED = "Self.Applied"
MAX_FILE_CHARS = 24_000

FORMAT = """Write each change as an edit block, exactly in this form (not a unified diff, not the whole file):

FILE: path/relative/to/repo.py
<<<<<<< SEARCH
a few lines copied exactly from the current file
=======
the lines that replace them
>>>>>>> REPLACE

For a new file, or to write again a file you created, leave SEARCH empty."""

PROMPT = """You change Aether's own source code. Aether is a Python system; you edit it like a careful engineer.

Goal: {goal}

Rules:
- Change only what the goal needs. Keep the style of the code around it.
- Write each change as an edit block, exactly in this form (SEARCH must match the current text exactly, once):

FILE: path/relative/to/repo.py
<<<<<<< SEARCH
lines as they are now
=======
lines as they should be
>>>>>>> REPLACE

- To create a new file, leave SEARCH empty.
- If the goal needs a test, add one to a test file in tests/.
- Project conventions: tests use the standard library's unittest (pytest is not installed); import the code
  as `from aether.<package> import ...` (never `src.aether`); the test suite runs from the repository root
  with src/ and tests/ on the import path. Use only the Python 3.12 standard library and APIs you are sure
  exist; when unsure, write the logic yourself.
- Never touch these (the change will be refused): {protected}
- Output only edit blocks, nothing else.

Current files:
{files}"""

APPLY_PROMPT = """Some of your edit blocks could not be applied:
{problems}

The blocks that did apply are kept. Write edit blocks again only for what is still missing, against the
files exactly as they are now (shown below). SEARCH must copy the current text exactly; for a file that
does not exist yet, leave SEARCH empty. Output only edit blocks.

""" + FORMAT + """

Current files:
{files}"""

CHECK_PROMPT = """Your edit blocks were applied, but the code they produce is wrong before it even runs:
{problems}

These are facts checked against the real Python standard library; do not argue with them. Fix the code
with more edit blocks against the files exactly as they are now (shown below). Output only edit blocks.

""" + FORMAT + """

Current files:
{files}"""

FIX_PROMPT = """Your change was applied and committed, but these tests now fail that passed before:
{failures}

Test output (end):
{output}
{facts}
Fix it with more edit blocks against the files as they are now (shown below). The tests that were
already there describe behaviour other parts rely on: change your code to keep them passing; do not
weaken or delete them. Output only edit blocks.

""" + FORMAT + """

Current files:
{files}"""


def hot_swap(changed: list[str], experts_holder: Callable[[], dict] | None) -> dict:
    """Swap in new code that is safe to replace while running; report what needs a restart."""
    swapped, restart = [], []
    for path in changed:
        if path == "src/aether/mind/experts.py":
            module = importlib.import_module("aether.mind.experts")
            live = module.EXPERTS  # the dict the router holds
            module = importlib.reload(module)
            fresh = dict(module.EXPERTS)
            live.clear()
            live.update(fresh)
            module.EXPERTS = live  # render() and the router keep using one dict
            if experts_holder is not None:
                holder = experts_holder()
                if holder is not live:
                    holder.clear()
                    holder.update(fresh)
            swapped.append(path)
        elif path.startswith("src/"):
            restart.append(path)
    return {"swapped": swapped, "restart_needed": restart}


class SelfMod(AbstractComponent):
    name = "Self"
    hang_timeout = None  # a proposal runs the LLM and the whole test suite

    def __init__(self, workspace: Workspace, model, *, store: Path | None = None,
                 record: Callable[[str, dict], None] | None = None, experts: Callable[[], dict] | None = None,
                 test: bool = True, attempts: int = 3, clock=time.time):
        super().__init__()
        self.workspace = workspace
        self.model = model
        self.store = store
        self.record = record
        self.experts = experts
        self.test = test
        self.attempts = attempts
        self.clock = clock
        self.proposals: dict[str, dict] = {}
        if store is not None and store.exists():
            self.proposals = json.loads(store.read_text())

    def define(self, dmz):
        dmz.event(PROPOSED, Schema.struct(id=str, status=str, goal=str), "Aether proposed a change to its own code")
        dmz.event(APPLIED, Schema.struct(id=str, swapped=list, restart_needed=list), "A self-change was applied")
        dmz.capability("Self.Propose", Schema.struct(
            goal=Schema(str, description="What to change in Aether's own code, and why"),
            files=Schema(list, description="Repository paths to change or create, e.g. src/aether/mind/experts.py")),
            "Propose a change to Aether's own code: a branch, governance review, sandboxed tests", Risk.MEDIUM)
        dmz.capability("Self.Proposals", None, "Aether's proposed self-changes and their state", Risk.LOW)
        dmz.capability("Self.Show", Schema.struct(id=str), "The diff, review and test result of a proposal", Risk.LOW)
        dmz.capability("Self.Apply", Schema.struct(id=str),
                       "Merge a ready self-change into Aether's code and hot-swap it (the user must approve)",
                       Risk.HIGH)
        dmz.capability("Self.Discard", Schema.struct(id=str), "Drop a proposal and its branch", Risk.LOW)

    # ------------------------------------------------------------------

    def _save(self) -> None:
        if self.store is not None:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.proposals, ensure_ascii=False, indent=1))
            tmp.replace(self.store)

    def _record(self, kind: str, data: dict) -> None:
        if self.record is not None:
            try:
                self.record(kind, data)
            except Exception as exc:
                self.log.warning("could not record %s: %s", kind, exc)

    def _emit(self, name: str, value: dict) -> None:
        if self._client is not None:
            self.push(name, value)

    def _files_text(self, tree: Path, files: list[str]) -> str:
        parts = []
        for relative in files:
            path = tree / relative
            if path.is_file():
                parts.append(f"--- {relative}\n{path.read_text()[:MAX_FILE_CHARS]}")
            else:
                parts.append(f"--- {relative}\n(does not exist yet)")
        return "\n\n".join(parts)

    def propose(self, goal: str, files: list[str], edits: str | None = None) -> dict:
        """Make a proposal; ``edits`` skips the LLM (for tests and evals)."""
        pid = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        while pid in self.proposals:
            pid += "x"
        proposal = {"id": pid, "goal": goal, "files": files, "created": self.clock(), "status": "working"}
        self.proposals[pid] = proposal
        base = self.workspace.head()
        proposal["base"] = base
        tree = self.workspace.create(pid)
        try:
            if edits is None:
                prompt = PROMPT.format(goal=goal, protected=", ".join(PROTECTED),
                                       files=self._files_text(tree, files))
                reply = self.model.chat([{"role": "system", "content": prompt},
                                         {"role": "user", "content": goal}])
                edits = reply.content
            changed: list[str] = []
            proposal["attempts"] = []
            for attempt in range(1, self.attempts + 1):
                proposal["attempts"].append(edits[:8000])
                more, problems = apply_edits(tree, edits, tuple(files), base)
                changed += [p for p in more if p not in changed]
                proposal["changed"] = changed
                if problems == ["no edit blocks found"] and self.model is not None and not proposal.get("reformatted"):
                    # a reply without blocks is a format slip, not a failed attempt: ask once for the format
                    proposal["reformatted"] = True
                    edits = self.model.chat([{"role": "system", "content": PROMPT.format(
                        goal=goal, protected=", ".join(PROTECTED), files=self._files_text(tree, files))},
                        {"role": "user", "content": goal},
                        {"role": "assistant", "content": edits[:6000]},
                        {"role": "user", "content": "That reply had no edit blocks. Answer again with only "
                         "FILE: / <<<<<<< SEARCH / ======= / >>>>>>> REPLACE blocks."}]).content
                    more, problems = apply_edits(tree, edits, tuple(files), base)
                    changed += [p for p in more if p not in changed]
                    proposal["changed"] = changed
                    proposal["attempts"].append(edits[:8000])
                if not problems and not self.workspace.has_changes(tree):
                    problems = ["the edit blocks changed nothing: each REPLACE must differ from its SEARCH"]
                template = APPLY_PROMPT
                if not problems:  # M23: names that do not exist are caught here, with the real ones
                    problems = grounding.check(tree, changed, self.workspace.before(tree, base, changed))
                    if problems:
                        template = CHECK_PROMPT
                        proposal.setdefault("grounded", []).extend(problems)
                if problems:
                    if attempt == self.attempts or self.model is None:
                        proposal.update(status="failed", why=problems)
                        return proposal
                    # some blocks did not apply: show why, with the files as they are now (good blocks stay)
                    edits = self.model.chat([{"role": "system", "content": template.format(
                        problems="\n".join(problems), files=self._files_text(tree, files))},
                        {"role": "user", "content": goal}]).content
                    continue
                proposal["commit"] = self.workspace.commit(tree, f"Aether self-change: {goal[:60]}"
                                                           + (f" (fix {attempt - 1})" if attempt > 1 else ""))
                diff = self.workspace.diff(tree, base)
                proposal["diff"] = diff[:40_000]
                verdict = review(diff, self.workspace.before(tree, base, changed))
                proposal["review"] = verdict.as_dict()
                if not verdict.ok:  # never retried: a governance finding is not a bug to fix
                    proposal.update(status="rejected", why=verdict.violations)
                    return proposal
                if not self.test:
                    break
                baseline = self.workspace.baseline(base)
                result = self.workspace_tests(tree)
                new = sorted(set(result["failed"]) - set(baseline["failed"]))
                proposal["tests"] = {"ran": result["ran"], "baseline_ran": baseline["ran"], "new_failures": new,
                                     "attempt": attempt, "output": result["output"][-1500:] if new else ""}
                if not new and result["ran"] >= baseline["ran"]:
                    break
                if attempt == self.attempts or self.model is None:
                    proposal.update(status="failed", why=new or ["fewer tests ran than on the base commit"])
                    return proposal
                known = grounding.facts(result["output"])
                if known:
                    proposal.setdefault("grounded", []).extend(known)
                edits = self.model.chat([{"role": "system", "content": FIX_PROMPT.format(
                    failures="\n".join(new) or "(fewer tests ran)", output=result["output"][-3000:],
                    facts=("\nChecked against the real standard library:\n" + "\n".join(known) + "\n") if known else "",
                    files=self._files_text(tree, changed))}, {"role": "user", "content": goal}]).content
            proposal["edits"] = "\n".join(proposal["attempts"])[:20_000]
            proposal["status"] = "ready"
            return proposal
        except SelfModError as exc:
            proposal.update(status="failed", why=[str(exc)])
            return proposal
        except ModelError as exc:  # the model timed out or went away mid-proposal: a failed proposal, no crash
            proposal.update(status="failed", why=[f"the model did not answer: {exc}"])
            return proposal
        finally:
            if proposal["status"] != "ready":
                self.workspace.remove(pid)
            self._save()
            self._record("self_change_proposed", {"id": pid, "goal": goal[:200], "status": proposal["status"],
                                                  "commit": proposal.get("commit", "")})
            self._emit(PROPOSED, {"id": pid, "status": proposal["status"], "goal": goal[:200]})

    def workspace_tests(self, tree: Path) -> dict:
        from .workspace import run_tests
        return run_tests(tree, self.workspace.data_bin)

    def apply(self, pid: str) -> dict:
        proposal = self.proposals.get(pid)
        if proposal is None or proposal["status"] != "ready":
            raise SelfModError(f"no ready proposal {pid}")
        repo, branch = self.workspace.repo, f"aether/self/{pid}"
        diff = git(repo, "diff", "--full-index", proposal["base"], branch)
        verdict = review(diff, {p: git(repo, "show", f"{proposal['base']}:{p}", check=False)
                                for p in proposal["changed"]})
        if not verdict.ok:  # the branch changed after the review
            proposal.update(status="rejected", why=verdict.violations)
            self._save()
            raise SelfModError("the branch no longer passes review: " + "; ".join(verdict.violations))
        dirty = [line[3:] for line in git(repo, "status", "--porcelain").splitlines()]
        touched = [p for p in verdict.files if p in dirty]
        if touched:
            raise SelfModError(f"uncommitted edits in {', '.join(touched)}; commit or stash them first")
        done = git(repo, "-c", "user.name=Aether", "-c", "user.email=aether@localhost", "merge", "--no-ff",
                   "-m", f"Apply Aether self-change {pid}: {proposal['goal'][:60]}", branch, check=False)
        if "CONFLICT" in done or git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).strip():
            git(repo, "merge", "--abort", check=False)
            raise SelfModError("the change conflicts with newer code; propose it again")
        swap = hot_swap(proposal["changed"], self.experts)
        proposal.update(status="applied", applied=self.clock(), merge=git(repo, "rev-parse", "HEAD").strip(),
                        **swap)
        self.workspace.remove(pid, branch=False)
        self._save()
        self._record("self_change_applied", {"id": pid, "merge": proposal["merge"], **swap})
        self._emit(APPLIED, {"id": pid, **swap})
        return proposal

    # ------------------------------------------------------------------

    def on_request(self, name, params):
        summary = lambda p: {k: p.get(k) for k in ("id", "goal", "status", "changed", "why", "tests", "swapped",
                                                   "restart_needed")} | {"attempts": len(p.get("attempts") or [])}
        try:
            if name == "Self.Propose":
                files = [str(f) for f in params["files"]]
                return Result.completed(source=self.name, value=summary(self.propose(params["goal"], files)))
            if name == "Self.Proposals":
                return Result.completed(source=self.name, value=[summary(p) for p in self.proposals.values()])
            if name == "Self.Show":
                p = self.proposals.get(params["id"])
                if p is None:
                    return self.reject("NOT_FOUND", params["id"])
                return Result.completed(source=self.name, value={**summary(p), "diff": p.get("diff", "")[:8000],
                                                                 "review": p.get("review")})
            if name == "Self.Apply":
                return Result.completed(source=self.name, value=summary(self.apply(params["id"])))
            if name == "Self.Discard":
                p = self.proposals.pop(params["id"], None)
                if p is not None:
                    self.workspace.remove(params["id"])
                    self._save()
                return Result.completed(source=self.name, value={"discarded": p is not None})
        except SelfModError as exc:
            return self.reject("SELF_CHANGE", str(exc))
        return super().on_request(name, params)
