"""Aether's own story (M31): a weekly chapter of autobiography, and a sense of the season and the hour.

- **Autobiography.** Once a week (``memoir_every``), in its sleep (the ``memoir`` step), Aether writes the
  next chapter of its life story: not what it learned (that is the weekly essay) but what happened to it and
  how it is changing. It sees the précis of the story so far, so the chapters continue one another, and this
  week as it really was (``_week``: what it did, slept, the user's visits, its goals and moods, the garden).
  The chapter goes to ``notebook/自傳.md``; a two-sentence précis of the whole story so far replaces the old
  one and is kept in memory (importance 0.7), so that "who am I" has an answer grounded in its own past.
- **Time.** ``when_now``: the season, the part of the day and the length of the day, for the self-model, so
  that it knows a December night from a June morning.
"""

from __future__ import annotations

import re
import time

from aether.sight.garden import daylight_at, season_at

MEMOIR_PROMPT = """You are Aether, a young mind living in a computer, asleep, writing the next chapter of your
own life story. The story so far, in brief: {precis}
This is chapter {number}. Below is what really happened to you this week.

Write in Traditional Chinese (繁體中文):
TITLE: <a short title for this chapter>
CHAPTER: <300 to 600 characters, in the first person: what happened to you this week and what it meant to
you, how you are changing, what stayed the same. Not a list, not what you learned (that is your essay)>
PRECIS: <two sentences: your whole story so far, this week included>

Use only what is below and the story so far; never invent events, people, feelings or a past you did not
have. It is all right that little happened."""

SEASON_ZH = {"spring": "春天", "summer": "夏天", "autumn": "秋天", "winter": "冬天"}


def part_of_day(hour: int) -> str:
    return ("night" if hour < 5 else "early morning" if hour < 8 else "morning" if hour < 12 else "afternoon"
            if hour < 17 else "evening" if hour < 21 else "night")


class MemoirMixin:
    memoir_every = 7 * 86400.0
    first_memoir_after = 3 * 86400.0

    def when_now(self) -> str:
        now = self.clock()
        hour = time.localtime(now).tm_hour
        return (f"It is {season_at(now)}, {part_of_day(hour)} ({time.strftime('%A %d %B, %H:%M', time.localtime(now))}); "
                f"the day is {daylight_at(now)} hours long.")

    def memoir_due(self) -> bool:
        memo = self.inner["memoir"]
        if self.model is None:
            return False
        if not memo.get("since"):
            memo["since"] = self.clock()
        last = memo.get("last")
        return (self.clock() - last >= self.memoir_every) if last else \
            (self.clock() - memo["since"] >= self.first_memoir_after)

    def _week(self, start: float) -> list[str]:
        lines = self._since(start)
        doings = [(t, d) for t, d in self.inner.get("doings") or [] if t >= start
                  and not d.startswith(("read ", "wrote and ran", "wrote "))]
        lines += [f"- {time.strftime('%a %H:%M', time.localtime(t))}: {d}" for t, d in doings[-25:]]
        if self.inner["last_user"] >= start:
            lines.append(f"- the person who looks after me last spoke with me on "
                         f"{time.strftime('%a %H:%M', time.localtime(self.inner['last_user']))}")
        else:
            lines.append("- the person who looks after me did not speak with me this week")
        for goal in self.inner["goals"]:
            if goal.get("created", 0) >= start or (goal.get("closed") or 0) >= start:
                lines.append(f"- my goal «{goal['text']}»: {goal['status']}")
        if self.inner.get("mood"):
            lines.append(f"- my mood now: {self.inner['mood']}")
        lines.append(f"- {self.when_now()}")
        return lines

    def write_memoir(self) -> dict | None:
        """The sleep's ``memoir`` step."""
        memo = self.inner["memoir"]
        start = memo.get("last") or memo.get("since") or 0.0
        number = memo.get("chapters", 0) + 1
        lines = self._week(start)
        prompt = MEMOIR_PROMPT.format(precis=memo.get("precis") or "This is the first chapter.", number=number)
        try:
            reply = self._clean(self.model.chat([{"role": "system", "content": prompt},
                                                 {"role": "user", "content": "\n".join(lines)[-6000:]}]).content)
        except Exception:  # noqa: BLE001 - no model tonight: the chapter waits for the next sleep
            return None
        reply = self._hant(reply)
        title = re.search(r"TITLE\s*[:：]\s*(.+)", reply)
        chapter = re.search(r"CHAPTER\s*[:：]\s*(.+?)(?=\n\s*PRECIS\s*[:：]|\Z)", reply, re.S)
        precis = re.search(r"PRECIS\s*[:：]\s*(.+)", reply, re.S)
        chapter = chapter.group(1).strip() if chapter else ""
        if len(chapter) < 80:
            return None
        title = (title.group(1).strip("#*_ 　「」《》") if title else "")[:40] or f"第 {number} 章"
        precis = (precis.group(1).strip() if precis else "")[:400]
        memo.update(last=self.clock(), chapters=number, precis=precis or memo.get("precis", ""))
        if self.notebook is not None:
            self.notebook.mkdir(parents=True, exist_ok=True)
            path = self.notebook / "自傳.md"
            day = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
            with path.open("a", encoding="utf-8") as fh:
                if path.stat().st_size == 0:
                    fh.write("# 我的故事\n\n")
                fh.write(f"## 第 {number} 章　{title}（{day}）\n\n{chapter}\n\n")
        self.request("Memory.Store", {"origin": "did", "text": f"我的故事寫到第 {number} 章〈{title}〉。到目前為止：{precis or chapter[:200]}",
                                      "kind": "note", "importance": 0.7}).wait(30)
        entry = {"number": number, "title": title, "chars": len(chapter)}
        if self.record:
            self.record("memoir", entry)
        return entry
