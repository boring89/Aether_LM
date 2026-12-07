"""Cognitive learning (M13): reward, prediction error, trained modules.

Aether improves from experience by changing small modules, not by growing
its prompt:

- ``FeedbackDetector``: a softmax module that reads the user's next message
  for praise or correction (Chinese and English), giving a reward in −1..1;
- ``ValueModel``: an MLP that predicts the reward of handling a request a
  given way (expert / focused tools / everything). Before acting, the router
  asks it; a path whose predicted reward is poor is escalated to a richer one.
  After the outcome, the *prediction error* (reward − prediction) trains it
  and is published as surprise;
- ``SalienceModel``: an MLP that learns how much a memory matters from what
  is later recalled (positive) and what fades unused (negative). It replaces
  the hand-written salience rule as it gains experience.

All three are pure Python (``nn.py``), learn online and persist as JSON.
"""

from __future__ import annotations

import json
import math
import re
import threading
import zlib
from collections import Counter
from pathlib import Path

from . import nn

FEEDBACK_SEED: dict[str, list[str]] = {
    "positive": [
        "thanks", "thank you", "great, thanks", "perfect", "that's right", "exactly", "nice work", "good job",
        "awesome", "that helps", "correct", "yes that's it", "love it", "works now", "well done",
        "謝謝", "感謝", "太好了", "對", "沒錯", "就是這樣", "很好", "做得好", "完美", "正確", "有幫助", "可以了",
        "讚", "好棒", "成功了",
    ],
    "negative": [
        "no, that's wrong", "wrong", "that's not what I asked", "not what I meant", "you misunderstood",
        "that's incorrect", "no", "nope", "that didn't work", "it's broken", "I wanted a summary, not the whole file",
        "too long", "stop", "useless", "try again",
        "不對", "錯了", "不是這樣", "我不是要這個", "你誤會了", "不正確", "沒有用", "失敗了", "重來", "太長了",
        "我要的是摘要", "不是", "看不懂", "你弄錯了",
    ],
    "neutral": [
        "ok", "now list the files", "what time is it", "open notes.txt", "tell me about whales", "and the next one?",
        "remember that I like jazz", "how about tomorrow", "next", "what else",
        "好", "那下一個呢", "現在幾點", "打開 notes.txt", "講一下鯨魚", "再來", "記住我喜歡爵士樂", "明天呢",
    ],
}
REWARD = {"positive": 1.0, "negative": -1.0, "neutral": 0.0}


class FeedbackDetector:
    """Is the user's message praise, correction, or just the next request?"""

    def __init__(self, threshold: float = 0.6):
        self.threshold = threshold
        self.model = nn.Softmax(list(FEEDBACK_SEED))
        self.model.fit([(nn.features(t), label) for label, texts in FEEDBACK_SEED.items() for t in texts],
                       epochs=40)

    def classify(self, text: str) -> tuple[str, float]:
        if len(text) > 120:  # a long message is a new request, whatever its first words
            return "neutral", 1.0
        probs = self.model.predict(nn.features(text))
        label, p = max(probs.items(), key=lambda kv: kv[1])
        return (label, p) if p >= self.threshold else ("neutral", p)

    def reward(self, text: str) -> float:
        label, _ = self.classify(text)
        return REWARD[label]


def path_of(route: dict) -> str:
    """How a route handled a request: expert:<name>, focused:<intent>, or full."""
    if route.get("expert"):
        return f"expert:{route['expert']['expert']}"
    if route.get("tools") is not None:
        return f"focused:{route.get('intent')}"
    return "full"


