"""A read-only look at a long-running Aether (M18): is it alive, how big has it grown, what did it do?

    .venv/bin/python scripts/longrun_check.py            # print
    .venv/bin/python scripts/longrun_check.py --save     # also append to data/longrun/report.md

It asks the daemon for its status and reads files. It sends Aether nothing, answers no
approval and changes nothing but its own report.
"""

from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aether.config.settings import DATA_DIR  # noqa: E402
from aether.daemon import call as ask  # noqa: E402


def _eyes_note() -> str:
    """M40: the eyes' vocabulary, from eyes.json (written whole and atomically, so safe to read live)."""
    try:
        data = json.loads((DATA_DIR / "mind" / "eyes.json").read_text())
    except (OSError, ValueError):
        return ""
    known = sum(1 for w in data.get("words") or [] if w.get("name") and not w.get("tentative"))
    return f"; eyes {known} known, {int(data.get('named_today') or 0)} named today"


def online_line(online: dict | None, fresh=None, stale_after: float = 1800.0) -> str:
    """M42: one line on the online VM's proxy. The daemon reports what its component last saw (it asks the G16
    only when a run or Online.Status needs it); when that is older than ``stale_after`` (or never), the G16 is
    asked here, read-only (``net-status``, as scripts/vm_net.py does)."""
    from aether.vm.online import from_net_status, report_line
    online = online if isinstance(online, dict) else {}
    enabled = bool(online.get("enabled"))
    report = online if online.get("registered") else None
    if enabled and report is not None:
        checked = report.get("checked")
        if not isinstance(checked, (int, float)) or time.time() - checked > stale_after:
            try:
                if fresh is None:
                    import vm_net
                    fresh = vm_net.transport().run("net-status")
                report = {**report, **from_net_status(fresh)}
            except Exception:  # noqa: BLE001 - the daemon's own view stands, with its age
                pass
    return report_line(report, enabled)


