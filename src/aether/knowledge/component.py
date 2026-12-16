"""The Knowledge component (M31): Aether's knowledge map behind three capabilities.

- ``Knowledge.Add``: the concepts and links of one thing it did (from the sleep's ``map`` step);
- ``Knowledge.About``: what the map holds about the concepts a text names (for answering, and for goals);
- ``Knowledge.Map``: the best-connected part of the map, and its size.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..core.hotswap import HotSwappable
from ..security import Risk
from .store import KnowledgeMap


class KnowledgeComponent(HotSwappable, AbstractComponent):  # M43 S4: its state is on disk
    name = "Knowledge"

    def __init__(self, path: Path | str, clock=time.time):
        super().__init__()
        self.path, self.clock = path, clock
        self.map: KnowledgeMap | None = None

    def define(self, dmz):
        dmz.capability("Knowledge.Add", Schema.struct(
            kind=str, title=str, concepts=list, links=Schema(list, optional=True,
                                                             description="[a, relation, b] triples"),
            time=Schema(float, optional=True)),
            "Put the concepts and links of one thing Aether did on its knowledge map", Risk.LOW)
        dmz.capability("Knowledge.About", Schema.struct(query=str, limit=Schema(int, optional=True)),
                       "What Aether's knowledge map holds about the concepts a text names", Risk.LOW)
        dmz.capability("Knowledge.Map", Schema.struct(limit=Schema(int, optional=True)),
                       "The best-connected part of Aether's knowledge map", Risk.LOW)

    def on_initialize(self):
        self.map = KnowledgeMap(self.path, clock=self.clock)

    def on_stop(self):
        if self.map is not None:
            self.map.close()

    def on_request(self, name, params):
        if name == "Knowledge.Add":
            links = [tuple(str(part) for part in link[:3]) for link in params.get("links") or []
                     if isinstance(link, (list, tuple)) and len(link) >= 3]
            added = self.map.add(str(params["kind"]), str(params["title"]),
                                 [str(c) for c in params["concepts"]][:8], links[:20], params.get("time"))
            return Result.completed(source=self.name, value=added)
        if name == "Knowledge.About":
            return Result.completed(source=self.name, value=self.map.about(str(params["query"]),
                                                                          int(params.get("limit") or 3)))
        if name == "Knowledge.Map":
            return Result.completed(source=self.name, value={**self.map.graph(int(params.get("limit") or 60)),
                                                             **self.map.stats()})
        return super().on_request(name, params)
