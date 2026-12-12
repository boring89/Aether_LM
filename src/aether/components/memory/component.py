"""Memory component: long-term records behind Capabilities (M2, M12).

M12: the component also keeps Aether's own history. Every exchange with
the user and every finished task becomes an *episode*. On a slow tick it
archives faded episodes (``forget``) and compresses old days of episodes
into semantic summaries (``consolidate``), with the LLM when one is given.
"""

from __future__ import annotations

import re
import time
from typing import Callable

from ...core import AbstractComponent, DataHandle, Result, Schema
from ...security import Risk
from .longterm import MemoryStore


STORE = "Memory.Store"
SEARCH = "Memory.Search"
STORED = "Memory.Stored"

KINDS = ("note", "fact", "summary", "preference", "event", "perception", "episode")
# M36: how Aether knows a memory. 12-12: asked what its program printed, it showed lines it had imagined as the
# program's output; a memory marked "thought" is its own idea, never evidence of what happened.
ORIGINS = ("saw", "read", "told", "did", "thought")
TIMELINE = "Memory.Timeline"
STATS = "Memory.Stats"
CONSOLIDATE = "Memory.Consolidate"
FORGET = "Memory.Forget"
ASSOCIATE = "Memory.Associate"
EPISODE_SOURCES = ("User.Input", "AetherLM.Response", "Tasks.Completed", "Tasks.Failed")
_EMPHASIS = ("remember", "important", "never", "always", "記住", "重要", "一定", "千萬", "永遠", "不要忘")


_PERSONAL = re.compile(r"\b(my|i'm|i am|i have|i keep|i prefer|i like|i live|i work|i'll|we're)\b|"
                       r"^\s*我(?!們)|我的|我是|我有|我在|我對|我住|我養|我最|我下|我要|我喜歡|我不", re.IGNORECASE)
_ASKING = re.compile(r"[?？]|^(what|how|why|can|could|please|help|幫我|請|什麼|怎麼|為什麼)", re.IGNORECASE)


def salience(text: str) -> float:
    """A first guess at how much an exchange matters (0.2..0.8); M13 learns a better one.

    Things the user says about themselves outweigh requests; emphasis and numbers add a little."""
    lowered = text.lower()
    score = 0.3 + 0.15 * sum(word in lowered for word in _EMPHASIS)
    if _PERSONAL.search(text) and not _ASKING.search(text.strip()):
        score += 0.25
    if any(ch.isdigit() for ch in text):
        score += 0.05  # dates, numbers, amounts
    return round(min(0.8, max(0.2, score)), 2)


