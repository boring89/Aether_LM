"""``scripts/aether top``: a live view of Aether in the terminal, like htop. Read-only; ``q`` quits.

Views (number keys, or Tab): 1 overview, 2 chess (the board, its thought for each move), 3 programs (the
code it wrote and what it printed), 4 story (the last session of a text adventure). Arrow keys or j/k scroll.

What it shows, refreshed every two seconds:
- the header: up time, awake or asleep, mood, letters waiting, whether it stepped aside for the GPU;
- the machine: the daemon's memory, the model server (loaded or unloaded, its memory), GPU, swap, the VM;
- what comes next (the outlook) with countdowns, and the open goals;
- what it did lately (its own record) and the life log;
- totals (programs, puzzles, chess, stories, quiz) and the subconscious; model calls by caller;
- the last words with the user, and the last warnings in ``daemon.log``.

Nothing here changes Aether: it asks the daemon for its status and reads files.
"""

from __future__ import annotations

import curses
import json
import re
import subprocess
import time
import unicodedata
from pathlib import Path

from .config import settings

DATA = settings.DATA_DIR
MODEL_PROPS = "http://localhost:8080/props"


# ---------------------------------------------------------------------------- collecting


def _run(*command: str, timeout: float = 3.0) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _tail(path: Path, lines: int, size: int = 200_000) -> list[str]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - size))
            return fh.read().decode("utf-8", "replace").splitlines()[-lines:]
    except OSError:
        return []


def collect(data: Path = DATA, status=None) -> dict:
    """Everything the screen shows, as plain data (``status``: the daemon's, or a function that asks it)."""
    out: dict = {"time": time.time()}
    try:
        if status is None:
            from .daemon import call
            status = lambda: call({"op": "status"})  # noqa: E731
        out["status"] = status() if callable(status) else status
    except Exception as exc:  # noqa: BLE001 - not running: say so and keep looking
        out["status"], out["down"] = None, str(exc)[:120]
    try:
        out["inner"] = json.loads((data / "mind" / "drives.json").read_text())
    except (OSError, ValueError):
        out["inner"] = {}
    log = []
    for line in _tail(data / "identity" / "lifelog.jsonl", 12):
        try:
            entry = json.loads(line)
            log.append((entry["time"], entry["kind"], entry.get("data") or {}))
        except (ValueError, KeyError):
            pass
    out["life"] = log
    out["warnings"] = [line for line in _tail(data / "daemon.log", 400)
                       if " WARNING " in line or " ERROR " in line][-4:]
    try:
        import sqlite3
        with sqlite3.connect(f"file:{data / 'conversation.db'}?mode=ro", uri=True, timeout=1) as db:
            out["talk"] = db.execute("SELECT role, content FROM messages ORDER BY rowid DESC LIMIT 2").fetchall()[::-1]
    except Exception:  # noqa: BLE001
        out["talk"] = []
    props = _run("curl", "-s", "-m", "1", MODEL_PROPS, timeout=2)
    try:
        out["model_sleeping"] = json.loads(props).get("is_sleeping") if props else None
    except ValueError:
        out["model_sleeping"] = None
    out["model_up"] = bool(props)
    rows = [line.split(None, 2) for line in _run("ps", "-axo", "pid=,rss=,comm=").splitlines()]
    out["model_gb"] = sum(int(r[1]) for r in rows if len(r) == 3 and r[2].endswith("llama-server")) / 1e6
    # 12-13: the daemon's VM component says whether its VM is up and where (the G16's is no process here);
    # an aether-vm process on this Mac counts too, as before (one the component does not own included)
    vm = (out.get("status") or {}).get("vm")
    process = any(len(r) == 3 and r[2].endswith("aether-vm") for r in rows)
    if isinstance(vm, dict) and vm.get("alive"):
        out["vm_up"], out["vm_host"] = True, str(vm.get("host") or "local")
    elif isinstance(vm, dict):
        out["vm_up"], out["vm_host"] = process, "local" if process else str(vm.get("host") or "local")
    else:
        out["vm_up"] = process
    swap = re.search(r"used = ([\d.]+)M", _run("sysctl", "vm.swapusage"))
    out["swap_gb"] = float(swap.group(1)) / 1024 if swap else None
    paused = data / "paused.json"
    out["paused"] = json.loads(paused.read_text()).get("why", "paused") if paused.exists() else ""
    return out


