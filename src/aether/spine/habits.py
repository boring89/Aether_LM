"""Habits (M43 S5, docs/m43.md §5): small body-only policies learned from her own world commands.

What a habit knows is how often, after one action of hers, she chose another: counts of (last action, next
action), with targets kept as kinds ("apple-2" is an apple). It suggests only when she gave no clear command, only
a body action (getting up, looking, walking to something), and only one it has seen her choose often enough after
the same last action. It never moves things, speaks, names, plants or breaks: what she does to the world stays
hers. What it learns from is her commands only, never its own suggestions, and never touch, force or any reward
(the M49 rule): the only measure is what she chose.
"""

from __future__ import annotations

import re

BODY = frozenset({"get_up", "look_around", "look_back", "look_at", "go_to"})
START = "start"
MIN_SEEN = 2     # times she chose it after the same last action
MIN_SHARE = 0.4  # of everything she chose after that action


def kind_of(target: str | None) -> str:
    """"apple-2" → "apple"; "oak-tree" stays; no target → ""."""
    return re.sub(r"-\d+$", "", str(target or "")).strip()


def key(action: str, target: str | None = None) -> str:
    return f"{action}:{kind_of(target)}" if kind_of(target) else str(action)


class Habits:
    def __init__(self, counts: dict | None = None):
        self.counts: dict[str, dict[str, int]] = {k: dict(v) for k, v in (counts or {}).items()}

    def learn(self, prev: str, action: str, target: str | None = None) -> None:
        nxt = self.counts.setdefault(prev or START, {})
        k = key(action, target)
        nxt[k] = nxt.get(k, 0) + 1

    def suggest(self, prev: str, offered: list[dict]) -> dict | None:
        """The offered body action she most often chose after ``prev``, if she chose it often enough."""
        after = self.counts.get(prev or START) or {}
        total = sum(after.values())
        best, best_n = None, 0
        for a in offered:
            if a.get("action") not in BODY or a.get("words"):
                continue
            n = after.get(key(a["action"], a.get("target")), 0)
            if n > best_n:
                best, best_n = a, n
        if best is None or best_n < MIN_SEEN or best_n / total < MIN_SHARE:
            return None
        return {"action": best["action"], "target": best.get("target"), "says": best.get("says", ""),
                "seen": best_n, "share": round(best_n / total, 2)}