class Memory(AbstractComponent):
    hang_timeout = None  # M15: its work can take minutes; the model and devices have their own timeouts
    name = "Memory"

    tick_interval = 60.0

    def __init__(self, store: MemoryStore | None = None, max_chars: int = 2000, *, episodes: bool = False,
                 summarize: Callable[[list[str]], str] | None = None, upkeep_every: float = 3600.0,
                 encode: Callable[[str], str] | None = None, encode_per_tick: int = 2, idle_seconds: float = 120.0,
                 salience_model=None):
        """``salience_model``: an M13 ``SalienceModel`` learning importance from recall and fading."""
        super().__init__()
        self.store = store
        self.max_chars = max_chars
        self.episodes = episodes
        self.summarize = summarize
        self.encode = encode
        self.encode_per_tick = encode_per_tick
        self.idle_seconds = idle_seconds
        self.salience_model = salience_model
        self._taught: set[int] = set()
        self._last_activity = time.monotonic()
        self.upkeep_every = upkeep_every
        self._last_upkeep = time.monotonic()
        self._pending_input: str | None = None
        self._pending_from = ""
        self.last_upkeep: dict = {}

    def define(self, dmz):
        dmz.capability(
            STORE,
            Schema.struct(
                text=Schema(str, description="What to remember, self-contained"),
                kind=Schema(str, choices=KINDS, optional=True, description="Kind of memory"),
                importance=Schema(float, minimum=0, maximum=1, optional=True, description="0 to 1, default 0.5"),
                origin=Schema(str, choices=ORIGINS, optional=True,
                              description="How you know it: saw (really observed: a program's output, a measurement, "
                                          "a picture), read, told (someone said it), did, thought (your own idea "
                                          "or imagining)"),
            ),
            "Store something in Aether's long-term memory",
            Risk.MEDIUM,
        )
        dmz.capability(
            SEARCH,
            Schema.struct(
                query=Schema(str, description="What to look for"),
                limit=Schema(int, minimum=1, maximum=20, optional=True),
                deep=Schema(bool, optional=True, description="Also search archived (faded) memories"),
            ),
            "Search Aether's long-term memory",
            Risk.LOW,
        )
        dmz.capability(
            TIMELINE,
            Schema.struct(
                hours_ago=Schema(float, minimum=0, description="Start of the window, in hours before now"),
                hours=Schema(float, minimum=0.1, maximum=24 * 31, optional=True, description="Window length, default 24"),
            ),
            "What happened in a time window (Aether's own history, oldest first)",
            Risk.LOW,
        )
        dmz.capability(STATS, None, "Size and health of long-term memory", Risk.LOW)
        dmz.capability(CONSOLIDATE, None, "Archive faded episodes and summarise old days now", Risk.MEDIUM)
        dmz.capability(FORGET, Schema.struct(id=int), "Archive one memory (kept on disk, hidden from search)",
                       Risk.MEDIUM)
        dmz.capability(ASSOCIATE, Schema.struct(
            hours=Schema(float, minimum=1, maximum=24 * 31, optional=True,
                         description="How recent one memory of each pair must be, default 48"),
            limit=Schema(int, minimum=1, maximum=50, optional=True),
            exclude=Schema(list, optional=True, description="Pair keys already thought over")),
            "Pairs of memories alike in meaning but not in words (no language model)", Risk.LOW)
        if self.episodes:
            dmz.subscribe(*EPISODE_SOURCES)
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
                origin=str(params.get("origin") or ""),
            )
            self.push(STORED, {"id": record.id, "kind": record.kind, "source": record.source})
            return Result.completed(source=self.name, value={"id": record.id})

        if name == SEARCH:
            hits = self.store.search(params["query"], limit=params.get("limit", 5), deep=bool(params.get("deep")))
            if self.salience_model is not None and hits and self.requester != "User":
                for hit, weight in zip(hits, (1.0, 0.5)):  # it mattered: it was needed again
                    self.salience_model.learn(hit.text, 1.0, weight)
            return Result.completed(source=self.name, value=[h.as_dict() for h in hits])

        if name == ASSOCIATE:
            return Result.completed(source=self.name, value=self.store.associations(
                recent_hours=float(params.get("hours", 48.0)), limit=int(params.get("limit", 12)),
                exclude=frozenset(str(k) for k in params.get("exclude") or ())))

        if name == TIMELINE:
            end = self.store.clock() - params["hours_ago"] * 3600 + params.get("hours", 24) * 3600
            start = self.store.clock() - params["hours_ago"] * 3600
            records = self.store.timeline(start, end)
            return Result.completed(source=self.name, value=[
                {"id": r.id, "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(r.created)), "kind": r.kind,
                 "text": r.text[:300], "archived": r.archived} for r in records])

        if name == STATS:
            return Result.completed(source=self.name, value={**self.store.stats(), "last_upkeep": self.last_upkeep})

        if name == CONSOLIDATE:
            return Result.completed(source=self.name, value=self.upkeep())

        if name == FORGET:
            record = self.store.get(params["id"])
            if record is None:
                return self.reject("NOT_FOUND", f"no memory {params['id']}")
            record.archived = True
            self.store._save(record)
            return Result.completed(source=self.name, message=f"archived memory {record.id}")

        return super().on_request(name, params)

    # ------------------------------------------------------------------
    # Episodes (M12): Aether's own history
    # ------------------------------------------------------------------

    def on_data(self, handle: DataHandle):
        self._last_activity = time.monotonic()
        if not self.episodes or self.store is None:
            return
        value = handle.value
        get = value.get if hasattr(value, "get") else (lambda key, default=None: default)
        if handle.name == "User.Input":
            self._pending_input = str(get("text", "") or "")[:500]
            self._pending_from = str(get("visitor") or "")[:40]  # M30: a visitor is not the user
        elif handle.name == "AetherLM.Response":
            reply = str(get("text", "") or "")
            if self._pending_input is None or reply.startswith("[AetherLM error]"):
                return
            heard, self._pending_input = self._pending_input, None
            who = f"{self._pending_from} (visitor)" if self._pending_from else "User"
            text = f"{who}: {heard} → Aether: {reply[:400]}"
            self.store.store(text, kind="episode", source="conversation", importance=self.importance(heard),
                             origin="told")
        elif handle.name in ("Tasks.Completed", "Tasks.Failed"):
            outcome = "done" if handle.name.endswith("Completed") else "failed"
            who = get("executor") or "Cognition"
            text = f"Task #{get('id')} ({who}, from {get('source')}) {outcome}: {get('goal')} → {str(get('result') or '')[:300]}"
            self.store.store(text, kind="episode", source=handle.name, importance=0.5 if outcome == "done" else 0.6,
                             origin="did")

    def importance(self, text: str) -> float:
        rule = salience(text)
        return self.salience_model.blend(text, rule) if self.salience_model is not None else rule

    def teach_salience(self, forgotten: list[int]) -> None:
        """M13: what faded, and what nobody needed for a week, taught as unimportant (once each)."""
        for record_id in forgotten:
            if record_id not in self._taught:
                self.salience_model.learn(self.store.get(record_id).text, 0.0)
                self._taught.add(record_id)
        for record in self.store.unrecalled(7.0):
            if record.id not in self._taught:
                self.salience_model.learn(record.text, 0.0, weight=0.5)
                self._taught.add(record.id)

    def tick(self):
        idle = time.monotonic() - self._last_activity >= self.idle_seconds
        if idle and time.monotonic() - self._last_upkeep >= self.upkeep_every:
            self.upkeep()
        if idle:  # the LLM is shared: memory work waits until Aether is resting
            self.encode_some(self.encode_per_tick)

    def encode_some(self, limit: int) -> int:
        """Elaborative encoding: the LLM adds index terms (synonyms, the other language) to new memories."""
        if self.encode is None or limit <= 0:
            return 0
        done = 0
        for record in self.store.unencoded(limit):
            try:
                keys = self.encode(record.text)
            except Exception as exc:
                self.log.info("encoding skipped (%s)", exc)
                return done
            self.store.set_keys(record.id, keys or "-")
            done += 1
        return done

    def upkeep(self) -> dict:
        """Forget faded episodes, then consolidate old days."""
        self._last_upkeep = time.monotonic()
        forgotten = self.store.forget()
        if self.salience_model is not None:
            self.teach_salience(forgotten)
        try:
            summaries = self.store.consolidate(self.summarize)
        except Exception as exc:  # the LLM being down must not stop forgetting
            self.log.warning("consolidation with the LLM failed (%s); extractive instead", exc)
            summaries = self.store.consolidate(None)
        self.last_upkeep = {"when": time.strftime("%Y-%m-%d %H:%M"), "archived": len(forgotten),
                            "summaries": [s.id for s in summaries]}
        return self.last_upkeep
