"""Self-quiz (M30): does Aether remember what it read? A spaced review that is also a health check.

Every ``quiz_every`` while alone, it takes a reading it noted at least ``quiz_after`` ago and not yet
quizzed. With the note in view, the model sets one short question and its answer. Then, **without the
note**, Aether answers from what ``Memory.Search`` brings back, and the model judges the answer against
the one it set.

- Right: the memory works. Wrong: the reading goes on ``inner["reread"]`` and is read again
  (a reason to read, weight 2), as in spaced repetition.
- The share of right answers over time is a measure of the memory itself: if consolidation or
  archiving start losing things, it drops before anything else shows. ``longrun_check`` reports it.
- 12-27, spaced review: a question once asked comes back with the same question and answer, after
  ``review_gaps`` (7, 21, 60 days) while she keeps getting it right, after ``review_retry`` when she gets it
  wrong. What is still known weeks later is what she has learned; its share is a growth measure.
"""

from __future__ import annotations

import re

QUIZZED = "Drives.Quizzed"

ASK_PROMPT = """You are Aether. Below is a note you wrote about something you read. Set yourself ONE short question
whose answer is a fact in the note (a name, a number, a place, a cause), for testing your memory later.
Write the question and answer in the same language as the note. Write exactly two lines:
Q: <the question, mentioning what it is about so it can be looked up>
A: <the answer, a few words>"""

ANSWER_PROMPT = """You are Aether. Answer the question from your memories below only. If they do not contain the
answer, say you do not remember. One line:
ANSWER: <the answer, a few words>"""

JUDGE_PROMPT = """Does the given answer mean the same as the expected answer (other wording or language is fine)?
Question: {question}
Expected: {expected}
Given: {given}
One word: RIGHT or WRONG"""


class QuizMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.record``, ``self._did``."""

    quiz_every = 3 * 3600.0
    quiz_after = 20 * 3600.0
    quiz_memory_chars = 1200

    def _quiz(self) -> dict:
        if not self.inner.get("quiz"):
            self.inner["quiz"] = {"asked": 0, "right": 0, "done": [], "history": []}
        state = self.inner["quiz"]
        if "reviews" not in state:  # 12-27: the questions asked before reviews began come back too
            state["reviews"] = [{"title": h["title"], "question": h["question"], "expected": h["expected"],
                                 "step": 1 if h.get("right") else 0, "asked": h["time"],
                                 "due": h["time"] + (self.review_gaps[0] if h.get("right") else self.review_retry)}
                                for h in state.get("history") or [] if h.get("question") and h.get("expected")]
        return state

    def _quizzable(self) -> list[dict]:
        done = set(self._quiz()["done"])
        now = self.clock()
        return [r for r in self.inner["readings"]
                if r.get("note") and now - r.get("time", now) >= self.quiz_after and _key(r) not in done]

    def should_quiz(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        return (self.clock() - self.inner["last_action"].get("quiz", 0.0) >= self.quiz_every
                and (bool(self._quizzable()) or bool(self._due_reviews())))

    def quiz_myself(self) -> dict | None:
        state = self._quiz()
        due = self._due_reviews()
        if due and (state.get("last") != "review" or not self._quizzable()):  # turn about with new readings
            self.inner["last_action"]["quiz"] = self.clock()
            state["last"] = "review"
            return self._review_quiz(due[0])
        state["last"] = "new"
        self.inner["last_action"]["quiz"] = self.clock()
        reading = self._quizzable()[0]  # the oldest first
        state["done"] = (state["done"] + [_key(reading)])[-200:]
        try:
            set_ = self._clean(self.model.chat([{"role": "system", "content": ASK_PROMPT},
                                                {"role": "user", "content": f"«{reading['title']}»: {reading['note']}"}
                                                ]).content)
        except Exception:  # noqa: BLE001
            return None
        question, expected = (re.search(rf"^\s*{k}\s*[:：]\s*(.+)", set_, re.M) for k in ("Q", "A"))
        if not question or not expected:
            return None
        question, expected = question.group(1).strip(), expected.group(1).strip()
        got = self._from_memory(reading["title"], question, expected)
        if got is None:
            return None
        given, right, memories = got
        state["asked"] += 1
        state["right"] += int(right)
        state["history"] = (state["history"] + [{"time": self.clock(), "title": reading["title"][:120],
                                                 "question": question[:200], "expected": expected[:100],
                                                 "given": given[:100], "right": right,
                                                 "found": memories}])[-60:]
        if not right:
            self.inner["reread"] = (self.inner.get("reread", []) + [reading["title"]])[-10:]
        self._schedule_review({"title": reading["title"][:120], "question": question[:200],
                               "expected": expected[:100], "step": 0, "asked": self.clock()}, right)
        self.request("Memory.Store", {"origin": "did", 
            "text": f"我考自己：關於《{reading['title']}》，「{question}」"
                    + ("我記得，答對了。" if right else f"我答「{given}」，答錯了，應該是「{expected}」。我要再讀一次。"),
            "kind": "note", "importance": 0.3 if right else 0.45}).wait(30)
        if self.record:
            self.record("quizzed", {"title": reading["title"][:120], "right": right, "found": memories,
                                    "score": f"{state['right']}/{state['asked']}"})
        self._emit(QUIZZED, {"title": reading["title"][:200], "right": right})
        self._did("quiz", f"quizzed myself on {reading['title'][:60]}: "
                          + ("I remembered" if right else f"I forgot (said «{given[:40]}», it was «{expected[:40]}»)"),
                  away=True)
        return state["history"][-1]

    def _from_memory(self, title: str, question: str, expected: str) -> tuple[str, bool, int] | None:
        """Her answer from what ``Memory.Search`` brings back (the note itself not in view), judged against
        ``expected``: (given, right, memories found), or None if the model failed."""
        # The title too, in a search of its own: the vectors are per language, and an English question found
        # nothing of a Chinese note (12-10 02:11). Title and question in ONE query were worse: a mixed-language
        # vector matched dozens of memories alike and the note fell out of the top five (12-10 05:12). Knowing
        # what a question is about is fair.
        memories: list[str] = []
        for query, limit in ((title, 3), (question, 5)):
            found = self.request("Memory.Search", {"query": query, "limit": limit}).wait(30)
            for m in (found.value or []) if found.ok else []:
                text = m.get("text", "")
                if text and text not in memories:
                    memories.append(text)
        # Whole memories: cut to 300 characters, the first quiz lost its answer, which sat at the end of the
        # note ("...via the ProfileList keys"), and a working memory was marked as a failed one (12-09).
        recalled = "\n".join(f"- {m[:self.quiz_memory_chars]}" for m in memories) or "(nothing came back)"
        try:
            given = self._clean(self.model.chat([
                {"role": "system", "content": ANSWER_PROMPT},
                {"role": "user", "content": f"Question: {question}\n\nYour memories:\n{recalled}"}]).content)
            given = (re.search(r"ANSWER\s*[:：]\s*(.+)", given).group(1).strip()
                     if re.search(r"ANSWER\s*[:：]\s*(.+)", given) else given.strip())[:200]
            verdict = self._clean(self.model.chat([
                {"role": "system", "content": JUDGE_PROMPT.format(question=question, expected=expected, given=given)},
                {"role": "user", "content": "RIGHT or WRONG?"}]).content)
        except Exception:  # noqa: BLE001
            return None
        right = "RIGHT" in verdict.upper() and "WRONG" not in verdict.upper()
        return given, right, len(memories)

    review_gaps = (7 * 86400.0, 21 * 86400.0, 60 * 86400.0)
    review_retry = 3 * 86400.0
    review_keep = 300

    def _due_reviews(self) -> list[dict]:
        now = self.clock()
        return sorted((r for r in self._quiz().get("reviews") or [] if r["due"] <= now), key=lambda r: r["due"])

    def _schedule_review(self, item: dict, right: bool) -> None:
        """After an answer: the next gap if right (none after the last), ``review_retry`` if wrong."""
        state = self._quiz()
        reviews = [r for r in state.get("reviews") or [] if r["question"] != item["question"]]
        step = item["step"] + 1 if right else max(item["step"], 0)
        if right and step > len(self.review_gaps):
            state["learned"] = state.get("learned", 0) + 1  # known after the longest gap: learned for good
        else:
            gap = self.review_gaps[step - 1] if right else self.review_retry
            reviews.append({**item, "step": step if right else item["step"], "due": self.clock() + gap})
        state["reviews"] = reviews[-self.review_keep:]

    def _review_quiz(self, item: dict) -> dict | None:
        """One spaced review: the same question as before, from memory."""
        state = self._quiz()
        got = self._from_memory(item["title"], item["question"], item["expected"])
        if got is None:
            return None
        given, right, found = got
        days = round((self.clock() - item.get("asked", self.clock())) / 86400.0, 1)
        stats = state.setdefault("review_stats", {"asked": 0, "right": 0, "by_step": {}})
        stats["asked"] += 1
        stats["right"] += int(right)
        mark = stats["by_step"].setdefault(str(item["step"]), [0, 0])
        mark[0], mark[1] = mark[0] + int(right), mark[1] + 1
        self._schedule_review(item, right)
        if not right:
            self.inner["reread"] = (self.inner.get("reread", []) + [item["title"]])[-10:]
        self.request("Memory.Store", {"origin": "did", "kind": "note", "importance": 0.3 if right else 0.45,
            "text": f"我複習 {days:g} 天前考過的：關於《{item['title']}》，「{item['question']}」"
                    + ("我還記得。" if right else f"我答「{given}」，忘了，應該是「{item['expected']}」。我要再讀一次。")}
                     ).wait(30)
        if self.record:
            self.record("reviewed", {"title": item["title"], "right": right, "step": item["step"], "days": days,
                                     "found": found, "score": f"{stats['right']}/{stats['asked']}"})
        self._did("quiz", f"reviewed what I read about {item['title'][:60]} {days:g} days ago: "
                          + ("I still knew it" if right else "I had forgotten it"), away=True)
        return {"title": item["title"], "right": right, "step": item["step"], "days": days}


def _key(reading: dict) -> str:
    return f"{reading.get('id')}:{reading.get('part', 1)}"
