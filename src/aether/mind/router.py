"""The cognitive router (M11): small modules decide how much of the LLM a request needs.

For each request the intent module (a softmax over hashed features) gives a
distribution over intents. The router then picks, MoE-style, the cheapest
path that can serve it:

1. a reflex expert (no LLM at all) when one is confident and can parse it;
2. otherwise the LLM, with a bandwidth plan: only the tool group(s) of the
   likely intent, how many memories to recall, and how many tool rounds.
   The LLM can always widen the plan by calling ``Mind__MoreTools``;
3. low confidence: the LLM with every tool (the M10 behaviour).

The router learns from what the LLM does: when the LLM ran with every tool
(or had to widen), the groups of the tools it used become a training label.
So requests the router got wrong once become cheap later.
"""

from __future__ import annotations

import random
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path

from . import nn
from .corpus import SEED
from .experts import EXPERTS, Expert

# intent -> capability prefixes offered to the LLM (None: everything)
GROUPS: dict[str, tuple[str, ...] | None] = {
    "chat": (),
    "time": (),
    "recall": ("Memory.Search", "Memory.Timeline", "Library."),
    "remember": ("Memory.",),
    "files": ("FileSystem.", "Perception."),
    "screen": ("Body.", "Eye.", "Screen."),
    "web": ("Network.", "Memory.Store", "Library."),
    "system": ("Habitat.", "VM.", "Tasks.", "Network.Status", "Perception.Stats"),
    "reason": None,
}
RETRIEVE = {"chat": 2, "recall": 8, "remember": 3, "reason": 5}
ROUNDS = {"chat": 1, "recall": 2, "remember": 3, "time": 1}


def group_of(capability: str) -> str | None:
    """The intent whose group holds ``capability`` (the most specific prefix wins)."""
    best, length = None, -1
    for intent, prefixes in GROUPS.items():
        for prefix in prefixes or ():
            if capability.startswith(prefix) and len(prefix) > length:
                best, length = intent, len(prefix)
    return best


@dataclass
class Route:
    intent: str
    confidence: float
    probs: dict[str, float]
    tools: tuple[str, ...] | None          # capability prefixes; None = all
    retrieve: int
    max_rounds: int | None
    expert: dict | None = None
    took_ms: float = 0.0
    value: float | None = None        # M13: predicted reward of the chosen path
    escalated: str = ""               # M13: the path the value model talked the router out of

    def as_dict(self) -> dict:
        return {"intent": self.intent, "confidence": round(self.confidence, 3),
                "probs": {k: round(v, 3) for k, v in sorted(self.probs.items(), key=lambda kv: -kv[1])[:4]},
                "tools": list(self.tools) if self.tools is not None else None, "retrieve": self.retrieve,
                "max_rounds": self.max_rounds, "expert": self.expert, "took_ms": round(self.took_ms, 2),
                "value": None if self.value is None else round(self.value, 3), "escalated": self.escalated}


@dataclass
class Stats:
    routed: int = 0
    by_path: Counter = field(default_factory=Counter)      # expert / focused / full
    by_intent: Counter = field(default_factory=Counter)
    widened: int = 0
    learned: int = 0
    escalated: int = 0
    expert_failures: int = 0
    recent: deque = field(default_factory=lambda: deque(maxlen=20))

    def as_dict(self) -> dict:
        llm_free = self.by_path["expert"]
        return {"routed": self.routed, "by_path": dict(self.by_path), "by_intent": dict(self.by_intent),
                "llm_free_share": round(llm_free / self.routed, 3) if self.routed else 0.0,
                "widened": self.widened, "learned": self.learned, "expert_failures": self.expert_failures,
                "escalated": self.escalated,
                "recent": list(self.recent)}