# ---------------------------------------------------------------------------- drawing


def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clip(text: str, room: int) -> str:
    """Cut ``text`` to ``room`` terminal columns (Chinese characters take two)."""
    text = re.sub(r"\s*\n\s*|\t", " ", str(text))
    if width(text) <= room:
        return text
    out, used = [], 0
    for c in text:
        w = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if used + w > room - 1:
            break
        out.append(c)
        used += w
    return "".join(out) + "…"


def ago(t: float, now: float) -> str:
    s = now - t
    return f"{s:.0f}s" if s < 90 else f"{s / 60:.0f}m" if s < 5400 else f"{s / 3600:.1f}h"


def until(t: float, now: float) -> str:
    s = t - now
    if s <= 0:
        return "now"
    return f"in {s / 60:.0f}m" if s < 5400 else f"in {s / 3600:.1f}h"


def bar(value: float, room: int) -> str:
    filled = max(0, min(room, round(value * room)))
    return "█" * filled + "·" * (room - filled)


LIFE = {"read": lambda d: f"read «{d.get('title', '')}» part {d.get('part', '')}",
        "played": lambda d: f"played {d.get('game', '')}" + (f": {d['result']}" if d.get("result") else ""),
        "made": lambda d: f"made {d.get('file', '')}: {d.get('what', '')} ({'ran' if d.get('ok') else 'failed'})",
        "desktop": lambda d: f"used the computer: {d.get('kind', '')}, level {d.get('level', '')} "
                             f"({'done' if d.get('good') else 'not done'})",
        "quizzed": lambda d: f"quiz: {'remembered' if d.get('right') else 'forgot'}",
        "mused": lambda d: "mused: " + (d.get("insight") or "no link"),
        "visited": lambda d: f"visit from {d.get('by', '')}",
        "wrote": lambda d: f"wrote a {d.get('kind', 'letter')}",
        "memory_checkpoint": lambda d: f"memory checkpoint ({d.get('records')} records)",
        "slept": lambda d: "the daemon stopped",
        "awoke": lambda d: f"the daemon started ({d.get('model', '')})",
        "sleep": lambda d: "went to sleep",
        "tended": lambda d: f"tended the garden, day {d.get('day')}: {', '.join(d.get('done') or []) or 'only looked'}",
        "looked": lambda d: f"looked at «{d.get('title', '')}»",
        "drew": lambda d: f"drew «{d.get('title', '')}»" + (" (redrew it)" if d.get("revised") else ""),
        "goal_set": lambda d: f"set a goal: {d.get('text', '')}",
        "mood": lambda d: f"mood: {d.get('label', '')}"}


VIEWS = ("overview", "chess", "programs", "story")