class ValueModel:
    """Predicted reward of handling ``text`` by ``path`` (−1..1), learned from outcomes.

    One small linear head per path, over the request's features: what is
    learned about one way of handling a request does not leak into the
    others, while each head generalises across similar requests."""

    def __init__(self, path: Path | None = None, lr: float = 0.15):
        self.path = path
        self.lr = lr
        self._lock = threading.Lock()
        self.heads: dict[str, nn.Linear] = {}
        self.tried: Counter = Counter()
        if path is not None and path.exists():
            try:
                data = json.loads(path.read_text())
                self.heads = {name: nn.Linear.from_dict(head) for name, head in data.get("heads", {}).items()}
                self.tried = Counter(data.get("tried", {}))
            except (OSError, ValueError, KeyError):
                self.heads, self.tried = {}, Counter()
        self.surprise_sum = 0.0
        self.outcomes = 0

    @property
    def experience(self) -> int:
        return sum(head.updates for head in self.heads.values())

    def _head(self, path: str) -> nn.Linear:
        head = self.heads.get(path)
        if head is None:
            head = self.heads[path] = nn.Linear(outputs=1, lr=self.lr)
        return head

    def predict(self, text: str, path: str) -> float:
        with self._lock:
            head = self.heads.get(path)
            if head is None:
                return 0.0
            return max(-1.0, min(1.0, head.predict(nn.features(text))[0]))

    def hopeful(self, text: str, path: str, prior: float = 1.0, trials: int = 3) -> float:
        """The prediction, but a path tried fewer than ``trials`` times is assumed to go well
        (optimism in the face of uncertainty: the cheapest untried path gets tried first)."""
        predicted = self.predict(text, path)
        return predicted if self.tried[path] >= trials else max(predicted, prior)

    def learn(self, text: str, path: str, reward: float) -> float:
        """Train on one outcome; returns the prediction error (reward − predicted)."""
        x = nn.features(text)
        with self._lock:
            head = self._head(path)
            predicted = max(-1.0, min(1.0, head.predict(x)[0]))
            # early outcomes count more (like a running mean), later ones gently: a single noisy
            # outcome must not flip a path that has a history
            head.update(x, [reward], weight=1 + 2 / (1 + self.tried[path]))
            self.outcomes += 1
            self.tried[path] += 1
            error = reward - predicted
            self.surprise_sum += abs(error)
            return error

    def save(self) -> None:
        if self.path is not None:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"heads": {k: h.to_dict() for k, h in self.heads.items()},
                                           "tried": dict(self.tried)}))
                tmp.replace(self.path)


class SalienceModel:
    """How much a memory will matter, learned from recall (1) and fading (0)."""

    def __init__(self, path: Path | None = None, min_experience: int = 20):
        self.path = path
        self.min_experience = min_experience
        self._lock = threading.Lock()
        self.net = None
        if path is not None and path.exists():
            try:
                self.net, _ = nn.load(path)
            except (OSError, ValueError, KeyError):
                self.net = None
        if self.net is None:
            self.net = nn.MLP(outputs=1, hidden=8, lr=0.05, seed=29)
        self._dirty = 0
        self._mean, self._var = 0.5, 0.01  # running statistics of its own predictions

    @property
    def experience(self) -> int:
        return self.net.updates

    def predict(self, text: str) -> float | None:
        """0..1, or None until the model has seen enough outcomes to be trusted."""
        if self.net.updates < self.min_experience:
            return None
        with self._lock:
            value = self.net.predict(nn.features(_strip(text)))[0]
        return 1 / (1 + math.exp(-4 * (value - 0.5)))

    def learn(self, text: str, target: float, weight: float = 1.0) -> None:
        with self._lock:
            self.net.update(nn.features(_strip(text)), [target], weight)
            self._dirty += 1
            if self._dirty >= 20:
                self._save_locked()

    def blend(self, text: str, rule: float, gain: float = 0.15) -> float:
        """The rule's guess, moved up or down by how this memory compares with the module's usual
        prediction (a z-score): recall is rarer than fading, so absolute outputs run low, but the
        ranking they give is what experience teaches."""
        learned = self.predict(text)
        if learned is None:
            return rule
        self._mean += 0.05 * (learned - self._mean)
        self._var += 0.05 * ((learned - self._mean) ** 2 - self._var)
        z = (learned - self._mean) / math.sqrt(max(self._var, 1e-4))
        trust = min(1.0, self.net.updates / 100)
        return round(min(0.9, max(0.1, rule + trust * gain * max(-2.0, min(2.0, z)))), 3)

    def save(self) -> None:
        with self._lock:
            self._save_locked()

    def _save_locked(self) -> None:
        if self.path is not None:
            nn.save(self.net, self.path)
        self._dirty = 0


_SPEAKERS = re.compile(r"^User:\s*|\s*→\s*Aether:.*$", re.DOTALL)


def _strip(text: str) -> str:
    """Episodes: learn from what the user said, not from Aether's reply."""
    return _SPEAKERS.sub("", text) if text.startswith("User:") else text
