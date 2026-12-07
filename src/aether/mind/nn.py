"""Small neural modules in pure Python (M11).

No numpy: inputs are sparse hashed features (a few dozen non-zero entries),
so a dense matrix library would buy little. Two module types:

- ``Softmax``: one linear layer + softmax (multinomial logistic regression),
  trained by SGD; the workhorse for classification.
- ``Linear``: one linear unit for regression; M13's value heads, where a
  single (possibly noisy) outcome must move the estimate only in proportion;
- ``MLP``: one hidden tanh layer over sparse input, for predictors that
  need a non-linear boundary (M13's salience module).

Both learn online (``update`` takes one example) and serialise to plain
JSON, so a module survives restarts and can be inspected.
"""

from __future__ import annotations

import json
import math
import random
import re
import zlib
from pathlib import Path

_WORD = re.compile(r"[a-z]+|\d+")
_CJK = re.compile(r"[㐀-鿿豈-﫿]+")

Sparse = dict[int, float]


def features(text: str, dim: int = 1 << 14) -> Sparse:
    """Hashed bag of words, word bigrams and CJK character uni/bigrams, L2-normalised."""

    lowered = text.lower()
    words = _WORD.findall(lowered)
    tokens = [f"w:{w}" for w in words]
    tokens += [f"b:{a}_{b}" for a, b in zip(words, words[1:])]
    for run in _CJK.findall(text):
        tokens += [f"c:{c}" for c in run]
        tokens += [f"cb:{run[i:i + 2]}" for i in range(len(run) - 1)]
    if "?" in text or "？" in text or "嗎" in text:
        tokens.append("p:question")
    if re.search(r"\b[\w-]+\.[a-z0-9]{1,5}\b", lowered):
        tokens.append("p:filename")
    if "http://" in lowered or "https://" in lowered or "www." in lowered:
        tokens.append("p:url")
    vector: Sparse = {}
    for token in tokens:
        index = zlib.crc32(token.encode()) % dim
        vector[index] = vector.get(index, 0.0) + 1.0
    norm = math.sqrt(sum(v * v for v in vector.values())) or 1.0
    return {i: v / norm for i, v in vector.items()}


def softmax(scores: list[float]) -> list[float]:
    top = max(scores)
    exps = [math.exp(s - top) for s in scores]
    total = sum(exps)
    return [e / total for e in exps]


class Softmax:
    """Multinomial logistic regression over sparse input."""

    kind = "softmax"

    def __init__(self, labels: list[str], dim: int = 1 << 14, lr: float = 0.5, l2: float = 1e-5):
        self.labels = list(labels)
        self.dim, self.lr, self.l2 = dim, lr, l2
        self.weights: list[dict[int, float]] = [{} for _ in self.labels]
        self.bias = [0.0] * len(self.labels)
        self.updates = 0

    def scores(self, x: Sparse) -> list[float]:
        return [b + sum(w.get(i, 0.0) * v for i, v in x.items()) for w, b in zip(self.weights, self.bias)]

    def predict(self, x: Sparse) -> dict[str, float]:
        return dict(zip(self.labels, softmax(self.scores(x))))

    def update(self, x: Sparse, label: str, weight: float = 1.0) -> float:
        """One SGD step; returns the loss before the step."""
        if label not in self.labels:
            self.labels.append(label)
            self.weights.append({})
            self.bias.append(0.0)
        probs = softmax(self.scores(x))
        target = self.labels.index(label)
        step = self.lr * weight
        for k, p in enumerate(probs):
            grad = p - (1.0 if k == target else 0.0)
            if abs(grad) < 1e-6:
                continue
            w = self.weights[k]
            for i, v in x.items():
                value = w.get(i, 0.0)
                w[i] = value - step * (grad * v + self.l2 * value)
            self.bias[k] -= step * grad * 0.1
        self.updates += 1
        return -math.log(max(probs[target], 1e-12))

    def fit(self, examples: list[tuple[Sparse, str]], epochs: int = 30, seed: int = 0) -> float:
        rng = random.Random(seed)
        data = list(examples)
        loss = 0.0
        for epoch in range(epochs):
            rng.shuffle(data)
            loss = sum(self.update(x, y) for x, y in data) / max(1, len(data))
        return loss

    def to_dict(self) -> dict:
        return {"kind": self.kind, "labels": self.labels, "dim": self.dim, "lr": self.lr, "l2": self.l2,
                "bias": self.bias, "updates": self.updates,
                "weights": [{str(i): round(v, 6) for i, v in w.items() if abs(v) > 1e-6} for w in self.weights]}

    @classmethod
    def from_dict(cls, data: dict) -> Softmax:
        module = cls(data["labels"], data["dim"], data["lr"], data["l2"])
        module.bias = list(data["bias"])
        module.updates = data.get("updates", 0)
        module.weights = [{int(i): v for i, v in w.items()} for w in data["weights"]]
        return module