def lines(d: dict, cols: int, view: str = "overview") -> list[tuple[str, int]]:
    """The screen as (text, style) rows; style 0 plain, 1 title, 2 good, 3 warn, 4 dim."""
    if view != "overview":
        return {"chess": chess_lines, "programs": program_lines, "story": story_lines}[view](d, cols)
    now, s, inner = d["time"], d.get("status") or {}, d.get("inner") or {}
    rows: list[tuple[str, int]] = []
    add = lambda text, style=0: rows.append((clip(text, cols - 1), style))  # noqa: E731

    if d.get("status") is None:
        add(f"Aether is not answering: {d.get('down', '')}", 3)
    mood = s.get("mood") or {}
    state = "paused: " + d["paused"] if d.get("paused") else "asleep" if s.get("asleep") else "awake"
    add(f"Aether  up {s.get('up_hours', 0):.1f}h  {state}  mood: {mood.get('label', '?')}  "
        f"letters waiting: {s.get('inbox', 0)}  {time.strftime('%H:%M:%S', time.localtime(now))}", 1)
    if mood:
        add(f"  feeling   pleasant {bar((mood.get('valence', 0) + 1) / 2, 20)}  "
            f"stirred {bar(mood.get('arousal', 0), 20)}")
    unhealthy = [n for n, ok in (s.get("healthy") or {}).items() if not ok]
    quarantined = list((s.get("quarantined") or {}))
    if unhealthy or quarantined:
        add(f"  unhealthy: {', '.join(unhealthy) or '-'}  quarantined: {', '.join(quarantined) or '-'}", 3)

    add("")
    add("MACHINE", 1)
    res, yielding = s.get("resources") or {}, s.get("yield") or {}
    model = ("unloaded (idle)" if d.get("model_sleeping") else "loaded") if d.get("model_up") else "NOT REACHABLE"
    add(f"  daemon {res.get('rss_mb', 0):.0f} MB, {res.get('threads', 0)} threads   "
        f"model server: {model}, {d.get('model_gb', 0):.2f} GB   GPU {yielding.get('gpu', 0) or 0:.0f}%"
        + ("  (stepped aside for the GPU)" if yielding.get("yielding") else ""),
        3 if not d.get("model_up") else 0)
    swap = d.get("swap_gb")
    add(f"  swap {swap:.1f} GB" if swap is not None else "  swap ?", 3 if swap and swap > 6 else 0)
    away = d.get("vm_host") not in (None, "local", "none") and d.get("vm_up")  # 12-13: up on the G16
    rows[-1] = (rows[-1][0] + f"   workshop VM: {'up' if d.get('vm_up') else 'resting'}"
                + (f" on {str(d['vm_host']).split('@')[-1]}" if away else "") + "   "
                f"leaks: {len(s.get('leaks') or [])}", rows[-1][1])
    use = s.get("model_use") or {}
    by = use.get("by") or {}
    callers = ", ".join(f"{k} {v.get('calls', 0)}" for k, v in sorted(by.items(), key=lambda kv: -kv[1].get("calls", 0)))
    add(f"  model busy {use.get('busy_share', 0) * 100:.0f}% of {use.get('hours', 0):.1f}h, "
        f"{use.get('calls', 0)} calls" + (f" ({callers})" if callers else ""))

    add("")
    add("NEXT", 1)
    for row in sorted(s.get("outlook") or [], key=lambda r: r.get("at") or 9e18)[:6]:
        when = until(row["at"], now) if row.get("at") else "-"
        add(f"  {when:>9}  {row['what']:<14} {row.get('why') or ''}", 4 if row.get("why") else 0)
    for goal in (s.get("goals") or [])[:2]:
        add(f"  goal: {goal}", 4)

    add("")
    add("LATELY (its own record)", 1)
    for t, what in (inner.get("doings") or [])[-5:][::-1]:
        add(f"  {ago(t, now):>5} ago  {what}")

    add("")
    add("LIFE LOG", 1)
    for t, kind, data in d.get("life", [])[-6:][::-1]:
        text = LIFE.get(kind, lambda x: kind + (" " + json.dumps(x, ensure_ascii=False) if x else ""))(data)
        add(f"  {time.strftime('%H:%M', time.localtime(t))}  {text}", 4 if kind in ("memory_checkpoint", "slept", "awoke") else 0)

    add("")
    add("TOTALS", 1)
    play = inner.get("play") or {}
    puzzle, chess, story = play.get("puzzle") or {}, play.get("chess_record") or {}, play.get("story") or {}
    makes, quiz = inner.get("makes") or [], inner.get("quiz") or {}
    game = play.get("chess") or {}
    add(f"  programs {sum(1 for m in makes if m.get('ok'))}/{len(makes)} ran   "
        f"puzzles {puzzle.get('won', 0)}✓ {puzzle.get('lost', 0)}✗ (level {puzzle.get('level', 1)})   "
        f"chess {chess.get('won', 0)}-{chess.get('lost', 0)}-{chess.get('drawn', 0)} (engine {chess.get('skill', 0)})"
        + (f", a game at move {len(game.get('moves', [])) // 2 + 1}" if game else ""))
    add(f"  story {story.get('game', '-')} ×{story.get('sessions', 0)}   quiz {quiz.get('right', 0)}/{quiz.get('asked', 0)} "
        f"remembered   readings {len(inner.get('read_times') or [])} in 24h   writings {len(inner.get('writings') or [])}")
    sub = s.get("subconscious") or {}
    if sub:
        best, rand = sub.get("best") or {}, sub.get("random") or {}
        add(f"  subconscious: {sub.get('incubating', 0)} pairs waiting, {sub.get('scans', 0)} scans, learned from "
            f"{sub.get('learned_from', 0)}; links {best.get('fruitful', 0)}/{best.get('mused', 0)} picked, "
            f"{rand.get('fruitful', 0)}/{rand.get('mused', 0)} random")

    add("")
    add("LAST WORDS", 1)
    for role, content in d.get("talk") or []:
        add(f"  {'you' if role == 'user' else 'Aether'}: {content}", 0 if role == "user" else 2)

    if d.get("warnings"):
        add("")
        add("WARNINGS (daemon.log)", 1)
        for line in d["warnings"][::-1]:
            add("  " + line[11:19] + " " + line[24:].replace("WARNING ", "").replace("aether.", ""), 3)
    return rows


