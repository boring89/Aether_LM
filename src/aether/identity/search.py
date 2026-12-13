"""Searching Aether's own record (12-10): what it did (the life log) and what it said (the conversation log).

Before, Aether answered "did you…?" from a list of the last 48 hours, and "you said…" from what was still in its
context. In the first visit (12-10) it doubted a number it had said itself a few minutes before (the message
had been trimmed away), and its visitor doubted a psychology text Aether really had read on 12-09.

Matching is by plain terms, the same in both logs: English words of four letters or more, numbers of two
digits or more, and pairs of Chinese characters (without the little words that are in every question).
"""

from __future__ import annotations

import json
import re
import time

STOP_EN = {"what", "that", "this", "with", "have", "your", "about", "from", "were", "when", "which", "there",
           "they", "them", "then", "than", "been", "just", "like", "said", "tell", "told", "really", "would",
           "could", "should", "think", "know", "read", "does", "didn", "into", "some", "more", "also", "only",
           "aether", "claude", "visitor", "user", "says", "mentioned", "remember"}
# characters of questions and talk, not of topics: a pair with one of them is not a term
STOP_ZH = set("的了嗎呢吧啊呀你我他她它們是在有和與及說過讀看這那麼什怎樣個一不也就都還很會要想到把被對從給讓得著嘛")

DESCRIBE = {
    "read": lambda d: f"read «{d.get('title')}» ({d.get('source')})",
    "made": lambda d: f"wrote a program «{d.get('what')}» ({'ran' if d.get('ok') else 'failed'})",
    "desktop": lambda d: f"used the computer ({d.get('kind')}, level {d.get('level')}): "
                         f"{'done' if d.get('good') else 'not done'}",
    "played": lambda d: f"played {d.get('game')}" + (f" «{d.get('title')}»" if d.get("title") else "")
    + (f", score {d.get('score')}" if d.get("score") is not None else ""),
    "quizzed": lambda d: f"quizzed itself on «{d.get('title')}»: {'right' if d.get('right') else 'wrong'}",
    "wrote": lambda d: f"wrote a {d.get('kind')} «{d.get('title')}»",
    "mused": lambda d: "mused" + (f": {d.get('insight')}" if d.get("insight") else ""),
    "goal_set": lambda d: f"set a goal: {str(d.get('goal'))[:160]}",
    "goal_reached": lambda d: f"reached a goal: {str(d.get('goal'))[:160]}",
    "visited": lambda d: f"was visited by {d.get('by')}",
}


def terms(text: str) -> set[str]:
    """The words of ``text`` that say what it is about."""
    text = text.lower()
    found = {w for w in re.findall(r"[a-z][a-z'-]{3,}", text) if w.strip("'-") not in STOP_EN}
    found |= set(re.findall(r"\d{2,}", text))
    for run in re.findall(r"[㐀-鿿]+", text):
        found |= {run[i:i + 2] for i in range(len(run) - 1) if not (set(run[i:i + 2]) & STOP_ZH)}
    return found


def score(wanted: set[str], text: str) -> int:
    """How well ``text`` matches ``wanted``: a word or number counts 3, a pair of characters 1; 0 unless it
    is enough to call it a match."""
    text = text.lower()
    hits = [t for t in wanted if t in text]
    strong = sum(1 for t in hits if not re.fullmatch(r"[㐀-鿿]{2}", t))  # a word or a number
    cjk = len(hits) - strong
    if strong or cjk >= 2 or (cjk == 1 and sum(1 for t in wanted if re.fullmatch(r"[㐀-鿿]{2}", t)) == 1):
        return 3 * strong + cjk
    return 0


def describe(entry: dict) -> str | None:
    """One line for a life-log entry, or None for the kinds that are not doings (checkpoints, moods…)."""
    what = DESCRIBE.get(entry.get("kind"))
    if what is None:
        return None
    stamp = time.strftime("%m-%d %H:%M", time.localtime(entry.get("time", 0)))
    return f"{stamp} " + re.sub(r"\s+", " ", what(entry.get("data") or {}))


def search_log(entries: list[dict], query: str, limit: int = 6) -> list[str]:
    """The life-log doings about ``query``, best first, then newest."""
    wanted = terms(query)
    if not wanted:
        return []
    ranked = []
    for entry in entries:
        line = describe(entry)
        if line is None:
            continue
        haystack = line + " " + json.dumps(entry.get("data") or {}, ensure_ascii=False)
        points = score(wanted, haystack)
        if points:
            ranked.append((points, entry.get("time", 0), line))
    ranked.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return [line for _, _, line in ranked[:limit]]


def search_said(messages: list[tuple[int, str]], query: str, limit: int = 2, width: int = 300) -> list[str]:
    """Aether's own earlier words about ``query``: (id, text) pairs in, excerpts around the match out."""
    wanted = terms(query)
    if not wanted:
        return []
    ranked = []
    for row_id, text in messages:
        points = score(wanted, text)
        if not points:
            continue
        low = text.lower()
        # around the most telling term: a long number first ("3200"), then a word, then a pair of characters
        hits = sorted((t for t in wanted if t in low), key=lambda t: (t.isdigit() and len(t) >= 3, len(t)), reverse=True)
        first = low.find(hits[0]) if hits else 0
        start = max(0, first - width // 3)
        excerpt = re.sub(r"\s+", " ", text[start:start + width]).strip()
        ranked.append((points // 3, row_id, ("…" if start else "") + excerpt + ("…" if start + width < len(text) else "")))
    if not ranked:
        return []
    # of the best matches by words and numbers, the earliest: the first time it was said is the source, and a
    # later reply may only repeat it, or doubt it (12-10: "I am not sure I really said 3200x")
    best = max(r[0] for r in ranked)
    ranked = sorted((r for r in ranked if r[0] == best), key=lambda r: r[1])
    return [excerpt for _, _, excerpt in ranked[:limit]]


def read_titles(memories: list[str]) -> list[str]:
    """The titles in Aether's reading notes ("我讀了《…》" / "I read «…»"), for a search in the life log: a
    question in Chinese finds the note of an English text, where the life log has only its English title."""
    titles = []
    for text in memories:
        for title in re.findall(r"(?:讀了|read)\s*[《«]([^》»]{2,120})[》»]", text):
            if title not in titles:
                titles.append(title)
    return titles
