"""Mind component (M11): the cognitive router behind the DMZ.

AetherLM asks ``Mind.Route`` before it thinks and reports with
``Mind.Observe`` afterwards; ``Mind.Stats`` shows how much work needed the
LLM. The router never acts in the world itself: an expert's capability
calls are made by AetherLM, under AetherLM's own permissions.
"""

from __future__ import annotations

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .router import Router

ROUTED = "Mind.Routed"


class Mind(AbstractComponent):
    name = "Mind"
    tick_interval = 30.0

    def __init__(self, router: Router | None = None):
        super().__init__()
        self.router = router or Router()

    def define(self, dmz):
        dmz.capability("Mind.Route", Schema.struct(text=Schema(str, description="The request")),
                       "Decide how to handle a request: reflex expert, focused tools, or everything", Risk.LOW)
        dmz.capability("Mind.Observe", Schema.struct(text=str, route=Schema(dict), used=Schema(list),
                                                     widened=Schema(bool, optional=True),
                                                     expert_failed=Schema(bool, optional=True)),
                       "Report what handling a request actually used, so the router can learn", Risk.LOW)
        dmz.capability("Mind.Stats", None, "How requests were routed and how many needed the LLM", Risk.LOW)
        dmz.event(ROUTED, Schema.struct(intent=str, path=str, confidence=float), "A request was routed")

    def tick(self):
        self.router.flush()

    def on_stop(self):
        self.router.flush()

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
            return Result.completed(source=self.name, value={"learned": label})
        if name == "Mind.Stats":
            return Result.completed(source=self.name, value=self.router.stats.as_dict())
        return super().on_request(name, params)