def _adder(rows: list, cols: int):
    return lambda text="", style=0: rows.append((clip(text, cols - 1), style))


def chess_lines(d: dict, cols: int) -> list[tuple[str, int]]:
    rows: list[tuple[str, int]] = []
    add = _adder(rows, cols)
    play = (d.get("inner") or {}).get("play") or {}
    record = play.get("chess_record") or {}
    game, live = play.get("chess"), True
    if not game:
        game, live = play.get("chess_last"), False
    add(f"CHESS  record {record.get('won', 0)}-{record.get('lost', 0)}-{record.get('drawn', 0)}  "
        f"(won-lost-drawn), engine level {record.get('skill', 0)}", 1)
    if not game:
        add("  no game yet")
        return rows
    moves = game.get("moves") or []
    add(f"  {'a game in progress' if live else 'the last game: ' + str(game.get('result'))}, Aether plays "
        f"{game.get('color')}, {len(moves)} plies (move {len(moves) // 2 + 1})"
        + (f", second thoughts {game['second_thoughts']}" if game.get("second_thoughts") else ""))
    add("")
    for line in (game.get("board") or "(the board is drawn from the next move on)").splitlines():
        add("  " + line, 0)
    add("")
    pairs = [f"{i // 2 + 1}.{' '.join(moves[i:i + 2])}" for i in range(0, len(moves), 2)]
    line = "  moves:"
    for pair in pairs:  # wrapped, not cut
        if width(line) + len(pair) + 1 > cols - 2:
            add(line, 4)
            line = "        "
        line += " " + pair
    add(line, 4)
    add("")
    add("ITS THOUGHTS", 1)
    for t in (game.get("thoughts") or [])[-10:][::-1]:
        flag = f"  ⚠ warned, kept {t['move']}" if t.get("warned") else ""
        drop = f"  (gave away {t['drop'] / 100:.1f} pawns)" if t.get("drop") and t["drop"] >= 100 else ""
        add(f"  ply {t['ply']:>3}  {t['move']:<6} {t.get('think') or ''}{flag}{drop}",
            3 if drop else 0)
    if not game.get("thoughts"):
        add("  (recorded from the next move on)", 4)
    lessons = play.get("chess_lessons") or []
    if lessons:
        add("")
        add("LESSONS", 1)
        for lesson in lessons[-3:]:
            add("  " + lesson)
    return rows


def program_lines(d: dict, cols: int) -> list[tuple[str, int]]:
    rows: list[tuple[str, int]] = []
    add = _adder(rows, cols)
    makes = (d.get("inner") or {}).get("makes") or []
    add(f"PROGRAMS  {sum(1 for m in makes if m.get('ok'))}/{len(makes)} ran", 1)
    if not makes:
        add("  none yet")
        return rows
    for m in makes[-4:-1][::-1]:
        add(f"  earlier: {m.get('file', '-')}  {m.get('what', '')}  ({'ran' if m.get('ok') else 'failed'})", 4)
    m = makes[-1]
    add("")
    tests = m.get("tests")
    add(f"{m.get('file', '-')}: {m.get('what', '')}  —  from «{m.get('reading', '')}», "
        f"{'ran' if m.get('ok') else 'failed'}" + (f", its own tests {tests[0]}/{tests[1]}" if tests else "")
        + (", kept in its toolbox" if m.get("kept") else ""), 2 if m.get("ok") else 3)
    if m.get("note"):
        add(f"  it says: {m['note']}")
    add("")
    add("CODE", 1)
    code = m.get("code")
    if code:
        for number, line in enumerate(code.splitlines(), 1):
            add(f"  {number:>3}  {line}", 0)
    else:
        add("  (the code is kept from the next program on)", 4)
    add("")
    add("OUTPUT", 1)
    for line in (m.get("output") or "").splitlines()[-20:]:
        add("  " + line, 4)
    return rows


