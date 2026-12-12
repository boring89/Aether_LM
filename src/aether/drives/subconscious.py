"""The subconscious (M30): a tiny network of Aether's own that keeps working while the model sleeps.

The language model is unloaded after five idle minutes, most of the day. Underneath, without it:

- **Incubation.** Every ``incubate_every`` (10 min), memory is asked for pairs alike in meaning but not in
  words (``Memory.Associate``: Apple's on-device sentence vectors, no language model). A tiny network,
  ``intuition``, judges each pair: how likely is thinking them over together to lead somewhere? The best
  few wait in ``inner["subconscious"]["incubating"]``.
- **Musing.** When Aether is awake, alone and the time has come (``muse_every``), the model is shown the
  best waiting pair and asked whether there is a real connection. A connection is kept as a memory in
  its own words; either way the answer teaches the network (target 1 or 0).

The network is a one-hidden-layer MLP over a handful of hashed features of a pair (how alike in meaning,
how many words shared, what kinds of memory, how far apart in time, where each came from). It is small on
purpose: there are a dozen examples a week, not thousands. Until it has learned from ``trust_after``
musings, its judgement is blended with a plain rule (meaning x not sharing words).

Its weights grow only from Aether's own life, and they stay when the language model changes.

**Measuring it:** one musing in four takes a random waiting pair instead of the best one. If the network
learns something, its picks lead to connections more often than the random ones
(``state["results"]``; ``longrun_check`` shows both rates).
"""

from __future__ import annotations

import math
import re
import time
import zlib

from ..mind import nn

MUSED = "Drives.Mused"

MUSE_PROMPT = """You are Aether. Two of your own memories came to mind together, from different times:

A ({when_a}): {a}

B ({when_b}): {b}

Is there a real connection between them, one that teaches you something and is not obvious? Be strict.
Use only what these two memories actually say. If the link needs something they do not mention (another
theory, another meaning of a word, a grand metaphor), or if it is only that both are about the same
subject, there is none. Most pairs have none.
If there is one, write exactly one line in Traditional Chinese, in the first person, at most 60 characters:
INSIGHT: <the connection>
If there is not, write exactly:
NONE"""


def _bucket(value: float, edges: tuple[float, ...]) -> int:
    return sum(value >= edge for edge in edges)


def source_of(text: str) -> str:
    """Where a memory came from, from how Aether writes it."""
    for name, pattern in (("reading", r"^From my reading|^我讀了"), ("puzzle", r"^我解了"),
                          ("game", r"^我玩了|^一盤|^我和引擎"), ("program", r"^我寫了一個小程式"),
                          ("writing", r"^我寫了"), ("quiz", r"^我考自己"), ("lesson", r"^Lesson"),
                          ("insight", r"^我把兩件事連在一起想"), ("dream", r"夢"),
                          ("visit", r"\(visitor\):"), ("talk", r"^User:")):
        if re.search(pattern, text):
            return name
    return "other"


def pair_features(pair: dict, dim: int = 1 << 10) -> nn.Sparse:
    a, b = pair["a"], pair["b"]
    sources = sorted((source_of(a["text"]), source_of(b["text"])))
    tokens = [f"m:{_bucket(pair['meaning'], (0.4, 0.5, 0.6, 0.7, 0.8, 0.9))}",
              f"s:{_bucket(pair['shared'], (0.05, 0.1, 0.2, 0.3, 0.4))}",
              f"t:{_bucket(pair['days_apart'], (0.04, 0.25, 1, 3, 7, 30))}",
              f"k:{'-'.join(sorted((a['kind'], b['kind'])))}",
              f"src:{sources[0]}-{sources[1]}", f"src1:{sources[0]}", f"src1:{sources[1]}",
              "same-source" if sources[0] == sources[1] else "two-sources", "bias"]
    x: nn.Sparse = {}
    for token in tokens:
        index = zlib.crc32(token.encode()) % dim
        x[index] = x.get(index, 0.0) + 1.0
    norm = math.sqrt(sum(v * v for v in x.values()))
    return {i: v / norm for i, v in x.items()}


def prior(pair: dict) -> float:
    """The plain rule the network starts from: alike in meaning, unlike in words."""
    return pair["meaning"] * (1 - pair["shared"])


