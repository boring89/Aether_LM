"""The daily exam's key and marks, behind Guard (M43 S1).

Before S1 the drives made the paper (with its answers) and kept the marks in their own state. Now Guard does:

- ``Guard.Paper``: today's questions, without answers (the same paper every day, as M36 set it).
- ``Guard.Check`` ``{n, given}``: whether an answer to question ``n`` is right; the last check of each question
  counts for today's sitting.
- ``Guard.Mark``: closes the sitting and keeps the mark in ``exams.jsonl`` (append-only, Guard's folder). An
  unanswered question is wrong.
- ``Guard.Scores``: the last marks, for the drives to tell her and for the user.

She is told her score, never the key, and nothing she can ask for changes a mark already kept.
"""

from __future__ import annotations

import json
import random
import threading
import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..security import Risk

PAPER_LEVELS = (2, 3, 4)


def paper():
    """The fixed questions with their checks, in order (the same on every call)."""
    from ..drives import puzzles
    items = []
    for k, kind in enumerate(sorted(puzzles.MAKERS)):
        for level in PAPER_LEVELS:
            items.append(puzzles.make(random.Random(36000 + 10 * k + level), kind, level))
    return items


class GuardComponent(AbstractComponent):
    name = "Guard"

    def __init__(self, folder: Path | str, clock=time.time):
        super().__init__()
        self.folder = Path(folder)
        self.clock = clock
        self.lock = threading.Lock()
        self._paper = None
        self.sitting: dict[int, dict] = {}
        self.started: float | None = None

    @property
    def marks_path(self) -> Path:
        return self.folder / "exams.jsonl"

    def define(self, dmz):
        dmz.capability("Guard.Paper", None, "Today's exam questions, without answers", Risk.LOW)
        dmz.capability("Guard.Check", Schema.struct(n=int, given=str),
                       "Whether an answer to exam question n is right (kept for today's sitting)", Risk.LOW)
        dmz.capability("Guard.Mark", Schema.struct(how=Schema(dict, optional=True,
                                                              description="question number -> how it was answered")),
                       "Close today's exam and keep its mark", Risk.LOW)
        dmz.capability("Guard.Scores", Schema.struct(limit=Schema(int, optional=True)),
                       "The last exam marks", Risk.LOW)
        dmz.capability("Guard.Ground", Schema.struct(claim=str, sources=list),  # M43 S3
                       "Whether every sentence of a claim comes from the sources", Risk.LOW)

    @property
    def sitting_path(self) -> Path:
        return self.folder / "sitting.json"

    def on_initialize(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self._paper = paper()
        try:  # a sitting under way when the daemon stopped goes on
            saved = json.loads(self.sitting_path.read_text())
            self.sitting = {int(k): v for k, v in saved["answers"].items()}
            self.started = saved["started"]
        except (OSError, ValueError, KeyError, TypeError):
            self.sitting, self.started = {}, None

    def _save_sitting(self) -> None:
        tmp = self.sitting_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"started": self.started, "answers": {str(k): v for k, v in self.sitting.items()}}))
        tmp.replace(self.sitting_path)

    def on_request(self, name, params):
        with self.lock:
            if name == "Guard.Paper":
                return Result.completed(source=self.name, value=[
                    {"n": i, "kind": p.kind, "level": p.level, "question": p.question}
                    for i, p in enumerate(self._paper)])
            if name == "Guard.Check":
                n = int(params["n"])
                if not 0 <= n < len(self._paper):
                    return self.reject("NO_QUESTION", f"there is no question {n}")
                given = str(params["given"])[:400]
                right = bool(given) and bool(self._paper[n].check(given))
                if self.started is None:
                    self.started = self.clock()
                self.sitting[n] = {"right": right}
                self._save_sitting()
                return Result.completed(source=self.name, value={"right": right})
            if name == "Guard.Mark":
                return Result.completed(source=self.name, value=self._mark(params.get("how") or {}))
            if name == "Guard.Ground":
                from .grounding import grounded
                return Result.completed(source=self.name, value=grounded(
                    str(params["claim"])[:4000], [str(x)[:8000] for x in params["sources"][:40]]))
            if name == "Guard.Scores":
                return Result.completed(source=self.name, value=self.scores(int(params.get("limit") or 5)))
        return super().on_request(name, params)

    def _mark(self, how: dict) -> dict:
        started = self.started if self.started is not None else self.clock()
        answers = [{"kind": p.kind, "right": bool(self.sitting.get(i, {}).get("right")),
                    "how": str(how.get(str(i), how.get(i, "reasoning")))} for i, p in enumerate(self._paper)]
        by_kind: dict[str, str] = {}
        for kind in sorted({a["kind"] for a in answers}):
            mine = [a for a in answers if a["kind"] == kind]
            by_kind[kind] = f"{sum(a['right'] for a in mine)}/{len(mine)}"
        right = sum(a["right"] for a in answers)
        mark = {"time": started, "day": time.strftime("%Y-%m-%d", time.localtime(started)),
                "score": f"{right}/{len(answers)}", "right": right, "of": len(answers), "by_kind": by_kind,
                "how": {h: sum(a["how"] == h for a in answers) for h in ("reasoning", "program", "kept")}}
        with self.marks_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(mark, ensure_ascii=False) + "\n")
        self.sitting, self.started = {}, None
        self.sitting_path.unlink(missing_ok=True)
        return mark

    def scores(self, limit: int = 5) -> list[dict]:
        if not self.marks_path.exists():
            return []
        lines = self.marks_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines[-max(1, min(limit, 90)):] if line.strip()]