class Linear:
    """One linear unit over sparse input (regression, squared loss): stable, proportional updates."""

    kind = "linear"

    def __init__(self, outputs: int = 1, dim: int = 1 << 14, lr: float = 0.1, l2: float = 1e-4):
        self.outputs, self.dim, self.lr, self.l2 = outputs, dim, lr, l2
        self.weights: list[dict[int, float]] = [{} for _ in range(outputs)]
        self.bias = [0.0] * outputs
        self.updates = 0

    def predict(self, x: Sparse) -> list[float]:
        return [b + sum(w.get(i, 0.0) * v for i, v in x.items()) for w, b in zip(self.weights, self.bias)]

    def update(self, x: Sparse, target: list[float], weight: float = 1.0) -> float:
        out = self.predict(x)
        errors = [o - t for o, t in zip(out, target)]
        step = self.lr * weight
        for k, err in enumerate(errors):
            w = self.weights[k]
            for i, v in x.items():
                value = w.get(i, 0.0)
                w[i] = value - step * (err * v + self.l2 * value)
            self.bias[k] -= step * err
        self.updates += 1
        return sum(e * e for e in errors) / len(errors)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "outputs": self.outputs, "dim": self.dim, "lr": self.lr, "l2": self.l2,
                "bias": self.bias, "updates": self.updates,
                "weights": [{str(i): round(v, 6) for i, v in w.items() if abs(v) > 1e-6} for w in self.weights]}

    @classmethod
    def from_dict(cls, data: dict) -> Linear:
        module = cls(data["outputs"], data["dim"], data["lr"], data.get("l2", 1e-4))
        module.bias, module.updates = list(data["bias"]), data.get("updates", 0)
        module.weights = [{int(i): v for i, v in w.items()} for w in data["weights"]]
        return module


class MLP:
    """Sparse input -> tanh hidden layer -> linear outputs (regression, squared loss)."""

    kind = "mlp"

    def __init__(self, outputs: int = 1, hidden: int = 16, dim: int = 1 << 14, lr: float = 0.05, seed: int = 0):
        rng = random.Random(seed)
        self.outputs, self.hidden, self.dim, self.lr = outputs, hidden, dim, lr
        self.seed = seed
        self._rng = rng
        self.w1: dict[int, list[float]] = {}           # input index -> hidden weights (lazily initialised)
        self.b1 = [0.0] * hidden
        self.w2 = [[rng.gauss(0, 0.3) for _ in range(hidden)] for _ in range(outputs)]
        self.b2 = [0.0] * outputs
        self.updates = 0

    def _row(self, i: int) -> list[float]:
        row = self.w1.get(i)
        if row is None:
            rng = random.Random(self.seed * 7919 + i)
            row = self.w1[i] = [rng.gauss(0, 0.3) for _ in range(self.hidden)]
        return row

    def _hidden(self, x: Sparse) -> list[float]:
        pre = list(self.b1)
        for i, v in x.items():
            row = self.w1.get(i)
            if row is not None:
                for h in range(self.hidden):
                    pre[h] += row[h] * v
        return [math.tanh(p) for p in pre]

    def predict(self, x: Sparse) -> list[float]:
        hidden = self._hidden(x)
        return [b + sum(w * h for w, h in zip(ws, hidden)) for ws, b in zip(self.w2, self.b2)]

    def update(self, x: Sparse, target: list[float], weight: float = 1.0) -> float:
        for i in x:
            self._row(i)
        hidden = self._hidden(x)
        out = [b + sum(w * h for w, h in zip(ws, hidden)) for ws, b in zip(self.w2, self.b2)]
        errors = [o - t for o, t in zip(out, target)]
        step = self.lr * weight
        grad_hidden = [0.0] * self.hidden
        for k, err in enumerate(errors):
            for h in range(self.hidden):
                grad_hidden[h] += err * self.w2[k][h]
                self.w2[k][h] -= step * err * hidden[h]
            self.b2[k] -= step * err
        for h in range(self.hidden):
            grad_hidden[h] *= 1 - hidden[h] ** 2
        for i, v in x.items():
            row = self.w1[i]
            for h in range(self.hidden):
                row[h] -= step * grad_hidden[h] * v
        for h in range(self.hidden):
            self.b1[h] -= step * grad_hidden[h]
        self.updates += 1
        return sum(e * e for e in errors) / len(errors)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "outputs": self.outputs, "hidden": self.hidden, "dim": self.dim, "lr": self.lr,
                "seed": self.seed, "b1": self.b1, "w2": self.w2, "b2": self.b2, "updates": self.updates,
                "w1": {str(i): [round(v, 6) for v in row] for i, row in self.w1.items()}}

    @classmethod
    def from_dict(cls, data: dict) -> MLP:
        module = cls(data["outputs"], data["hidden"], data["dim"], data["lr"], data.get("seed", 0))
        module.b1, module.w2, module.b2 = list(data["b1"]), [list(r) for r in data["w2"]], list(data["b2"])
        module.w1 = {int(i): list(row) for i, row in data["w1"].items()}
        module.updates = data.get("updates", 0)
        return module


def save(module, path: Path, **extra) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**module.to_dict(), **extra}))
    tmp.replace(path)


def load(path: Path):
    data = json.loads(path.read_text())
    module = {"softmax": Softmax, "mlp": MLP, "linear": Linear}[data["kind"]].from_dict(data)
    return module, data
