"""Memory component: long-term records behind Capabilities (M2)."""

from __future__ import annotations

from ...core import AbstractComponent, Result, Schema
from ...security import Risk
from .longterm import MemoryStore


STORE = "Memory.Store"
SEARCH = "Memory.Search"
STORED = "Memory.Stored"

KINDS = ("note", "fact", "summary", "preference", "event", "perception")


class Memory(AbstractComponent):
    name = "Memory"

    def __init__(self, store: MemoryStore | None = None, max_chars: int = 2000):
        super().__init__()
        self.store = store
        self.max_chars = max_chars

    def define(self, dmz):
        dmz.capability(
            STORE,
            Schema.struct(
                text=Schema(str, description="What to remember, self-contained"),
                kind=Schema(str, choices=KINDS, optional=True, description="Kind of memory"),
                importance=Schema(float, minimum=0, maximum=1, optional=True, description="0 to 1, default 0.5"),
            ),
            "Store something in Aether's long-term memory",
            Risk.MEDIUM,
        )
        dmz.capability(
            SEARCH,
            Schema.struct(
                query=Schema(str, description="What to look for"),
                limit=Schema(int, minimum=1, maximum=20, optional=True),
            ),
            "Search Aether's long-term memory",
            Risk.LOW,
        )
        dmz.event(STORED, Schema.struct(id=int, kind=str, source=str), "A memory was stored")

    def on_initialize(self):
        if self.store is None:
            self.store = MemoryStore()

    def on_request(self, name, params):
        assert self.store is not None

        if name == STORE:
            text = params["text"].strip()
            if not text:
                return self.reject("INVALID_TYPE", "text is empty")
            if len(text) > self.max_chars:
                return self.reject("INVALID_RANGE", f"text longer than {self.max_chars} characters")
            record = self.store.store(
                text,
                kind=params.get("kind", "note"),
                source=self.requester or "",
                importance=float(params.get("importance", 0.5)),
            )
            self.push(STORED, {"id": record.id, "kind": record.kind, "source": record.source})
            return Result.completed(source=self.name, value={"id": record.id})

        if name == SEARCH:
            hits = self.store.search(params["query"], limit=params.get("limit", 5))
            return Result.completed(source=self.name, value=[h.as_dict() for h in hits])

        return super().on_request(name, params)
