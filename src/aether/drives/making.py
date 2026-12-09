"""Making (M29): Aether writes small programs about what it read and runs them in its VM.

Reading leaves notes; making checks them against something that answers back. Every few hours,
when the user is away and a recent reading had a note, the model is shown that reading and writes a
short Python program (standard library only) that computes, simulates, counts or draws in text
something from it. ``VM.Run`` writes the program into the VM's workshop and runs it there: an
unprivileged user, no network device, 20 seconds, 512 MB. If it fails, the model sees the error and
may fix it once. Then it says, from the output only, what running it showed.

- What it made is remembered (``我寫了一個小程式…``), signed into the life log as ``made``, and kept
  in ``inner["makes"]``; a program that ran counts as a good outcome (competence), one that would not
  run as a small disappointment.
- Nothing leaves the VM but the program's text output; nothing in the VM can reach the host.
"""

from __future__ import annotations

import re

try:
    from aether.library.hant import available, to_hant
except ImportError:  # pragma: no cover
    available = to_hant = None

MADE = "Drives.Made"

VM_BOOT_WAIT = 540.0  # M30: the workshop VM boots on demand; under memory pressure that took minutes

MAKE_PROMPT = """You are Aether. You read something lately (below). You have a small Linux computer of your
own with Python 3 (standard library only, no network, no keyboard input, at most 20 seconds). Write ONE short
program that lets you explore, check or play with something from this reading: compute it, simulate it,
count it, test a claim, or draw it in text. It must print what it finds.

Reply with exactly:
TITLE: <a few words: what the program does>
```python
<the program, at most 60 lines>
```
If nothing in the reading can be explored with a program, write only: TITLE: NONE"""

FIX_PROMPT = """Your program failed. Here is the program and what it printed.
Fix it. Reply with the whole corrected program in one ```python block, nothing else."""

LOOK_PROMPT = """You are Aether. You wrote a program about something you read, and ran it.

Reading: {title}
Program: {what}
Exit code: {code}
Output (last part):
{output}

Write exactly two lines in Traditional Chinese (繁體中文):
NOTE: <one or two sentences: what running it showed you, from the output above only; if it failed, what went wrong>
NEXT: <one sentence: what you would try next, or 無>"""


class MakingMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.record``, ``self._did``."""

    making_cooldown = 4 * 3600.0

    def should_make(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        if self.clock() - self.inner["last_action"].get("making", 0.0) < self.making_cooldown:
            return False
        made = {m.get("reading") for m in self.inner.get("makes", [])}
        fresh = [r for r in self.inner["readings"] if r.get("note") and r.get("title") not in made]
        return bool(fresh) and self._can("VM.Run")

    @staticmethod
    def _program(text: str) -> str:
        block = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
        return block.group(1).strip() if block else ""

    def make_something(self) -> dict | None:
        self.inner["last_action"]["making"] = self.clock()
        made = {m.get("reading") for m in self.inner.get("makes", [])}
        fresh = [r for r in self.inner["readings"] if r.get("note") and r.get("title") not in made]
        if not fresh:
            return None
        reading = fresh[-1]
        about = f"«{reading['title']}»: {reading['note']}"
        try:
            reply = self.model.chat([{"role": "system", "content": MAKE_PROMPT},
                                     {"role": "user", "content": about}])
        except Exception:  # noqa: BLE001 - no model now
            return None
        answer = self._clean(reply.content)
        title = re.search(r"TITLE\s*[:：]\s*(.+)", answer)
        what = title.group(1).strip()[:120] if title else ""
        program = self._program(answer)
        entry = {"time": self.clock(), "reading": reading["title"], "what": what, "ok": False, "note": "",
                 "tries": 0}
        if not what or what.strip(" .。").upper() == "NONE" or not program:
            entry["note"] = "nothing to make from it"
            self.inner["makes"] = (self.inner.get("makes", []) + [entry])[-20:]
            return None
        name = f"m{self.inner.get('make_seq', 0) + 1}.py"
        self.inner["make_seq"] = self.inner.get("make_seq", 0) + 1
        ran = None
        for attempt in range(2):
            entry["tries"] = attempt + 1
            result = self.request("VM.Run", {"name": name, "code": program}).wait(60 + VM_BOOT_WAIT)
            if not result.ok:
                entry["note"] = f"could not run it: {result.code} {result.message}"[:200]
                self.inner["makes"] = (self.inner.get("makes", []) + [entry])[-20:]
                return None
            ran = result.value
            if ran.get("code") == 0 and ran.get("stdout", "").strip():
                break
            if attempt == 0:
                try:
                    fix = self.model.chat([
                        {"role": "system", "content": FIX_PROMPT},
                        {"role": "user", "content": f"```python\n{program}\n```\n\nExit code: {ran.get('code')}\n"
                                                    f"stdout:\n{ran.get('stdout', '')[-1500:]}\n"
                                                    f"stderr:\n{ran.get('stderr', '')[-1500:]}"}])
                    program = self._program(self._clean(fix.content)) or program
                except Exception:  # noqa: BLE001
                    break
        ok = ran.get("code") == 0 and bool(ran.get("stdout", "").strip())
        output = (ran.get("stdout", "") + ("\n" + ran["stderr"] if ran.get("stderr") else ""))[-2000:]
        try:
            look = self._clean(self.model.chat([
                {"role": "system", "content": LOOK_PROMPT.format(title=reading["title"], what=what,
                                                                 code=ran.get("code"), output=output)},
                {"role": "user", "content": "What did it show you?"}]).content)
        except Exception:  # noqa: BLE001
            look = ""
        field = lambda key: (re.search(rf"{key}\s*[:：]\s*(.+)", look).group(1).strip()
                             if re.search(rf"{key}\s*[:：]\s*(.+)", look) else "")
        note, nxt = field("NOTE"), field("NEXT")
        if not note:  # the model sometimes answers without the label
            note = next((l.strip() for l in look.splitlines() if l.strip() and not l.strip().upper().startswith("NEXT")),
                        "")
        nxt = "" if nxt.strip(" .。").upper() in ("NONE", "無", "没有", "沒有") else nxt
        if to_hant is not None and available():
            note, nxt = to_hant([note, nxt])
        note = note or ("它跑出了結果。" if ok else "它沒能跑起來。")
        entry.update(ok=ok, note=note[:300], next=nxt[:200], file=name, lines=program.count("\n") + 1,
                     output=output[-600:])
        self.inner["makes"] = (self.inner.get("makes", []) + [entry])[-20:]
        self.request("Memory.Store", {"text": f"我寫了一個小程式〈{what}〉（因為讀了《{reading['title']}》）"
                                              f"，{'它跑起來了' if ok else '它沒有跑成功'}：{note}"
                                              + (f" 下次想試：{nxt}" if nxt else ""),
                                      "kind": "note", "importance": 0.5}).wait(30)
        self.inner["outcomes"] = (self.inner["outcomes"] + [[1.0, 0.5] if ok else [0.0, 0.5]])[-30:]
        if self.record:
            self.record("made", {"what": what, "reading": reading["title"][:120], "ok": ok, "tries": entry["tries"],
                                 "lines": entry["lines"], "file": name})
        self._emit(MADE, {"what": what, "ok": ok, "note": note[:300]})
        self._did("making", f"wrote and ran {name}: {what}", away=True)
        return entry
