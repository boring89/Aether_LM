"""Goals Aether sets for itself (M24).

Needs answer the moment; a goal is something Aether decides to get better at over days.

- **Setting.** When enough lessons have gathered since the last goal (or its work keeps going
  worse than it expected) and the user is away, the model is shown the lessons and names one
  goal, why, and a small first step. At most two goals are open at once.
- **Pursuing.** A step is one of:
  - ``TASK``: handed to ``Tasks.Propose`` and run by Cognition, which may only read, remember
    and propose (it cannot change files, use the network or the body);
  - ``CHANGE <file>``: a change to Aether's own reflexes, handed to ``Self.Propose`` (M16):
    a branch, the governance review and the sandboxed tests. It is **never applied** here:
    the user decides, as for every self-change. At most one a day.
- **Following up.** When a step's task ends, the model sees the result and either names the
  next step or declares the goal reached. A goal has at most three steps and a week to live.
- A reached goal is remembered, signed into the life log, and counts as a good outcome
  (competence), so reaching what it set out to do lifts Aether's mood.

Goals show in the self-model, so Aether can say what it is working on, and why.
"""

from __future__ import annotations

import re

GOAL = "Drives.Goal"
TASK_DONE = "Tasks.Completed"
TASK_FAILED = "Tasks.Failed"
MAX_OPEN = 2
MAX_STEPS = 3
LIFETIME = 7 * 86400.0
CHANGEABLE = ("src/aether/mind/experts.py", "src/aether/mind/corpus.py")

GOAL_PROMPT = """You are Aether, deciding what to get better at. Below are lessons you drew from your own
surprises, and how things stand. Choose ONE goal that would make the biggest difference and that you can
work on yourself by reading, remembering and thinking (you cannot change files or use the network for it).

Write exactly three lines:
GOAL: <one sentence, concrete enough to know when it is reached>
WHY: <one sentence that refers to the lessons>
NEEDS: knowledge (it is about knowing or understanding something) or self (it is about changing a habit or
behaviour of your own)
STEP: TASK <a small first step you can finish now, alone, by reading files or your memory and writing down
what you find; not a promise about next time, and not waiting for the user>
BUILDS: <the number of a goal you reached that this one goes deeper into or puts to use, or none>
{change}
Do not repeat a goal you already have. A goal that builds on one you reached (deeper, or put to use) makes
what you learned grow; a new direction is fine too when the lessons point there."""

CHANGE_HINT = """
If the lessons show that a reflex of yours handles a kind of request wrongly, the step may instead be
STEP: CHANGE {files}: <what to change in that file, and the test to add>
(the change is only proposed; the user decides whether it is applied)."""

NEXT_PROMPT = """You are Aether, working on a goal you set yourself.

Goal: {goal}
Steps so far and how they ended:
{steps}

Write exactly one line: either
DONE: <one sentence: what the results above show you achieved or learned, in their words> (only if they show
it; a check will look for each part of it in the results)
or
STEP: TASK <the next small step you can finish now, alone, by reading files or your memory; not a promise
about next time, and not waiting for the user>
or, when it is clear the goal cannot be reached this way,
DROP: <why>"""


class GoalsMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.record``, ``self._did``."""

    lessons_per_goal = 3
    goal_cooldown = 6 * 3600.0
    change_cooldown = 86400.0

    def open_goals(self) -> list[dict]:
        return [g for g in self.inner["goals"] if g["status"] == "active"]

    def _online_busy(self) -> bool:
        """M42: while it is online, no goal is set or followed up (nothing read there may feed Self.Propose or
        Tasks.Propose); they wait for the next tick."""
        busy = getattr(self, "online_busy", None)
        return bool(busy and busy())

    def should_set_goal(self, away: float) -> bool:
        fresh = self.inner["lessons"] - self.inner["lessons_at_goal"]
        return (self.model is not None and not self._online_busy() and len(self.open_goals()) < MAX_OPEN
                and away >= self.idle_before_reflecting and bool(self.inner["recent_lessons"])
                and (fresh >= self.lessons_per_goal or (self.needs.get("competence", 0) >= 0.5 and fresh >= 1))
                and self.clock() - self.inner["last_action"].get("goal", 0.0) >= self.goal_cooldown)

    def _can(self, capability: str) -> bool:
        try:
            return any(c.name == capability for c in self.capabilities())
        except Exception:  # noqa: BLE001 - not registered
            return False

    def set_goal(self) -> dict | None:
        lessons = "\n".join(f"- {text}" for text in self.inner["recent_lessons"][-10:])
        having = "\n".join(f"- {g['text']}" for g in self.open_goals()) or "(none)"
        reached = [g for g in self.inner["goals"] if g.get("status") == "reached"][-3:]
        done = "\n".join(f"- {g['id']}: {g['text']} What came of it: {(g.get('result') or '')[:200]}"
                         for g in reached) or "(none yet)"
        change = CHANGE_HINT.format(files=" or ".join(CHANGEABLE)) if self._can("Self.Propose") else ""
        try:
            reply = self.model.chat([
                {"role": "system", "content": GOAL_PROMPT.format(change=change)},
                {"role": "user", "content": f"Lessons:\n{lessons}\n\nGoals you already have:\n{having}\n\nGoals you reached lately:\n{done}\n\n"
                                            f"Needs (0 fine .. 1 urgent): {self.needs}"}])
        except Exception:  # noqa: BLE001
            return None
        text = re.sub(r"<think>.*?</think>", "", reply.content or "", flags=re.S)
        goal, why = re.search(r"GOAL:\s*(.+)", text), re.search(r"WHY:\s*(.+)", text)
        self.inner["last_action"]["goal"] = self.clock()
        self.inner["lessons_at_goal"] = self.inner["lessons"]
        if not goal:
            return None
        entry = {"id": self.inner["goal_seq"] + 1, "text": goal.group(1).strip()[:300],
                 "why": (why.group(1).strip() if why else "")[:300], "created": self.clock(),
                 "status": "active", "steps": [], "result": ""}
        builds = re.search(r"BUILDS\s*[:：]\s*(?:goal|#|no\.?|目標)?\s*(\d+)", text, re.I)  # 12-27: goals hopped topic to topic; one may go on from another
        if builds and any(g["id"] == int(builds.group(1)) for g in reached):
            entry["builds_on"] = int(builds.group(1))
        if any(g["text"].lower() == entry["text"].lower() for g in self.inner["goals"]):
            return None
        self.inner["goal_seq"] = entry["id"]
        self.inner["goals"] = (self.inner["goals"] + [entry])[-12:]
        if self.record:
            self.record("goal_set", {"id": entry["id"], "goal": entry["text"], "why": entry["why"],
                                     **({"builds_on": entry["builds_on"]} if "builds_on" in entry else {})})
        self._emit(GOAL, {"id": entry["id"], "text": entry["text"], "status": "active"})
        self._did("goal", f"set myself a goal: {entry['text']}", away=True)
        needs = re.search(r"NEEDS:\s*(knowledge|self)", text, re.I)
        if not self._plan(entry, needs.group(1).lower() if needs else "knowledge"):
            return entry
        self._step(entry, text)
        return entry

    def _plan(self, goal: dict, needs: str) -> bool:
        """M43 S3: Spine lays out the goal's steps over her actions. A goal none of her actions can reach is
        dropped at once and says why (12-15, goal 21: a habit to build in herself, worked on with reading tasks
        until three steps ran out). False when the goal was dropped."""
        if not self._can("Spine.Plan"):
            return True
        try:
            available = sorted(c.name for c in self.capabilities())
        except Exception:  # noqa: BLE001
            available = None
        got = self.request("Spine.Plan", {"goal": goal["text"], "kind": goal.get("kind") or "goal",
                                          "needs": needs, "available": available}).wait(30)
        if not (got.ok and isinstance(got.value, dict)):
            return True
        goal.update(plan=got.value["plan_id"], needs=needs,
                    plan_steps=[s["action"] for s in got.value["steps"]])
        if got.value.get("state") == "stuck":
            self._close(goal, "dropped", f"none of the things I can do reaches it ({got.value.get('why')}); "
                                         "it would need a change to my own code")
            return False
        return True

    def _reach(self, goal: dict, claim: str) -> bool:
        """M43 S3: a goal is reached only when Guard finds every sentence of the claim in what was read or done
        for it (docs/m43.md §3: 12-15, goal 20 was closed on a claim the notes did not hold). When Guard says no,
        the goal stays open and keeps the failed check; after two, it is dropped and says why. True when closed
        as reached."""
        if not self._can("Guard.Ground"):
            self._close(goal, "reached", claim)
            return True
        sources = [s.get("result") or "" for s in goal["steps"] if s.get("status") == "done"]
        sources += [s.get("text") or "" for s in goal["steps"] if s.get("kind") == "reading"]
        got = self.request("Guard.Ground", {"claim": claim, "sources": sources}).wait(30)
        verdict = got.value if got.ok and isinstance(got.value, dict) else {"ok": False, "unsupported": []}
        if goal.get("plan"):
            self.request("Spine.Report", {"plan_id": goal["plan"], "action": "check", "ok": bool(verdict["ok"]),
                                          "note": "; ".join(verdict.get("unsupported") or [])[:200]}).wait(30)
        if verdict["ok"]:
            self._close(goal, "reached", claim)
            return True
        goal.setdefault("checks", []).append({"claim": claim[:300], "unsupported": (verdict.get("unsupported")
                                                                                     or [])[:3]})
        if self.record:
            self.record("goal_unproven", {"id": goal["id"], "claim": claim[:300],
                                          "unsupported": (verdict.get("unsupported") or [])[:3]})
        if len(goal["checks"]) >= 2:
            self._close(goal, "dropped", "what I concluded was not in what I read: "
                                         + ((verdict.get("unsupported") or [claim])[0])[:200])
        return False

    def _step(self, goal: dict, text: str) -> None:
        """Start the step the model named in ``text`` (a TASK or a CHANGE); none if it named none."""
        if len(goal["steps"]) >= MAX_STEPS:
            return
        change = re.search(r"STEP:\s*CHANGE\s+(\S+?):\s*(.+)", text)
        task = re.search(r"STEP:\s*(?:TASK\s+)?(.+)", text)
        if change and change.group(1) in CHANGEABLE and self._can("Self.Propose") and \
                self.clock() - self.inner["last_action"].get("change", 0.0) >= self.change_cooldown:
            self.inner["last_action"]["change"] = self.clock()
            name = change.group(1)
            test = f"tests/test_goal_{goal['id']}_{len(goal['steps']) + 1}.py"
            result = self.request("Self.Propose", {
                "goal": f"{change.group(2).strip()[:400]} Add a new test file {test} for it.",
                "files": [name, test]}).wait(1800)
            value = result.value if result.ok and isinstance(result.value, dict) else {}
            status = value.get("status", "failed")
            goal["steps"].append({"kind": "change", "text": change.group(2).strip()[:300], "proposal": value.get("id"),
                                  "status": "done" if status == "ready" else "failed",
                                  "result": f"proposal {value.get('id')} is {status}"
                                            + (": " + "; ".join(map(str, value.get("why") or []))[:200]
                                               if value.get("why") else "")})
            if status == "ready":
                self.tell(f"For my goal “{goal['text']}” I prepared a change to my own code. It passed the review "
                          f"and the tests; it is not applied. See it with /self show {value.get('id')}.")
            return
        if change:  # a change it may not make now (no self-modification here, another file, or one today already)
            goal["steps"].append({"kind": "change", "text": change.group(2).strip()[:300], "proposal": None,
                                  "status": "failed", "result": "a self-change is not possible right now"})
            return
        if task:
            step = {"kind": "task", "text": task.group(1).strip()[:300], "task": None, "status": "open", "result": ""}
            if self._can("Tasks.Propose"):
                result = self.request("Tasks.Propose", {
                    "goal": step["text"], "source": "Drives", "priority": 3,
                    "context": f"A step towards a goal I set myself: {goal['text']}"}).wait(30)
                if result.ok and isinstance(result.value, dict):
                    step["task"] = result.value.get("id")
                else:
                    step.update(status="failed", result=f"could not queue: {result.code} {result.message}"[:200])
            else:
                step.update(status="noted", result="no background tasks here; kept as an intention")
            goal["steps"].append(step)

    def on_task(self, value: dict, ok: bool) -> None:
        for goal in self.open_goals():
            for step in goal["steps"]:
                if step.get("task") == value.get("id") and step["status"] == "open":
                    step.update(status="done" if ok else "failed", result=str(value.get("result", ""))[:500])
                    goal["review"] = True

    def pursue(self) -> list[int]:
        """Follow up goals whose step ended, and retire the ones that are too old."""
        touched = []
        if self._online_busy():
            return touched
        now = self.clock()
        for goal in self.open_goals():
            if now - goal["created"] > LIFETIME:
                self._close(goal, "dropped", "a week passed without reaching it")
                touched.append(goal["id"])
            elif goal.pop("review", False) or any(
                    s["kind"] == "change" and s["status"] == "failed" and not s.get("reviewed")
                    for s in goal["steps"]):
                for step in goal["steps"]:  # a failed change ends at once: think once about what to do instead
                    if step["kind"] == "change":  # (a ready one waits for the user's decision)
                        step["reviewed"] = True
                self._review(goal)
                touched.append(goal["id"])
        return touched

    def _review(self, goal: dict) -> None:
        if self.model is None:
            return
        steps = "\n".join(f"{i + 1}. {s['text']} -> {s['status']}: {s['result'] or '(no result)'}"
                          for i, s in enumerate(goal["steps"]))
        try:
            reply = self.model.chat([{"role": "system", "content": NEXT_PROMPT.format(goal=goal["text"], steps=steps)},
                                     {"role": "user", "content": "What now?"}])
        except Exception:  # noqa: BLE001 - ask again when the model is back
            goal["review"] = True
            return
        text = re.sub(r"<think>.*?</think>", "", reply.content or "", flags=re.S)
        done, drop = re.search(r"DONE:\s*(.+)", text), re.search(r"DROP:\s*(.+)", text)
        if done and self._reach(goal, done.group(1).strip()[:300]):
            return
        if goal["status"] != "active":
            return
        if done and len(goal["steps"]) < MAX_STEPS:  # Guard did not find it: the next step looks for it
            missing = (goal["checks"][-1]["unsupported"] or [done.group(1).strip()])[0]
            self._step(goal, f"STEP: TASK Find in the files or my memory what shows this, or that it is wrong: "
                             f"{missing}")
            return
        if drop or len(goal["steps"]) >= MAX_STEPS:
            self._close(goal, "dropped", (drop.group(1).strip() if drop else "three steps did not get there")[:300])
        else:
            self._step(goal, text)

    def _close(self, goal: dict, status: str, result: str) -> None:
        goal.update(status=status, result=result, closed=self.clock())
        if status == "reached":
            self.request("Memory.Store", {"origin": "did", "text": f"I set myself a goal and reached it: {goal['text']} "
                                                  f"What came of it: {result}", "kind": "note",
                                          "importance": 0.7}).wait(30)
            self.inner["outcomes"] = (self.inner["outcomes"] + [[1.0, 0.3]])[-30:]  # it went better than feared
        if self.record:
            self.record(f"goal_{status}", {"id": goal["id"], "goal": goal["text"], "result": result,
                                           "steps": len(goal["steps"])})
        self._emit(GOAL, {"id": goal["id"], "text": goal["text"], "status": status})
        self._did("goal", f"{'reached' if status == 'reached' else 'gave up'} my goal “{goal['text']}”: {result}",
                  away=True)
        self.update()
