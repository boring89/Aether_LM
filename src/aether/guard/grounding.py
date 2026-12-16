"""Whether a claim comes from what was read (M43 S3, docs/m43.md §3 and §7).

A goal is reached only when Guard says so. Each sentence of the claim must be covered by the sources: its content
words (Latin words of three letters or more, not common ones; Chinese and Japanese as character pairs) must mostly
appear there. A sentence that says what is *missing* ("the notes do not say …") is not a claim about the world and
is not checked. Plain token overlap, no model: it cannot be talked round, and it errs on the side of "not shown".
"""

from __future__ import annotations

import re

COVER = 0.5  # a sentence is supported when at least half of its content tokens are in the sources
STOP = set("""the and for that this with from are was were has have had not but its their they them which what when
where who how why into than then also more most such some any all can could would should will may might been being
about over under between because these those there here only very much many each other just like does did done
notes note reading read texts text according provided above shows show""".split())
CJK = re.compile(r"[぀-ヿ㐀-鿿]")
ABSENCE = re.compile(r"(do(?:es)? not|did not|n't|lack|missing|no (?:information|mention)|not (?:say|mention|explain)"
                     r"|沒有|未(?:提|說|涉|解釋)|缺乏|缺少|並未|無法)", re.I)
SPLIT = re.compile(r"(?<=[.!?。！？；;])\s*|\n+")
CJK_STOP = set("我們他們的了是在和與及並也就都而且但這那其一個此能可以")


def _hant(texts: list[str]) -> list[str]:
    """One script for both sides: the 9B sometimes writes Simplified, her notes are kept in Traditional.
    One call for all the texts (the converter is a separate small program)."""
    if not any(CJK.search(t) for t in texts):
        return texts
    try:
        from ..library.hant import to_hant
        out = to_hant(list(texts))
        return out if isinstance(out, list) and len(out) == len(texts) else texts
    except Exception:  # noqa: BLE001 - without the converter, compare as written
        return texts


def tokens(text: str) -> set[str]:
    out = {w for w in re.findall(r"[a-z][a-z'-]{2,}", text.lower()) if w not in STOP}
    for run in re.findall(r"[぀-ヿ㐀-鿿]+", text):
        chars = [c for c in run if c not in CJK_STOP] if len(run) > 2 else list(run)
        out.update(a + b for a, b in zip(chars, chars[1:]))
    return out


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SPLIT.split(text or "") if len(tokens(s)) >= 2]


def grounded(claim: str, sources: list[str]) -> dict:
    """{ok, checked, unsupported: [sentence, …]}: ok when every claim sentence is supported."""
    claim, *sources = _hant([claim or "", *sources])
    have = set().union(*(tokens(s) for s in sources)) if sources else set()
    checked, unsupported = 0, []
    for sentence in sentences(claim):
        if ABSENCE.search(sentence):
            continue
        need = tokens(sentence)
        checked += 1
        if len(need & have) / len(need) < COVER:
            unsupported.append(sentence[:200])
    return {"ok": checked > 0 and not unsupported, "checked": checked, "unsupported": unsupported}
