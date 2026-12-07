"""Mind component (M11, M13): the cognitive router behind the DMZ, and how it learns.

AetherLM asks ``Mind.Route`` before it thinks and reports with
``Mind.Observe`` afterwards; ``Mind.Stats`` shows how much work needed the
LLM. The router never acts in the world itself: an expert's capability
calls are made by AetherLM, under AetherLM's own permissions.

M13: the Mind also reads the user's *next* message. Praise or correction
(``FeedbackDetector``), tool failures and widening make up a reward for the
way the last request was handled. The value model's prediction error trains
it, and large errors are published as ``Mind.Surprise``.
"""

from __future__ import annotations

import time
from collections import deque

from ..core import AbstractComponent, DataHandle, Result, Schema
from ..security import Risk
from .learning import FeedbackDetector, ValueModel, path_of
from .router import Router

ROUTED = "Mind.Routed"
PATH_COST = {"expert": 0.0, "focused": 0.1, "full": 0.2}
SURPRISE = "Mind.Surprise"
OUTCOME = "Mind.Outcome"
INPUT = "User.Input"


class Mind(AbstractComponent):
    name = "Mind"
    tick_interval = 30.0

    def __init__(self, router: Router | None = None, *, value: ValueModel | None = None,
                 feedback: FeedbackDetector | None = None, feedback_window: float = 600.0,
                 surprise_threshold: float = 0.6):
        super().__init__()
        self.router = router or Router()
        self.value = value if value is not None else self.router.value
        if self.value is not None and self.router.value is None:
            self.router.value = self.value
        self.feedback = feedback or (FeedbackDetector() if self.value is not None else None)
        self.feedback_window = feedback_window
        self.surprise_threshold = surprise_threshold
        self._pending: dict | None = None
        self.outcomes: deque = deque(maxlen=50)

    def define(self, dmz):
        dmz.capability("Mind.Route", Schema.struct(text=Schema(str, description="The request")),
                       "Decide how to handle a request: reflex expert, focused tools, or everything", Risk.LOW)
        dmz.capability("Mind.Observe", Schema.struct(text=str, route=Schema(dict), used=Schema(list),
                                                     widened=Schema(bool, optional=True),
                                                     expert_failed=Schema(bool, optional=True),
                                                     failures=Schema(int, optional=True)),
                       "Report what handling a request actually used, so the router can learn", Risk.LOW)
        dmz.capability("Mind.Stats", None, "How requests were routed and how many needed the LLM", Risk.LOW)
        dmz.event(ROUTED, Schema.struct(intent=str, path=str, confidence=float), "A request was routed")
        dmz.event(OUTCOME, Schema.struct(path=str, reward=float, predicted=float), "How a handled request went")
        dmz.event(SURPRISE, Schema.struct(text=str, path=str, reward=float, predicted=float, error=float),
                  "An outcome differed a lot from what the Mind expected")
        if self.feedback is not None:
            dmz.subscribe(INPUT)

    def tick(self):
        self.router.flush()
        if self.value is not None:
            self.value.save()

    def on_stop(self):
        self.tick()

    # ------------------------------------------------------------------
    # M13: outcomes
    # ------------------------------------------------------------------

    def on_data(self, handle: DataHandle):
        if handle.name != INPUT or self._pending is None or self.feedback is None:
            return
        value = handle.value
        text = value.get("text") if hasattr(value, "get") else value
        pending, self._pending = self._pending, None
        if not isinstance(text, str) or time.monotonic() - pending["at"] > self.feedback_window:
            return
        label, _ = self.feedback.classify(text)
        self.reward(pending, label)

    def reward(self, pending: dict, label: str) -> dict:
        """Score how the last request went and train the value model on it."""
        explicit = {"positive": 1.0, "negative": -1.0}.get(label)
        reward = explicit if explicit is not None else 0.3  # moving on without complaint: mildly good
        reward -= min(0.6, 0.3 * pending.get("failures", 0))
        if pending.get("widened"):
            reward -= 0.2  # the focus was too narrow
        path = path_of(pending["route"])
        reward -= PATH_COST.get(path.split(":")[0], 0.0)  # the LLM is not free: time, tokens, the one slot
        reward = max(-1.0, min(1.0, reward))
        predicted = self.value.predict(pending["text"], path)
        error = self.value.learn(pending["text"], path, reward)
        outcome = {"text": pending["text"][:80], "path": path, "feedback": label, "reward": round(reward, 2),
                   "predicted": round(predicted, 2), "error": round(error, 2)}
        self.outcomes.append(outcome)
        self.push(OUTCOME, {"path": path, "reward": reward, "predicted": predicted})
        if abs(error) >= self.surprise_threshold:
            self.push(SURPRISE, {"text": pending["text"][:200], "path": path, "reward": reward,
                                 "predicted": predicted, "error": error})
        return outcome

    # ------------------------------------------------------------------
    # Requests
    # ------------------------------------------------------------------

    def on_request(self, name, params):
        if name == "Mind.Route":
            route = self.router.route(params["text"])
            value = route.as_dict()
            path = "expert" if route.expert else ("focused" if route.tools is not None else "full")
            self.push(ROUTED, {"intent": route.intent, "path": path, "confidence": round(route.confidence, 3)})
            return Result.completed(source=self.name, value=value)
        if name == "Mind.Observe":
            label = self.router.observe(params["text"], params["route"], [str(u) for u in params["used"]],
                                        bool(params.get("widened")), bool(params.get("expert_failed")))
            if self.value is not None and not params.get("expert_failed"):
                self._pending = {"text": params["text"], "route": params["route"], "at": time.monotonic(),
                                 "widened": bool(params.get("widened")), "failures": int(params.get("failures", 0))}
            return Result.completed(source=self.name, value={"learned": label})
        if name == "Mind.Stats":
            stats = self.router.stats.as_dict()
            if self.value is not None:
                stats["learning"] = {"experience": self.value.experience, "outcomes": list(self.outcomes)[-10:],
                                     "mean_surprise": round(self.value.surprise_sum / self.value.outcomes, 3)
                                     if self.value.outcomes else 0.0}
            return Result.completed(source=self.name, value=stats)
        return super().on_request(name, params)
