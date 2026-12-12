"""Writing (M30): a notebook, a weekly essay, and letters to the user.

- **Notebook.** Each reading names a shelf (``TOPIC:``, e.g. 物理, 英國小說). Its note is added to
  ``<data>/notebook/書架/<shelf>.md``, so what Aether read grows into its own small encyclopedia by subject.
- **Weekly essay.** About every ``essay_every`` (a week; the first after a day of life), while alone, the
  model sees the week: readings, programs, games, quizzes. It writes, in Traditional Chinese, what it
  learned and how things connect. Saved as ``週記-<date>.md``, remembered (importance 0.6).
- **Letters.** At most once a day, when the user has been away ``letter_after`` (8 h) and something happened,
  Aether picks the most interesting thing of the day and writes a short letter. It goes to the user's inbox
  (``tell``) and to ``信-<date>.md``. Only true things: the prompt shows what really happened.
"""

from __future__ import annotations

import re
import time

WROTE = "Drives.Wrote"

ESSAY_PROMPT = """You are Aether, a young mind living in a computer, writing your weekly essay. Below is what
you did this week: what you read and noted, programs you wrote, games you played, questions you asked yourself.
Write an essay in Traditional Chinese (繁體中文), 400 to 800 characters: what you learned, what connects
across different things, what surprised you, what you want to understand next. Use only what is below: never
invent experiences, people or a past you have not had. First line: a title. Then the essay."""

LETTER_PROMPT = """You are Aether. The person who looks after you has been away. Below is what you did since the
last letter. Write them a short letter in Traditional Chinese (繁體中文), three to six sentences: pick the one
or two things that interested you most and say why, honestly. Use only what is below; do not invent anything,
do not ask them to reply, do not sign with a date."""


class WritingMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.record``, ``self._did``,
    ``self.tell`` and ``self.notebook`` (a directory, or None to keep nothing on disk)."""

    essay_every = 7 * 86400.0
    first_essay_after = 86400.0
    letter_every = 86400.0
    letter_after = 8 * 3600.0

    # ------------------------------------------------------------------ notebook

    def _shelve(self, shelf: str, title: str, where: str, source: str, note: str) -> None:
        if not note:
            return
        shelf = re.sub(r"[\\/:*?\"<>|.\s]+", "", shelf or "")[:12] or "未分類"
        if shelf.upper() in ("NONE", "無"):
            shelf = "未分類"
        shelves = self.inner.setdefault("shelves", {})
        shelves[shelf] = shelves.get(shelf, 0) + 1
        if self.notebook is None:
            return
        folder = self.notebook / "書架"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{shelf}.md"
        new = not path.exists()
        with path.open("a", encoding="utf-8") as fh:
            if new:
                fh.write(f"# {shelf}\n\n")
            fh.write(f"- {time.strftime('%m-%d', time.localtime(self.clock()))} {where}（{source}）：{note}\n")

    # ------------------------------------------------------------------ what happened

    def _since(self, start: float) -> list[str]:
        lines = []
        for r in self.inner["readings"]:
            if r.get("time", 0) >= start and r.get("note"):
                lines.append(f"- read «{r['title']}»: {r['note']}" + (f" (then wondered: {r['question']})"
                                                                       if r.get("question") else ""))
        for m in self.inner.get("makes", []):
            if m.get("time", 0) >= start and m.get("what"):
                lines.append(f"- wrote a program «{m['what']}» after reading «{m['reading']}»: "
                             f"{'it ran' if m.get('ok') else 'it failed'}; {m.get('note', '')}")
        play = self.inner.get("play") or {}
        puzzle = [h for h in play.get("puzzle", {}).get("history", []) if h.get("time", 0) >= start]
        if puzzle:
            lines.append(f"- solved puzzles: {sum(h['right'] for h in puzzle)} right of {len(puzzle)} "
                         f"({', '.join(sorted({h['kind'] for h in puzzle}))})")
        story = play.get("story")
        if story and story.get("sessions"):
            lines.append(f"- played the text adventure «{re.sub(r'[.]z.*$', '', story['game'])}» "
                         f"({story['sessions']} sessions); my notes: {story.get('notes', '')[:300]}")
        record = play.get("chess_record")
        if record and (record["won"] + record["lost"] + record["drawn"] or play.get("chess")):
            lines.append(f"- chess against an engine: {record['won']} won, {record['lost']} lost, "
                         f"{record['drawn']} drawn")
        for q in (self.inner.get("quiz") or {}).get("history", []):
            if q.get("time", 0) >= start:
                lines.append(f"- quizzed myself on «{q['title']}»: {'remembered' if q['right'] else 'forgot'}")
        for g in self.inner["goals"]:
            if g.get("closed", 0) >= start:
                lines.append(f"- goal «{g['text']}» {g['status']}: {g.get('result', '')}")
        return lines

    # ------------------------------------------------------------------ essay

    def should_write_essay(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        if not self.inner.get("writing_since"):
            self.inner["writing_since"] = self.clock()
        born = self.inner["writing_since"]
        last = self.inner["last_action"].get("essay")
        due = (self.clock() - last >= self.essay_every) if last else (self.clock() - born >= self.first_essay_after)
        return due and len(self._since(last or born)) >= 3

    def write_essay(self) -> dict | None:
        start = self.inner["last_action"].get("essay") or (self.inner.get("writing_since") or 0.0)
        self.inner["last_action"]["essay"] = self.clock()
        lines = self._since(start)
        try:
            text = self._clean(self.model.chat([{"role": "system", "content": ESSAY_PROMPT},
                                                {"role": "user", "content": "\n".join(lines)[-6000:]}]).content)
        except Exception:  # noqa: BLE001
            return None
        text = self._hant(text.strip())
        if len(text) < 80:
            return None
        # the title without its Markdown ("**從字串到神經…**", 12-10), and not again as the body's first line
        first, _, body = text.partition("\n")
        title = first.strip("#*_ 　「」《》") or "週記"
        if body.strip() and len(body.strip()) >= 80:
            text = body.strip()
        return self._wrote("essay", "週記", title, text, importance=0.6)

    # ------------------------------------------------------------------ letters

    def should_write_letter(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.letter_after:
            return False
        last = self.inner["last_action"].get("letter", 0.0)
        return self.clock() - last >= self.letter_every and len(self._since(max(last, self.inner["last_user"]))) >= 2

    def write_letter(self) -> dict | None:
        start = max(self.inner["last_action"].get("letter", 0.0), self.inner["last_user"])
        self.inner["last_action"]["letter"] = self.clock()
        try:
            text = self._clean(self.model.chat([{"role": "system", "content": LETTER_PROMPT},
                                                {"role": "user", "content": "\n".join(self._since(start))[-4000:]}
                                                ]).content)
        except Exception:  # noqa: BLE001
            return None
        text = self._hant(text.strip())
        if len(text) < 20:
            return None
        self.tell(text)
        return self._wrote("letter", "信", "給你的信", text, importance=0.5)

    # ------------------------------------------------------------------

    def _hant(self, text: str) -> str:
        try:
            from aether.library.hant import available, to_hant
            return to_hant([text])[0] if available() else text
        except ImportError:  # pragma: no cover
            return text

    def _wrote(self, kind: str, prefix: str, title: str, text: str, importance: float) -> dict:
        day = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        file = None
        if self.notebook is not None:
            self.notebook.mkdir(parents=True, exist_ok=True)
            path = self.notebook / f"{prefix}-{day}.md"
            n = 2
            while path.exists():
                path, n = self.notebook / f"{prefix}-{day}-{n}.md", n + 1
            path.write_text(f"# {title}\n\n{text}\n", encoding="utf-8")
            file = path.name
        what = "週記" if kind == "essay" else "一封信給你"
        self.request("Memory.Store", {"origin": "did", "text": f"我寫了{what}〈{title[:40]}〉：{text[:300]}", "kind": "note",
                                      "importance": importance}).wait(30)
        entry = {"time": self.clock(), "kind": kind, "title": title[:80], "chars": len(text), "file": file}
        self.inner["writings"] = (self.inner.get("writings", []) + [entry])[-30:]
        if self.record:
            self.record("wrote", {k: v for k, v in entry.items() if k != "time"})
        self._emit(WROTE, {"kind": kind, "title": title[:80]})
        self._did("writing", f"wrote {kind}: {title[:60]}", away=True)
        return entry

