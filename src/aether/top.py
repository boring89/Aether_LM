"""``scripts/aether top``: a live view of Aether in the terminal, like htop. Read-only; ``q`` quits.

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
    out["vm_up"] = any(len(r) == 3 and r[2].endswith("aether-vm") for r in rows)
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


def lines(d: dict, cols: int) -> list[tuple[str, int]]:
    """The screen as (text, style) rows; style 0 plain, 1 title, 2 good, 3 warn, 4 dim."""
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
    rows[-1] = (rows[-1][0] + f"   workshop VM: {'up' if d.get('vm_up') else 'resting'}   "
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


def draw(screen, d: dict) -> None:
    screen.erase()
    rows, cols = screen.getmaxyx()
    for y, (text, style) in enumerate(lines(d, cols)[:rows - 1]):
        attr = {1: curses.A_BOLD | curses.color_pair(1), 2: curses.color_pair(2), 3: curses.color_pair(3),
                4: curses.A_DIM}.get(style, 0)
        try:
            screen.addstr(y, 0, text, attr)
        except curses.error:
            pass
    try:
        screen.addstr(rows - 1, 0, clip("q quit · r refresh · read-only", cols - 1), curses.A_DIM)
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
    while True:
        draw(screen, data)
        key = screen.getch()
        if key in (ord("q"), ord("Q"), 27):
            return
        if key in (ord("r"), ord("R")) or time.monotonic() - last >= every:
            data, last = collect(), time.monotonic()


def main(argv: list[str] | None = None) -> int:
    import locale
    locale.setlocale(locale.LC_ALL, "")
    if argv and argv[0] == "--once":  # print one screen, for logs and tests
        for text, _ in lines(collect(), 120):
            print(text)
        return 0
    curses.wrapper(_loop, 2.0)
    return 0
