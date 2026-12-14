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

from aether.textutil import squeeze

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


CRAFT_PROMPT = """You are Aether. You have a small Linux computer of your own with Python 3 (standard library
only, no network, no keyboard input, at most 20 seconds), and a toolbox of modules you wrote before and kept:
{toolbox}

Make ONE module about something from what you read lately (below), or improve one of your own modules.
- Start the module with a docstring: one line saying what it does.
- Put the work in functions, and a main() that prints what it finds.
- Write 2 to 4 functions named test_... that check your functions with plain assert (no unittest).
- You may import your own modules by name.
- At most 80 lines.

Reply with exactly:
TITLE: <a few words: what it does>
NAME: <a module name: lowercase letters, digits, _ ; the same name as one of yours to improve it>
```python
<the module>
```
If nothing worth making comes to mind, write only: TITLE: NONE"""

CRAFT_FIX_PROMPT = """Your module's own tests did not all pass, or it failed to run. Here is the module and what
running its tests printed. Fix the module (or a test that is itself wrong). Reply with the whole corrected
module in one ```python block, nothing else."""


def check_runner(module: str) -> str:
    """The program that runs a module's own tests in the VM, then its main()."""
    return f"""import importlib, os, sys, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python -I leaves the script's folder out
m = importlib.import_module({module!r})
tests = [(n, f) for n, f in sorted(vars(m).items()) if n.startswith("test_") and callable(f)]
passed = 0
for n, f in tests:
    try:
        f()
        passed += 1
        print("PASS", n)
    except Exception:
        print("FAIL", n)
        traceback.print_exc(limit=3, file=sys.stdout)
print(f"TESTS {{passed}}/{{len(tests)}}")
if hasattr(m, "main"):
    print("--- main ---")
    m.main()
"""


