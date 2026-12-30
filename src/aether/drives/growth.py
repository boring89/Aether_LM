"""Growth (12-27): is Aether getting better, week by week? One summary from what the drives already keep.

The model's weights never change, so what can grow is what she keeps and uses: programs that solve a kind of
puzzle (the daily exam uses them and adds nothing, so its score is a fair measure), what she still knows weeks
after she read it (spaced review), and goals that go on from earlier ones. ``summary`` reads ``inner`` only;
the exam mixin signs one ``grew`` entry a week into the life log and tells her, and ``longrun_check`` prints it.
"""

from __future__ import annotations

from .laws import report as laws_report

WEEK = 7 * 86400.0


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def summary(inner: dict, now: float, exams: list[dict] | None = None) -> dict:
    """``exams``: Guard's marks (``Guard.Scores``, ``data/guard/exams.jsonl``) when there; else the drives' copy."""
    exams = exams if exams is not None else (inner.get("exams") or [])
    this_week = [e["right"] for e in exams if now - e.get("time", 0.0) < WEEK and "right" in e]
    last_week = [e["right"] for e in exams if WEEK <= now - e.get("time", 0.0) < 2 * WEEK and "right" in e]
    kept_uses = [e.get("how", {}).get("kept", 0) for e in exams if now - e.get("time", 0.0) < WEEK]
    solvers = ((inner.get("play") or {}).get("puzzle") or {}).get("solvers") or {}
    kinds = {kind: (mine if isinstance(mine, list) else [mine]) for kind, mine in solvers.items() if mine}
    quiz = inner.get("quiz") or {}
    stats = quiz.get("review_stats") or {}
    by_step = stats.get("by_step") or {}
    later = [by_step[s] for s in by_step if s != "0"]  # questions she had right before: still known?
    goals = [g for g in inner.get("goals") or [] if now - g.get("created", 0.0) < 4 * WEEK]
    return {
        "exam_week": _mean(this_week), "exam_week_before": _mean(last_week), "exam_of": exams[-1].get("of") if exams else None,
        "exam_kept_uses": _mean(kept_uses),
        "solvers": {kind: [f"{s.get('won', 0)}-{s.get('lost', 0)}" for s in mine] for kind, mine in kinds.items()},
        "reviewed": stats.get("asked", 0), "still_known": (f"{sum(r for r, _ in later)}/{sum(n for _, n in later)}"
                                                           if later else None),
        "learned": quiz.get("learned", 0), "reviews_waiting": len(quiz.get("reviews") or []),
        "goals_4w": len(goals), "goals_built_on": sum(1 for g in goals if g.get("builds_on")),
        "goals_reached_4w": sum(1 for g in goals if g.get("status") == "reached"),
        "laws": laws_report(inner)["laws"],  # M57
    }


def line(s: dict) -> str:
    """One line for a report."""
    week = "-" if s["exam_week"] is None else f"{s['exam_week']:g}"
    before = "" if s["exam_week_before"] is None else f" (week before {s['exam_week_before']:g})"
    solvers = ", ".join(f"{k} {'/'.join(v)}" for k, v in sorted(s["solvers"].items())) or "none"
    return (f"exam mean this week {week}/{s['exam_of'] or '-'}{before}, kept programs used {s['exam_kept_uses'] or 0}"
            f"/exam; solvers {solvers}; reviews {s['reviewed']} done, still known {s['still_known'] or '-'}, "
            f"learned {s['learned']}, waiting {s['reviews_waiting']}; goals 4w {s['goals_4w']} "
            f"({s['goals_reached_4w']} reached, {s['goals_built_on']} built on earlier); laws "
            + (", ".join(f"{k} {v * 100:.0f}%" for k, v in s.get("laws", {}).items()) or "none"))


def words(s: dict) -> str:
    """What she is told, in her language."""
    parts = []
    if s["exam_week"] is not None:
        parts.append(f"這週每日考卷平均答對 {s['exam_week']:g} 題"
                     + (f"（上週 {s['exam_week_before']:g}）" if s["exam_week_before"] is not None else ""))
    parts.append(f"我留下能解整類謎題的程式的種類：{len(s['solvers'])} 種")
    if s["still_known"]:
        parts.append(f"隔了幾週再複習，還記得 {s['still_known']}")
    if s.get("laws"):
        parts.append(f"我自己寫下、和實驗對得上的運動規律：{len(s['laws'])} 種")
    if s["goals_built_on"]:
        parts.append(f"近四週有 {s['goals_built_on']} 個目標是接著以前完成的目標往下做")
    return "我回頭看這一週有沒有進步：" + "；".join(parts) + "。"
