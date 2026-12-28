"""The Library component (M27): Aether may search and read its offline library. Read-only, no network."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .store import Library

CJK = re.compile(r"[㐀-鿿]")


class LibraryComponent(AbstractComponent):
    name = "Library"
    hang_timeout = 60.0

    def __init__(self, path: Path, hybrid=None):
        super().__init__()
        self.path = Path(path)
        self.library: Library | None = None
        self.hybrid = hybrid  # 12-18: meaning-based search through the G16, when given (library/hybrid.py)

    def define(self, dmz):
        dmz.capability("Library.Search", Schema.struct(
            query=Schema(str, description="Words to look for (any language); short keywords work best"),
            lang=Schema(str, optional=True, description="Only this language, e.g. zh, en, ja, ko, fr, de"),
            limit=Schema(int, minimum=1, maximum=20, optional=True),
            within=Schema(int, optional=True, description="A long document's id: its parts about the words instead")),
            "Search Aether's offline library (encyclopedias, textbooks, quotations, books)", Risk.LOW)
        dmz.capability("Library.Read", Schema.struct(
            id=Schema(int, description="A document id from Library.Search"),
            part=Schema(int, minimum=1, optional=True, description="Which part, from 1; long texts have many")),
            "Read one part (about 3000 characters) of a library document", Risk.LOW)
        dmz.capability("Library.Random", Schema.struct(lang=Schema(str, optional=True)),
                       "A random document from the library, to wander", Risk.LOW)
        dmz.capability("Library.Stats", None, "What the library holds", Risk.LOW)

    def on_initialize(self):
        self.library = Library(self.path, readonly=True)  # Aether reads; only the builder writes (and migrates)

    def on_stop(self):
        if self.library is not None:
            self.library.close()

    def _note(self, query: str, hits: list[dict]) -> None:
        """12-18: how each hybrid search went, in data/library/searches.jsonl (daemon.log keeps warnings only)."""
        try:
            with (self.path.parent / "searches.jsonl").open("a") as f:
                f.write(json.dumps({"time": round(time.time(), 1), "how": self.hybrid.last, "query": query[:120],
                                    "top": [h["title"][:40] for h in hits[:3]]}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def on_request(self, name, params):
        library = self.library
        if name == "Library.Search":
            query = params["query"]
            if CJK.search(query):  # the library's Chinese is Traditional
                from .hant import to_hant
                query = to_hant([query])[0]
            limit = int(params.get("limit", 5))
            if params.get("within"):  # 12-29: the parts of one book that are about the query
                return Result.completed(source=self.name, value=library.find_in(int(params["within"]), query, limit))
            if self.hybrid is not None:
                hits = self.hybrid.search(library, query, params.get("lang"), limit)
                self._note(query, hits)
                return Result.completed(source=self.name, value=hits)
            return Result.completed(source=self.name, value=library.search(query, params.get("lang"), limit))
        if name == "Library.Read":
            doc = library.read(int(params["id"]), int(params.get("part", 1)))
            if doc is None:
                return self.reject("NOT_FOUND", f"no document {params['id']}")
            return Result.completed(source=self.name, value=doc)
        if name == "Library.Random":
            doc = library.random(params.get("lang"))
            return Result.completed(source=self.name, value=doc) if doc else self.reject("NOT_FOUND", "empty")
        if name == "Library.Stats":
            return Result.completed(source=self.name, value=library.stats())
        return super().on_request(name, params)
