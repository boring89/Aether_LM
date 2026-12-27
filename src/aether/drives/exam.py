"""The daily exam (M36): the same paper every day, so a change in the score is a change in Aether.

The paper is fixed: one puzzle of each kind at levels 2, 3 and 4, each made from its own seed, so day after
day the questions are exactly the same. Aether answers them the way it plays (``attempt_puzzle``): it may
reason, write a program, or use a program it kept, but the exam adds nothing it keeps, so it measures and does
not teach. Each kind's mark is kept, with how it was answered, in ``inner["exams"]``; the life log gets one
``examined`` entry a day. It sits a few questions at a time, so other drives are not held up for long.

M43 S1 (12-16): with Guard there (``Guard.Paper``), the key and the marks are Guard's. The drives get the
questions without answers, ask ``Guard.Check`` whether an answer is right, and ``Guard.Mark`` keeps the mark in
Guard's own folder; the drives keep only a copy, to tell her. Without Guard (tests), the old way.
"""

from __future__ import annotations

import time

from . import growth, puzzles
from ..guard.exam import PAPER_LEVELS, paper  # noqa: F401 - the paper is Guard's (M43 S1)


class ExamMixin:
    exam_every = 24 * 3600.0
    exam_batch = 5  # questions per turn
    exam_first_after = 3600.0

    def should_exam(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        if self.inner.get("exam_sitting"):
            return True
        if "exam" not in self.inner["last_action"]:  # the first one: after an hour awake, not at the first tick
            return self.clock() - float(self.inner.get("awake_since") or 0.0) >= self.exam_first_after
        return self.clock() - self.inner["last_action"]["exam"] >= self.exam_every

    def _guarded_paper(self) -> list | None:
        """Guard's questions as puzzles whose check asks Guard (no answer on this side); None without Guard."""
        if not self._can("Guard.Paper"):
            return None
        got = self.request("Guard.Paper", {}).wait(15)
        if not (got.ok and isinstance(got.value, list)):
            return None

        def checker(n):
            def check(given: str) -> bool:
                said = self.request("Guard.Check", {"n": n, "given": str(given)[:400]}).wait(15)
                return bool(said.ok and isinstance(said.value, dict) and said.value.get("right"))
            return check

        return [puzzles.Puzzle(q["kind"], int(q["level"]), q["question"], "", checker(int(q["n"])))
                for q in got.value]

    def sit_exam(self) -> dict | None:
        """A few more questions of today's paper; the mark when it is finished (None until then)."""
        guarded = self._guarded_paper()
        questions = guarded if guarded is not None else paper()
        sitting = self.inner.get("exam_sitting") or {"started": self.clock(), "answers": []}
        self.inner["exam_sitting"] = sitting
        for puzzle in questions[len(sitting["answers"]):len(sitting["answers"]) + self.exam_batch]:
            try:
                tried = self.attempt_puzzle(puzzle, learn=False)
            except Exception as exc:  # noqa: BLE001 - the model or the VM failed: try this one next turn
                self.log.warning("exam question failed: %s", exc)
                return None
            how = "kept" if tried["kept"] else ("program" if tried["program"] else "reasoning")
            sitting["answers"].append({"kind": puzzle.kind, "level": puzzle.level, "right": bool(tried["right"]),
                                       "how": how})
        if len(sitting["answers"]) < len(questions):
            return None
        if guarded is not None:
            got = self.request("Guard.Mark", {"how": {str(i): a["how"] for i, a in enumerate(sitting["answers"])}}
                               ).wait(15)
            if got.ok and isinstance(got.value, dict):
                return self._mark_exam(sitting, got.value)
        return self._mark_exam(sitting)

    def _mark_exam(self, sitting: dict, guarded: dict | None = None) -> dict:
        answers = sitting["answers"]
        by_kind: dict[str, str] = {}
        for kind in sorted({a["kind"] for a in answers}):
            mine = [a for a in answers if a["kind"] == kind]
            by_kind[kind] = f"{sum(a['right'] for a in mine)}/{len(mine)}"
        right = sum(a["right"] for a in answers)
        mark = guarded or {
            "time": sitting["started"], "day": time.strftime("%Y-%m-%d", time.localtime(sitting["started"])),
            "score": f"{right}/{len(answers)}", "right": right, "of": len(answers), "by_kind": by_kind,
            "how": {h: sum(a["how"] == h for a in answers) for h in ("reasoning", "program", "kept")}}
        self.inner["exams"] = (self.inner.get("exams") or [])[-89:] + [mark]
        self.inner["exam_sitting"] = None
        self.inner["last_action"]["exam"] = self.clock()
        before = self.inner["exams"][-2]["score"] if len(self.inner["exams"]) > 1 else None
        self.request("Memory.Store", {"origin": "did", "kind": "note", "importance": 0.4,
                                      "text": f"我做了每天同一份的考卷：{mark['score']}"
                                              + (f"（上次 {before}）" if before else "（第一次）") + "。"}).wait(30)
        if self.record:
            self.record("examined", {k: mark[k] for k in ("score", "by_kind", "how")})
        self._did("exam", f"sat the daily exam: {mark['score']}", away=True)
        self._weekly_growth()
        return mark

    growth_every = 7 * 86400.0

    def _weekly_growth(self) -> dict | None:
        """12-27: once a week, after the exam, how she grew: signed into the life log and told to her."""
        if self.clock() - float(self.inner.get("growth_at") or 0.0) < self.growth_every:
            return None
        marks = None
        if self._can("Guard.Scores"):
            got = self.request("Guard.Scores", {"limit": 30}).wait(15)
            marks = got.value if got.ok and isinstance(got.value, list) else None
        found = growth.summary(self.inner, self.clock(), marks)
        self.inner["growth_at"] = self.clock()
        self.inner["growth"] = (self.inner.get("growth") or [])[-51:] + [{"time": self.clock(), **found}]
        if self.record:
            self.record("grew", found)
        self.request("Memory.Store", {"origin": "did", "kind": "note", "importance": 0.5,
                                      "text": growth.words(found)}).wait(30)
        return found