def story_lines(d: dict, cols: int) -> list[tuple[str, int]]:
    rows: list[tuple[str, int]] = []
    add = _adder(rows, cols)
    play = (d.get("inner") or {}).get("play") or {}
    story = play.get("story") or {}
    done = play.get("stories") or []
    add(f"STORY  {story.get('game', '-')}, session {story.get('sessions', 0)}, score {story.get('score')}"
        + ("  (set aside)" if story.get("set_aside") else "  (ended)" if story.get("ended") else ""), 1)
    if done:
        add("  played before: " + ", ".join(f"{s['game']} ×{s.get('sessions', 0)}"
                                            + (" (set aside)" if s.get("set_aside") else "") for s in done[-6:]), 4)
    add("")
    add("ITS NOTES", 1)
    for line in (story.get("notes") or "").splitlines():
        add("  " + line)
    add("")
    add("LAST SESSION", 1)
    transcript = story.get("transcript")
    if transcript:
        for entry in transcript:
            first, *rest = entry.splitlines() or [""]
            add("  " + first, 2)
            for line in rest[:6]:
                add("    " + line, 0)
    else:
        add("  commands: " + ", ".join((story.get("commands") or [])[-14:]), 0)
        add("  (the full session is kept from the next one on)", 4)
    return rows


def draw(screen, d: dict, view: str = "overview", offset: int = 0) -> None:
    screen.erase()
    rows, cols = screen.getmaxyx()
    for y, (text, style) in enumerate(lines(d, cols, view)[offset:offset + rows - 1]):
        attr = {1: curses.A_BOLD | curses.color_pair(1), 2: curses.color_pair(2), 3: curses.color_pair(3),
                4: curses.A_DIM}.get(style, 0)
        try:
            screen.addstr(y, 0, text, attr)
        except curses.error:
            pass
    try:
        tabs = "  ".join(f"[{i}] {v}" if v != view else f"<{i} {v}>" for i, v in enumerate(VIEWS, 1))
        screen.addstr(rows - 1, 0, clip(f"{tabs}   ↑↓ scroll · r refresh · q quit · read-only", cols - 1),
                      curses.A_DIM)
    except curses.error:
        pass
    screen.refresh()


def _loop(screen, every: float) -> None:
    curses.curs_set(0)
    curses.use_default_colors()
    for pair, colour in ((1, curses.COLOR_CYAN), (2, curses.COLOR_GREEN), (3, curses.COLOR_YELLOW)):
        curses.init_pair(pair, colour, -1)
    screen.timeout(200)
    data, last = collect(), time.monotonic()
    view, offset = "overview", 0
    while True:
        draw(screen, data, view, offset)
        key = screen.getch()
        if key in (ord("q"), ord("Q"), 27):
            return
        if ord("1") <= key <= ord(str(len(VIEWS))):
            view, offset = VIEWS[key - ord("1")], 0
        elif key == 9:  # Tab
            view, offset = VIEWS[(VIEWS.index(view) + 1) % len(VIEWS)], 0
        elif key in (curses.KEY_DOWN, ord("j")):
            offset += 1
        elif key in (curses.KEY_UP, ord("k")):
            offset = max(0, offset - 1)
        elif key == curses.KEY_NPAGE:
            offset += 20
        elif key == curses.KEY_PPAGE:
            offset = max(0, offset - 20)
        if key in (ord("r"), ord("R")) or time.monotonic() - last >= every:
            data, last = collect(), time.monotonic()


def main(argv: list[str] | None = None) -> int:
    import locale
    locale.setlocale(locale.LC_ALL, "")
    if argv and argv[0] == "--once":  # print one screen, for logs and tests: --once [view]
        for text, _ in lines(collect(), 120, argv[1] if len(argv) > 1 and argv[1] in VIEWS else "overview"):
            print(text)
        return 0
    curses.wrapper(_loop, 2.0)
    return 0