TESTS = re.compile(r"^TESTS (\d+)/(\d+)$", re.M)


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
        if self._can("Toolbox.Keep"):  # 12-09: modules with their own tests, kept across boots
            return self.craft_something()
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
        if not ok and hasattr(self, "want_from_run"):
            self.want_from_run(what, ran)  # M42: a package it lacks, to look for online
        output = squeeze(ran.get("stdout", "") + ("\n" + ran["stderr"] if ran.get("stderr") else ""), 900, 900)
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
        entry["code"] = program[:6000]  # for `aether top` (12-09): the VM forgets it at the next boot
        entry.update(ok=ok, note=note[:300], next=nxt[:200], file=name, lines=program.count("\n") + 1,
                     output=squeeze(output, 500, 500))
        self.inner["makes"] = (self.inner.get("makes", []) + [entry])[-20:]
        self.request("Memory.Store", {"origin": "did", "text": f"我寫了一個小程式〈{what}〉（因為讀了《{reading['title']}》）"
                                              f"，{'它跑起來了' if ok else '它沒有跑成功'}：{note}"
                                              + (f" 下次想試：{nxt}" if nxt else ""),
                                      "kind": "note", "importance": 0.5}).wait(30)
        if output.strip():  # M36: what it really printed, as something seen, apart from what it thought of it
            self.request("Memory.Store", {"origin": "saw", "text": f"我的程式〈{what}〉實際印出的是：{squeeze(output, 150, 150)}",
                                          "kind": "note", "importance": 0.4}).wait(30)
        self.inner["outcomes"] = (self.inner["outcomes"] + [[1.0, 0.5] if ok else [0.0, 0.5]])[-30:]
        if self.record:
            self.record("made", {"what": what, "reading": reading["title"][:120], "ok": ok, "tries": entry["tries"],
                                 "lines": entry["lines"], "file": name})
        self._met("made", what, f"after reading «{reading['title']}»: {note}")
        self._emit(MADE, {"what": what, "ok": ok, "note": note[:300]})
        self._did("making", f"wrote and ran {name}: {what}", away=True)
        return entry

    # ------------------------------------------------------------------ crafting (with the toolbox)

    craft_fixes = 2

    def craft_something(self) -> dict | None:
        self.inner["last_action"]["making"] = self.clock()
        made = {m.get("reading") for m in self.inner.get("makes", [])}
        fresh = [r for r in self.inner["readings"] if r.get("note") and r.get("title") not in made]
        if not fresh:
            return None
        reading = fresh[-1]
        listed = self.request("Toolbox.List", {}).wait(30)
        kept = listed.value if listed.ok else []
        toolbox = "\n".join(f"- {t['name']}: {t.get('doc') or t.get('title')} ({t.get('tests', 0)} tests)"
                            for t in kept[-25:]) or "(empty so far)"
        files = self.request("Toolbox.Files", {}).wait(30)
        files = dict(files.value) if files.ok else {}
        try:
            answer = self._clean(self.model.chat([
                {"role": "system", "content": CRAFT_PROMPT.format(toolbox=toolbox)},
                {"role": "user", "content": f"«{reading['title']}»: {reading['note']}"}]).content)
        except Exception:  # noqa: BLE001 - no model now
            return None
        title = re.search(r"TITLE\s*[:：]\s*(.+)", answer)
        what = title.group(1).strip()[:120] if title else ""
        named = re.search(r"NAME\s*[:：]\s*`?([a-z][a-z0-9_]{0,40})`?", answer)
        module = named.group(1) if named else f"m{self.inner.get('make_seq', 0) + 1}"
        program = self._program(answer)
        entry = {"time": self.clock(), "reading": reading["title"], "what": what, "ok": False, "note": "",
                 "tries": 0, "module": module}
        if not what or what.strip(" .。").upper() == "NONE" or not program:
            entry["note"] = "nothing to make from it"
            self.inner["makes"] = (self.inner.get("makes", []) + [entry])[-20:]
            return None
        improving = f"{module}.py" in files
        self.inner["make_seq"] = self.inner.get("make_seq", 0) + 1
        passed = total = 0
        ran: dict = {}
        for attempt in range(self.craft_fixes + 1):
            entry["tries"] = attempt + 1
            result = self.request("VM.Run", {"name": f"check_{module}.py", "code": check_runner(module),
                                             "files": {**files, f"{module}.py": program}}).wait(60 + VM_BOOT_WAIT)
            if not result.ok:
                entry["note"] = f"could not run it: {result.code} {result.message}"[:200]
                self.inner["makes"] = (self.inner.get("makes", []) + [entry])[-20:]
                return None
            ran = result.value
            counted = TESTS.search(ran.get("stdout", ""))
            passed, total = (int(counted.group(1)), int(counted.group(2))) if counted else (0, 0)
            if ran.get("code") == 0 and total and passed == total:
                break
            if attempt < self.craft_fixes:
                try:
                    fix = self.model.chat([
                        {"role": "system", "content": CRAFT_FIX_PROMPT},
                        {"role": "user", "content": f"```python\n{program}\n```\n\nExit code: {ran.get('code')}\n"
                                                    f"output:\n{ran.get('stdout', '')[-1800:]}\n"
                                                    f"errors:\n{ran.get('stderr', '')[-1200:]}"
                                                    + ("" if total else "\n(No test_ functions were found.)")}])
                    program = self._program(self._clean(fix.content)) or program
                except Exception:  # noqa: BLE001
                    break
        ok = ran.get("code") == 0 and total > 0 and passed == total
        if not ok and hasattr(self, "want_from_run"):
            self.want_from_run(what, ran, own=[*files, f"{module}.py"])  # M42: a package it lacks
        kept_it = None
        if ok:
            keep = self.request("Toolbox.Keep", {"name": module, "code": program, "title": what,
                                                 "tests": total}).wait(30)
            kept_it = keep.value if keep.ok else None
        output = squeeze(ran.get("stdout", "") + ("\n" + ran["stderr"] if ran.get("stderr") else ""), 900, 900)
        try:
            look = self._clean(self.model.chat([
                {"role": "system", "content": LOOK_PROMPT.format(title=reading["title"], what=what,
                                                                 code=ran.get("code"), output=output)},
                {"role": "user", "content": "What did it show you?"}]).content)
        except Exception:  # noqa: BLE001
            look = ""
        found = re.search(r"NOTE\s*[:：]\s*(.+)", look)
        note = found.group(1).strip() if found else ""
        if to_hant is not None and available() and note:
            note = to_hant([note])[0]
        tests = f"自己寫的測試通過 {passed}/{total}" if total else "沒有寫成測試"
        shelf = ("，改進了工具箱裡的 " if improving else "，收進工具箱：") + module if kept_it else ""
        note = note or ("它跑出了結果。" if ok else "它沒能通過自己的測試。")
        entry["code"] = program[:6000]  # for `aether top` (12-09): the VM forgets it at the next boot
        entry.update(ok=ok, note=note[:300], file=f"{module}.py", lines=program.count("\n") + 1, tests=[passed, total],
                     kept=bool(kept_it), improved=improving and bool(kept_it), output=squeeze(output, 500, 500))
        self.inner["makes"] = (self.inner.get("makes", []) + [entry])[-20:]
        self.request("Memory.Store", {"origin": "did", "text": f"我寫了一個模組〈{what}〉（因為讀了《{reading['title']}》），{tests}{shelf}"
                                              f"：{note}", "kind": "note", "importance": 0.5}).wait(30)
        self.inner["outcomes"] = (self.inner["outcomes"] + [[1.0, 0.5] if ok else [0.0, 0.5]])[-30:]
        if self.record:
            self.record("made", {"what": what, "reading": reading["title"][:120], "ok": ok, "tries": entry["tries"],
                                 "lines": entry["lines"], "file": entry["file"], "tests": [passed, total],
                                 "kept": bool(kept_it), "improved": entry["improved"]})
        self._met("made", what, f"after reading «{reading['title']}»: {note}")
        self._emit(MADE, {"what": what, "ok": ok, "note": note[:300]})
        self._did("making", f"wrote {module}.py: {what}; its own tests {passed}/{total}"
                  + ("; kept in my toolbox" if kept_it else ""), away=True)
        return entry