def run(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def main() -> int:
    lines = [f"## {time.strftime('%Y-%m-%d %H:%M')}"]
    launchd = run("launchctl", "print", f"gui/{os.getuid()}/com.aether.daemon")
    facts = {k: v for k, v in (line.strip().split(" = ", 1) for line in launchd.splitlines() if " = " in line)
             if k in ("state", "pid", "runs", "last exit code")}
    lines.append(f"- launchd: {facts or 'agent not loaded'}")
    try:  # M30: stopped on purpose (python -m aether.daemon sleep) is not a fault
        note = json.loads((DATA_DIR / "paused.json").read_text())
        lines.append(f"- PAUSED by the user since {time.strftime('%m-%d %H:%M', time.localtime(note['since']))}"
                     f"{': ' + note['reason'] if note.get('reason') else ''}; "
                     "start it with `python -m aether.daemon wake` only when the user says")
    except (OSError, ValueError, KeyError):
        pass
    try:
        status = ask({"op": "status"})
        bad = [name for name, ok in status.get("healthy", {}).items() if not ok]
        lines.append(f"- up {status.get('up_hours')} h; unhealthy: {bad or 'none'}; quarantined: "
                     f"{list(status.get('quarantined') or {}) or 'none'}; deferred: {status.get('deferred')}; "
                     f"leaks: {status.get('leaks') or 'none'}")
        lines.append(f"- mood: {(status.get('mood') or {}).get('label')}; asleep: {status.get('asleep')}; "
                     f"goals: {status.get('goals') or 'none'}; inbox: {status.get('inbox')}")
        stepped = status.get("yield") or {}
        where = status.get("model") or {}  # M37: with the model on another machine
        if where:
            lines.append(f"- model: answered last by {where.get('current') or '-'}; "
                         + ", ".join(f"{m['model'].split('/v1/')[0]} {'up' if m['up'] else 'DOWN'}"
                                     for m in where.get("models") or [])
                         + (f"; stand-in {stepped.get('model_at')}, held {stepped.get('held')}"
                            if "model_at" in stepped else ""))
        vm = status.get("vm")  # 12-13: the workshop VM, on this Mac or the G16
        if vm:
            lines.append(f"- workshop VM: {'up on ' + str(vm.get('host')) if vm.get('alive') else 'resting'}"
                         + ("; A STOP IS OWED: its qemu may still run on the G16" if vm.get("stop_owed") else ""))
        lines.append("- " + online_line(status.get("online")))  # M42: the online VM's proxy
        if stepped.get("yielding"):
            lines.append(f"- STEPPED ASIDE since {time.strftime('%m-%d %H:%M', time.localtime(stepped['since']))}: "
                         f"something else is using the GPU ({stepped.get('gpu')}%); the model server is stopped "
                         "on purpose and comes back by itself")
        for entry in status.get("outlook") or []:  # M30: what comes next and what holds it back
            when = time.strftime("%m-%d %H:%M", time.localtime(entry["at"])) if entry.get("at") else "-"
            lines.append(f"  - next {entry['what']}: {'now' if entry.get('due') else when}"
                         + (f" (waiting: {entry['why']})" if entry.get("why") else ""))
        use = status.get("model_use") or {}
        if use.get("calls"):  # M30: where the model's time goes
            lines.append(f"- model use: {use['calls']} calls, busy {100 * use['busy_share']:.1f}% of "
                         f"{use['hours']} h")
            for who, row in list(use["by"].items())[:5]:
                lines.append(f"  - {who}: {row['calls']} calls, {row['seconds']:.0f} s (longest {row['longest_s']:.0f} s), "
                             f"read {row['prompt_tokens']} tokens ({row['cached_tokens']} from cache), "
                             f"wrote {row['written_tokens']}" + (f", {row['failed']} failed" if row["failed"] else ""))
        sub = status.get("subconscious") or {}
        if sub:  # M30: the tiny network underneath
            lines.append(f"- subconscious: {sub['incubating']} pairs incubating after {sub['scans']} scans; "
                         f"learned from {sub['learned_from']} musings; links found: best picks "
                         f"{sub['best']['fruitful']}/{sub['best']['mused']}, random picks "
                         f"{sub['random']['fruitful']}/{sub['random']['mused']}")
        waiting = ask({"op": "approvals"})
        lines.append(f"- waiting for approval: {waiting.get('approvals') or waiting or 'none'}")
    except Exception as exc:  # noqa: BLE001 - the daemon not answering is itself the finding
        lines.append(f"- the daemon does not answer: {exc}")
    try:
        pid = (DATA_DIR / "aether.pid").read_text().strip()
        rss, elapsed = run("ps", "-o", "rss=,etime=", "-p", pid).split()
        lines.append(f"- process {pid}: {int(rss) / 1024:.0f} MB resident, running for {elapsed}")
    except (OSError, ValueError):
        lines.append("- no process")
    sizes = {p.name: p.stat().st_size for p in [*DATA_DIR.glob("*.db"), DATA_DIR / "identity" / "lifelog.jsonl",
                                                DATA_DIR / "daemon.log"] if p.exists()}
    lines.append("- sizes: " + ", ".join(f"{name} {size / 1e6:.2f} MB" for name, size in sorted(sizes.items())))
    log = DATA_DIR / "identity" / "lifelog.jsonl"
    if log.exists():
        entries = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
        kinds = collections.Counter(e["kind"] for e in entries)
        lines.append(f"- life log: {len(entries)} entries; " + ", ".join(f"{k} {n}" for k, n in kinds.most_common()))
        # 12-30: the world hung 12-26..30 unseen (World only connects on Enter): how long since she was in it
        visits = [e["time"] for e in entries if e["kind"] == "world"]
        if visits:
            days = (time.time() - visits[-1]) / 86400
            lines.append(f"- 3D world: last visit {time.strftime('%m-%d %H:%M', time.localtime(visits[-1]))}"
                         + (f" — {days:.1f} days ago: WORLD NOT VISITED (is the G16 server serving?)"
                            if days > 1 else ""))
        for entry in entries[-5:]:
            when = time.strftime("%m-%d %H:%M", time.localtime(entry["time"]))
            lines.append(f"  - {when} {entry['kind']}: {str(entry['data'])[:140]}")
    daemon_log = DATA_DIR / "daemon.log"
    if daemon_log.exists():
        tail = daemon_log.read_text(errors="replace").splitlines()[-400:]
        errors = [line for line in tail if "Traceback" in line or "ERROR" in line or "quarantined" in line]
        lines.append(f"- daemon.log: {len(errors)} error lines in the last {len(tail)}"
                     + (f"; last: {errors[-1][:160]}" if errors else ""))
    model = run("curl", "-s", "-m", "5", "http://localhost:8080/health")
    # M30: the server unloads the model when idle (--sleep-idle-seconds); /health and /props do not wake it.
    # "own memory" is its footprint (what it holds that is not the model file): growth shows here.
    try:
        sleeping = json.loads(run("curl", "-s", "-m", "5", "http://localhost:8080/props") or "{}").get("is_sleeping")
    except ValueError:
        sleeping = None
    server = [line.split() for line in run("ps", "-axo", "pid=,rss=,comm=").splitlines()
              if line.strip().endswith("llama-server")]
    own = ""
    if server:
        found = re.search(r"Footprint:\s*([\d.]+)\s*(KB|MB|GB)", run("footprint", "-p", server[0][0]))
        if found:
            own = f", own memory {float(found.group(1)) * {'KB': 1e-6, 'MB': 1e-3, 'GB': 1.0}[found.group(2)]:.2f} GB"
    # M37: with the model on another machine the Mac's server is only a stand-in, stopped while that one answers
    remote = run("plutil", "-extract", "EnvironmentVariables.AETHER_MODEL_URL", "raw",
                 str(Path.home() / "Library/LaunchAgents/com.aether.daemon.plist")).strip()
    if remote and "localhost" not in remote and "127.0.0.1" not in remote:
        from aether.hosting import remote_ready  # the key stays in this process, never on a command line
        from aether.config import settings
        answer = '{"status":"ok"}' if remote_ready(remote, settings.model_key()) else ""
        lines.append(f"- remote model server {remote.split('/v1/')[0]}: {answer or 'NOT REACHABLE'}")
    lines.append(f"- {'local stand-in' if remote and 'localhost' not in remote else 'model server'}: "
                 f"{model or ('stopped' if remote and 'localhost' not in remote else 'not reachable')}"
                 + (" (model unloaded while idle)" if sleeping else "")
                 + (f"; {sum(int(row[1]) for row in server) / 1e6:.2f} GB resident{own}" if server else ""))
    try:  # M29/M30: what it makes, plays, remembers and writes
        inner = json.loads((DATA_DIR / "mind" / "drives.json").read_text())
        play = inner.get("play") or {}
        puzzle, chess, story = play.get("puzzle") or {}, play.get("chess_record") or {}, play.get("story") or {}
        quiz = inner.get("quiz") or {}
        makes = inner.get("makes") or []
        desk = inner.get("desktop") or {}  # M39: using the computer
        lines.append(
            f"- activity: programs {sum(1 for m in makes if m.get('ok'))}/{len(makes)} ran; "
            f"puzzles {puzzle.get('won', 0)} right {puzzle.get('lost', 0)} wrong (level {puzzle.get('level', 1)}); "
            f"chess {chess.get('won', 0)}-{chess.get('lost', 0)}-{chess.get('drawn', 0)} (engine {chess.get('skill', 0)}); "
            f"story {story.get('game', '-')} x{story.get('sessions', 0)}; "
            f"quiz {quiz.get('right', 0)}/{quiz.get('asked', 0)} remembered; "
            f"desktop {desk.get('won', 0)}/{desk.get('tries', 0)} (level {desk.get('level', 1)}{_eyes_note()}); "
            f"writings {len(inner.get('writings') or [])}; shelves {len(inner.get('shelves') or {})}")
        exams = inner.get("exams") or []  # M36: the same paper every day
        if exams:
            last = exams[-1]
            lines.append(f"- daily exam: {' → '.join(e['score'] for e in exams[-7:])}; last by kind "
                         + ", ".join(f"{k} {v}" for k, v in last["by_kind"].items())
                         + f"; kept solvers: {', '.join(sorted(puzzle.get('solvers') or {})) or 'none'}")
        try:  # 12-27: is she growing? exam mean by week, kept programs, spaced review, goals built on
            from aether.drives import growth
            marks_file = DATA_DIR / "guard" / "exams.jsonl"
            marks = ([json.loads(x) for x in marks_file.read_text().splitlines() if x.strip()]
                     if marks_file.exists() else None)
            lines.append("- growth: " + growth.line(growth.summary(inner, time.time(), marks)))
        except Exception as exc:  # noqa: BLE001 - a report line, never a failure
            lines.append(f"- growth: unknown ({exc})")
    except (OSError, ValueError) as exc:
        lines.append(f"- activity: unknown ({exc})")
    report = "\n".join(lines)
    print(report)
    if "--save" in sys.argv:
        out = DATA_DIR / "longrun" / "report.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as fh:
            fh.write(report + "\n\n")
        print(f"-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