class Router:

    def __init__(self, path: Path | None = None, *, confidence: float = 0.45, expert_confidence: float = 0.5,
                 experts: dict[str, Expert] | None = None, value=None, value_margin: float = 0.15,
                 value_experience: int = 8, explore: float = 0.1, seed: int = 0):
        """``value``: an M13 ``ValueModel``; a path it expects to go badly is escalated."""
        self.path = path
        self.value = value
        self.value_margin = value_margin
        self.explore = explore
        self._rng = random.Random(seed)
        self.value_experience = value_experience
        self.confidence = confidence
        self.expert_confidence = expert_confidence
        self.explicit_floor = 0.1  # M26: an explicit command needs only some support from the intent module
        self.experts = experts if experts is not None else EXPERTS
        self.stats = Stats()
        self._lock = threading.Lock()
        self.model = self._load_or_train()
        self._dirty = 0

    # ------------------------------------------------------------------
    # The intent module
    # ------------------------------------------------------------------

    @staticmethod
    def seed_signature() -> str:
        import hashlib
        return hashlib.sha1(repr(sorted((k, tuple(v)) for k, v in SEED.items())).encode()).hexdigest()[:12]

    def _load_or_train(self) -> nn.Softmax:
        if self.path is not None and self.path.exists():
            try:
                module, data = nn.load(self.path)
                if data.get("seed") == self.seed_signature():
                    return module
            except (OSError, ValueError, KeyError):
                pass
        module = nn.Softmax(list(SEED))
        module.fit([(nn.features(text), intent) for intent, texts in SEED.items() for text in texts], epochs=40)
        self._save(module)
        return module

    def _save(self, module: nn.Softmax | None = None) -> None:
        if self.path is not None:
            nn.save(module or self.model, self.path, seed=self.seed_signature())

    def flush(self) -> None:
        with self._lock:
            if self._dirty:
                self._save()
                self._dirty = 0

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    def classify(self, text: str) -> dict[str, float]:
        with self._lock:
            return self.model.predict(nn.features(text))

    def route(self, text: str) -> Route:
        started = time.perf_counter()
        probs = self.classify(text)
        intent, confidence = max(probs.items(), key=lambda kv: kv[1])
        route = None
        if confidence >= self.expert_confidence:
            for expert in self.experts.values():
                if expert.intent == intent and confidence >= expert.min_confidence:
                    plan = expert.plan(text)
                    if plan is not None:
                        route = Route(intent, confidence, probs, (), 0, 0, plan.as_dict())
                        path = "expert"
                        break
        if route is None:  # M26: an explicit command is taken even when the intent module is unsure
            for expert in self.experts.values():
                if expert.explicit and probs.get(expert.intent, 0.0) >= self.explicit_floor:
                    plan = expert.plan(text)
                    if plan is not None:
                        route = Route(expert.intent, confidence, probs, (), 0, 0, plan.as_dict())
                        path = "expert"
                        break
        if route is None and confidence >= self.confidence and GROUPS.get(intent) is not None:
            tools = GROUPS[intent]
            # a close runner-up's tools come along (cheap insurance against a near miss)
            second, p2 = sorted(probs.items(), key=lambda kv: -kv[1])[1]
            if p2 >= 0.5 * confidence and GROUPS.get(second):
                tools = tuple(dict.fromkeys(tools + GROUPS[second]))
            elif p2 >= 0.5 * confidence and GROUPS.get(second, ()) is None:
                tools = None
            route = Route(intent, confidence, probs, tools, RETRIEVE.get(intent, 3), ROUNDS.get(intent))
            path = "focused" if tools is not None else "full"
        if route is None:
            route = Route(intent, confidence, probs, None, RETRIEVE["reason"], None)
            path = "full"
        route, path = self._consult_value(text, route, path)
        route.took_ms = (time.perf_counter() - started) * 1000
        with self._lock:
            self.stats.routed += 1
            self.stats.by_path[path] += 1
            self.stats.by_intent[intent] += 1
            self.stats.recent.append({"text": text[:60], "intent": intent, "confidence": round(confidence, 2),
                                      "path": path})
        return route

    def _consult_value(self, text: str, route: Route, path: str) -> tuple[Route, str]:
        """M13: of the chosen path and the richer ones (expert -> focused -> full), take the cheapest
        whose expected reward is within ``value_margin`` of the best. Untried paths get the benefit
        of the doubt, so a path that disappoints is left, and a cheap path that does well is kept."""
        if self.value is None or self.value.experience < self.value_experience:
            return route, path
        from .learning import path_of
        chain = [(route, path)]
        tools = GROUPS.get(route.intent)
        if path == "expert" and tools is not None:
            chain.append((Route(route.intent, route.confidence, route.probs, tools, RETRIEVE.get(route.intent, 3),
                                ROUNDS.get(route.intent)), "focused"))
        if path != "full":
            chain.append((Route(route.intent, route.confidence, route.probs, None, RETRIEVE["reason"], None), "full"))
        for candidate, _ in chain:
            candidate.value = self.value.hopeful(text, path_of(candidate.as_dict()))
        best = max(candidate.value for candidate, _ in chain)
        chosen, chosen_path = next((c, p) for c, p in chain if c.value >= best - self.value_margin)
        cheapest = chain[0][0]
        if chosen is not cheapest and cheapest.value > -0.3 and self._rng.random() < self.explore:
            # explore: a cheap path that is not known to be bad gets another chance now and then,
            # so one unlucky outcome does not retire it for good
            chosen, chosen_path = chain[0]
        if chosen is not route:
            chosen.escalated = path_of(route.as_dict())
            with self._lock:
                self.stats.escalated += 1
        return chosen, chosen_path

    # ------------------------------------------------------------------
    # Learning from the LLM
    # ------------------------------------------------------------------

    def observe(self, text: str, route: dict, used: list[str], widened: bool = False,
                expert_failed: bool = False) -> str | None:
        """Learn from one handled request; returns the label learned, if any.

        ``used``: the capabilities the LLM called. A label is learned only
        when the plan did not constrain the LLM (full tools, or widened), so
        the LLM's own choice is the teacher.
        """
        with self._lock:
            if widened:
                self.stats.widened += 1
            if expert_failed:
                self.stats.expert_failures += 1
            if route.get("expert") or not (route.get("tools") is None or widened):
                return None
            groups = [g for g in (group_of(c) for c in used if not c.startswith("Mind.")) if g]
            distinct = list(dict.fromkeys(groups))
            if not used:
                label = "chat"
            elif len(distinct) == 1:
                label = distinct[0]
            else:
                label = "reason"
            self.model.update(nn.features(text), label, weight=0.5)
            self.stats.learned += 1
            self._dirty += 1
            if self._dirty >= 10:
                self._save()
                self._dirty = 0
            return label
