"""The daily exam (M36): the same paper every day, so a change in the score is a change in Aether.

The paper is fixed: one puzzle of each kind at levels 2, 3 and 4, each made from its own seed, so day after
day the questions are exactly the same. Aether answers them the way it plays (``attempt_puzzle``): it may
reason, write a program, or use a program it kept, but the exam adds nothing it keeps, so it measures and does
not teach. Each kind's mark is kept, with how it was answered, in ``inner["exams"]``; the life log gets one
``examined`` entry a day. It sits a few questions at a time, so other drives are not held up for long.
"""

from __future__ import annotations

import random
import time

from . import puzzles

PAPER_LEVELS = (2, 3, 4)


def paper() -> list[puzzles.Puzzle]:
    """The fixed questions, in order (the same on every call)."""
    items = []
    for k, kind in enumerate(sorted(puzzles.MAKERS)):
        for level in PAPER_LEVELS:
            items.append(puzzles.make(random.Random(36000 + 10 * k + level), kind, level))
    return items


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

    def sit_exam(self) -> dict | None:
        """A few more questions of today's paper; the mark when it is finished (None until then)."""
        questions = paper()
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
        return self._mark_exam(sitting)

    def _mark_exam(self, sitting: dict) -> dict:
        answers = sitting["answers"]
        by_kind: dict[str, str] = {}
        for kind in sorted({a["kind"] for a in answers}):
            mine = [a for a in answers if a["kind"] == kind]
            by_kind[kind] = f"{sum(a['right'] for a in mine)}/{len(mine)}"
        right = sum(a["right"] for a in answers)
        mark = {"time": sitting["started"], "day": time.strftime("%Y-%m-%d", time.localtime(sitting["started"])),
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
        return mark
