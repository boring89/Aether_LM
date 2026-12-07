"""Sim component (M17): rehearsals behind the DMZ.

``Sim.Rehearse {text, history}`` runs a request against a twin of the
workspace and judges what it would do (see ``rehearsal``). AetherLM asks for
a rehearsal before it acts on a request that would change files, and then
applies the rehearsed effects through the real FileSystem itself, under its
own permissions (so journaling, approvals and the audit log apply as always).
"""

from __future__ import annotations

from collections import deque

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .rehearsal import Rehearsal

REHEARSED = "Sim.Rehearsed"


class Sim(AbstractComponent):
    name = "Sim"
    hang_timeout = None  # a rehearsal runs the LLM

    def __init__(self, rehearsal: Rehearsal):
        super().__init__()
        self.rehearsal = rehearsal
        self.recent: deque = deque(maxlen=20)

    def define(self, dmz):
        dmz.event(REHEARSED, Schema.struct(text=str, verdict=str, paths=list), "A request was rehearsed on a twin")
        dmz.capability("Sim.Rehearse", Schema.struct(
            text=Schema(str, description="The request to rehearse"),
            history=Schema(list, optional=True),
            faults=Schema(dict, optional=True)),
            "Carry out a request on a twin of the workspace and say what it would change", Risk.LOW)
        dmz.capability("Sim.Recent", None, "Recent rehearsals and their verdicts", Risk.LOW)

    def on_request(self, name, params):
        if name == "Sim.Rehearse":
            outcome = self.rehearsal.run(params["text"], params.get("history"), params.get("faults"))
            value = outcome.as_dict()
            value["effects_full"] = {
                "created": outcome.effects.created,
                "modified": {p: new for p, (_, new) in outcome.effects.modified.items()},
                "deleted": sorted(outcome.effects.deleted),
                # what the files held when rehearsed: applying later must find them unchanged
                "before": {**{p: old for p, (old, _) in outcome.effects.modified.items()},
                           **outcome.effects.deleted}}
            self.recent.append({"text": params["text"][:120], "verdict": value["verdict"], "flags": value["flags"]})
            self.push(REHEARSED, {"text": params["text"][:200], "verdict": value["verdict"],
                                  "paths": outcome.effects.paths()})
            return Result.completed(source=self.name, value=value)
        if name == "Sim.Recent":
            return Result.completed(source=self.name, value=list(self.recent))
        return super().on_request(name, params)