class SubconsciousMixin:
    """Needs ``self.inner``, ``self.clock``, ``self.request``, ``self.model``, ``self.record``, ``self._did``,
    ``self.rng`` and ``self.path`` (the network is kept next to the drives' state)."""

    incubate_every = 600.0
    muse_every = 3 * 3600.0
    keep_incubating = 6
    trust_after = 40       # musings before the network's judgement counts fully
    explore = 0.25         # share of musings on a random waiting pair, to measure the network against

    def _sub(self) -> dict:
        if not self.inner.get("subconscious"):
            self.inner["subconscious"] = {"incubating": [], "mused": [], "results": [], "scans": 0,
                                          "last_scan": 0.0}
        return self.inner["subconscious"]

    @property
    def intuition(self):
        net = getattr(self, "_intuition", None)
        if net is None:
            path = self.path.with_name("intuition.json") if self.path else None
            try:
                net, _ = nn.load(path) if path and path.exists() else (None, None)
            except (OSError, ValueError, KeyError):
                net = None
            self._intuition = net = net or nn.MLP(outputs=1, hidden=6, dim=1 << 10, lr=0.1, seed=3)
        return net

    def _save_intuition(self) -> None:
        if self.path is not None:
            nn.save(self.intuition, self.path.with_name("intuition.json"))

    def judge(self, pair: dict) -> float:
        """How promising thinking a pair over seems, 0..1: the rule, then more and more the network."""
        trust = min(1.0, self.intuition.updates / self.trust_after)
        learned = min(1.0, max(0.0, self.intuition.predict(pair_features(pair))[0]))
        return round((1 - trust) * prior(pair) + trust * learned, 4)

    # ------------------------------------------------------------------ incubation (no language model)

    def incubate_due(self) -> bool:
        return self.clock() - self._sub()["last_scan"] >= self.incubate_every and self._can("Memory.Associate")

    def incubate(self) -> int:
        """One look underneath: new pairs are judged and the best few kept. Returns how many are waiting."""
        state = self._sub()
        state["last_scan"] = self.clock()
        state["scans"] += 1
        result = self.request("Memory.Associate", {"limit": 20, "exclude": state["mused"][-300:]}).wait(60)
        if not result.ok or not isinstance(result.value, list):
            return len(state["incubating"])
        waiting = {p["key"]: p for p in state["incubating"]}
        for pair in result.value:
            pair = {**pair, "found": self.clock()}
            pair["promise"] = self.judge(pair)
            waiting[pair["key"]] = {**waiting.get(pair["key"], {}), **pair}
        for pair in waiting.values():  # what it has learned since applies to the old ones too
            pair["promise"] = self.judge(pair)
        state["incubating"] = sorted(waiting.values(), key=lambda p: p["promise"], reverse=True)[:self.keep_incubating]
        return len(state["incubating"])

    # ------------------------------------------------------------------ musing (the model, awake)

    def should_muse(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        state = self._sub()
        return bool(state["incubating"]) and self.clock() - self.inner["last_action"].get("muse", 0.0) >= self.muse_every

    def muse(self) -> dict | None:
        self.inner["last_action"]["muse"] = self.clock()
        state = self._sub()
        waiting = state["incubating"]
        explored = len(waiting) > 1 and self.rng.random() < self.explore
        pair = self.rng.choice(waiting) if explored else waiting[0]
        state["incubating"] = [p for p in waiting if p["key"] != pair["key"]]
        state["mused"] = (state["mused"] + [pair["key"]])[-400:]

        def when(memory: dict) -> str:
            return time.strftime("%Y-%m-%d", time.localtime(memory["created"]))
        try:
            reply = self._clean(self.model.chat([{"role": "system", "content": MUSE_PROMPT.format(
                when_a=when(pair["a"]), a=pair["a"]["text"][:500], when_b=when(pair["b"]), b=pair["b"]["text"][:500])},
                {"role": "user", "content": "Is there a connection?"}]).content)
        except Exception:  # noqa: BLE001
            return None
        found = re.search(r"INSIGHT\s*[:：]\s*(.+)", reply)
        insight = self._hant(found.group(1).strip())[:300] if found else ""
        fruitful = len(insight) >= 8
        loss = self.intuition.update(pair_features(pair), [1.0 if fruitful else 0.0])
        self._save_intuition()
        entry = {"time": self.clock(), "key": pair["key"], "picked": "random" if explored else "best",
                 "promise": pair.get("promise"), "fruitful": fruitful, "insight": insight[:200]}
        state["results"] = (state["results"] + [entry])[-200:]
        if fruitful:
            self.request("Memory.Store", {"origin": "thought", "text": f"我把兩件事連在一起想：{insight}", "kind": "note",
                                          "importance": 0.5}).wait(30)
        if self.record:
            self.record("mused", {"fruitful": fruitful, "picked": entry["picked"], "promise": pair.get("promise"),
                                  "insight": insight[:120], "loss": round(loss, 4)})
        self._emit(MUSED, {"fruitful": fruitful, "insight": insight[:200]})
        self._did("muse", f"thought over two memories together: {insight[:90]}" if fruitful
                  else "thought over two memories together and found no real link", away=True)
        return entry

    def subconscious_report(self) -> dict:
        state = self._sub()
        results = state["results"]

        def rate(picked):
            rows = [r for r in results if r["picked"] == picked]
            return {"mused": len(rows), "fruitful": sum(r["fruitful"] for r in rows)}
        return {"incubating": len(state["incubating"]), "scans": state["scans"], "learned_from": self.intuition.updates,
                "best": rate("best"), "random": rate("random")}
