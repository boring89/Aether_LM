"""Long-term memory (M2 records, M12 persistence).

M2 gave records with keyword retrieval. M12 adds:

- **vectors**: sentence vectors from macOS's on-device models (``Embedder``),
  compared within the query's language space, mixed with the keyword score;
- **tiers**: *episodic* records (what happened: notes, events, episodes,
  perceptions) and *semantic* ones (what is true: facts, preferences,
  summaries). Semantic records decay ten times slower;
- **decay**: retention falls exponentially with age; the half-life grows with
  importance and with every recall (spaced repetition). Weak, unimportant,
  never-recalled episodes are *archived* by ``forget``: kept on disk,
  excluded from normal search, reachable with ``deep=True``. Nothing is deleted;
- **consolidation**: ``consolidate`` compresses a day's old episodes into one
  semantic summary (by the LLM when given, extractively otherwise) and
  archives the originals, which stay linked through ``summary_of``;
- **reinforcement**: storing a fact that is already known strengthens the
  existing record instead of adding a duplicate.

Keyword retrieval still works alone (no embedder, or no swiftc): Latin
words plus CJK character bigrams, weighted by inverse document frequency.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from array import array
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Callable

from .embed import Embedder, cosine, space_of

_WORD = re.compile(r"[a-z]+|\d+(?:\.\d+)*")
_CJK = re.compile(r"[㐀-鿿豈-﫿]+")

SEMANTIC_KINDS = frozenset({"fact", "preference", "summary"})
DAY = 86400.0
# cosine -> 0..1 relevance, per space (measured: unrelated / related sentence pairs)
CALIBRATION = {"cjk": (0.5, 0.35), "en": (0.15, 0.4)}


def tokenize(text: str) -> list[str]:
    tokens = [t for t in _WORD.findall(text.lower()) if len(t) >= 2 or t.isdigit()]
    for run in _CJK.findall(text):
        if len(run) == 1:
            tokens.append(run)
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


_CJK_STOP = set("我你他她它的是了在有和與也就都很嗎呢吧啊什麼哪裡誰怎樣個這那一不要會能到說")


def char_tokens(text: str) -> list[str]:
    """CJK single characters (minus function characters): a weak but useful signal, M12 path only."""
    return [f"u:{ch}" for run in _CJK.findall(text) for ch in run if ch not in _CJK_STOP]


def stem(word: str) -> str:
    for suffix in ("ies", "es", "s", "ing", "ed"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def tier_of(kind: str) -> str:
    return "semantic" if kind in SEMANTIC_KINDS else "episodic"


@dataclass
class MemoryRecord:
    id: int
    text: str
    kind: str
    source: str
    importance: float
    created: float
    access_count: int = 0
    score: float = 0.0
    tier: str = "episodic"
    last_access: float = 0.0
    archived: bool = False
    summary_of: list[int] = field(default_factory=list)
    keys: str = ""          # index terms added by elaborative encoding (M12)
    origin: str = ""        # how Aether knows it (M36): saw, read, told, did, thought ("" = not said)

    def retention(self, now: float | None = None) -> float:
        """How alive this memory is (1 fresh .. 0 forgotten): exponential decay, spaced repetition."""
        now = time.time() if now is None else now
        half_life = 7.0 * (1 + 4 * self.importance) * (1 + self.access_count)
        if self.tier == "semantic":
            half_life *= 10
        since = max(self.created, self.last_access or 0.0)
        return 0.5 ** (max(0.0, now - since) / DAY / half_life)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["score"] = round(self.score, 3)
        data["retention"] = round(self.retention(), 3)
        if not data["summary_of"]:
            del data["summary_of"]
        if not data["keys"]:
            del data["keys"]
        if not data["origin"]:
            del data["origin"]
        return data


_COLUMNS = ("id, text, kind, source, importance, created, access_count, tier, last_access, archived, summary_of, "
            "keys, origin")


class MemoryStore:
    """SQLite-backed records; ``path=":memory:"`` for tests. Thread-safe.

    ``embedder``: an ``Embedder`` for vector search (None: keywords only).
    ``clock``: time source, replaceable for simulations.
    """

    def __init__(self, path=None, embedder: Embedder | None = None, clock: Callable[[], float] = time.time):
        if path is None:
            from aether.config.settings import MEMORY_DB
            path = MEMORY_DB

        self.embedder = embedder
        self.clock = clock
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                importance REAL NOT NULL,
                created REAL NOT NULL,
                access_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(memories)")}
        for name, ddl in (("tier", "TEXT NOT NULL DEFAULT 'episodic'"), ("last_access", "REAL NOT NULL DEFAULT 0"),
                          ("archived", "INTEGER NOT NULL DEFAULT 0"), ("summary_of", "TEXT NOT NULL DEFAULT '[]'"),
                          ("keys", "TEXT NOT NULL DEFAULT ''"), ("origin", "TEXT NOT NULL DEFAULT ''")):
            if name not in columns:  # M2 databases are upgraded in place
                self.conn.execute(f"ALTER TABLE memories ADD COLUMN {name} {ddl}")
                if name == "tier":
                    self.conn.execute("UPDATE memories SET tier = 'semantic' WHERE kind IN ('fact', 'preference', "
                                      "'summary')")
        self.conn.execute("CREATE TABLE IF NOT EXISTS vectors (id INTEGER NOT NULL, space TEXT NOT NULL, "
                          "vector BLOB NOT NULL, PRIMARY KEY (id, space))")
        self.conn.commit()

        self._records: dict[int, MemoryRecord] = {}
        self._tokens: dict[int, Counter] = {}
        self._df: Counter = Counter()
        self._vectors: dict[str, dict[int, array]] = {"en": {}, "cjk": {}}
        for row in self.conn.execute(f"SELECT {_COLUMNS} FROM memories"):
            self._index(self._row(row))
        for record_id, space, blob in self.conn.execute("SELECT id, space, vector FROM vectors"):
            self._vectors.setdefault(space, {})[record_id] = array("f", blob)

    @staticmethod
    def _row(row) -> MemoryRecord:
        *head, archived, summary_of, keys, origin = row
        return MemoryRecord(*head[:7], tier=head[7], last_access=head[8], archived=bool(archived),
                            summary_of=json.loads(summary_of or "[]"), keys=keys or "", origin=origin or "")

    def _index(self, record: MemoryRecord) -> None:
        if record.id in self._tokens:
            self._df.subtract(self._tokens[record.id].keys())
        text = f"{record.text} {record.keys}"
        counts = Counter(tokenize(text))
        if self.embedder is not None:
            counts.update(char_tokens(text))
            counts.update(f"s:{stem(w)}" for w in _WORD.findall(text.lower()) if len(w) >= 3)
        self._records[record.id] = record
        self._tokens[record.id] = counts
        self._df.update(counts.keys())

    def _embed(self, record: MemoryRecord) -> None:
        if self.embedder is None:
            return
        for space, vector in self.embedder.embed(record.text).items():
            packed = array("f", vector)
            self._vectors.setdefault(space, {})[record.id] = packed
            self.conn.execute("INSERT OR REPLACE INTO vectors (id, space, vector) VALUES (?, ?, ?)",
                              (record.id, space, packed.tobytes()))

    def __len__(self) -> int:
        return len(self._records)

    def get(self, record_id: int) -> MemoryRecord | None:
        return self._records.get(record_id)

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    def store(self, text: str, kind: str = "note", source: str = "", importance: float = 0.5,
              created: float | None = None, summary_of: list[int] | None = None, origin: str = "") -> MemoryRecord:
        with self._lock:
            if kind in ("fact", "preference"):
                known = self._same_fact(text)
                if known is not None:
                    return self._reinforce(known, importance)
            created = self.clock() if created is None else created
            tier = tier_of(kind)
            cursor = self.conn.execute(
                "INSERT INTO memories (text, kind, source, importance, created, tier, summary_of, origin) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (text, kind, source, importance, created, tier, json.dumps(summary_of or []), origin),
            )
            record = MemoryRecord(cursor.lastrowid, text, kind, source, importance, created, tier=tier,
                                  summary_of=list(summary_of or []), origin=origin)
            self._index(record)
            self._embed(record)
            self.conn.commit()
            return record

    def _same_fact(self, text: str) -> MemoryRecord | None:
        squashed = re.sub(r"\W+", "", text.lower())
        for record in self._records.values():
            if record.tier == "semantic" and not record.archived and re.sub(r"\W+", "", record.text.lower()) == squashed:
                return record
        return None

    def _reinforce(self, record: MemoryRecord, importance: float) -> MemoryRecord:
        record.importance = max(record.importance, importance)
        record.access_count += 1
        record.last_access = self.clock()
        record.archived = False
        self._save(record)
        return record

    def _save(self, *records: MemoryRecord) -> None:
        self.conn.executemany(
            "UPDATE memories SET importance = ?, access_count = ?, last_access = ?, archived = ? WHERE id = ?",
            [(r.importance, r.access_count, r.last_access, int(r.archived), r.id) for r in records])
        self.conn.commit()

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def search(self, query: str, limit: int = 5, min_score: float | None = None, *, deep: bool = False,
               kinds: tuple[str, ...] | None = None, touch: bool = True) -> list[MemoryRecord]:
        """Best matches for ``query``.

        Without vectors: the M2 keyword score (sum of matched IDF, scaled by
        importance; ``min_score`` defaults to 0.5). With vectors: relevance in
        0..1 mixing keywords and meaning, weighted by retention and importance
        (``min_score`` defaults to 0.25). ``deep`` includes archived records.
        Hits are reinforced (recall strengthens memory) unless ``touch`` is False.
        """

        with self._lock:
            if not self._records:
                return []
            now = self.clock()
            query_tokens = set(tokenize(query))
            total = len(self._records)
            weight = {t: math.log(1 + total / self._df[t]) for t in query_tokens if self._df[t]}
            weight_total = sum(math.log(1 + total / max(1, self._df[t])) for t in query_tokens) or 1.0

            query_vector, space = None, space_of(query)
            expansion: dict[str, float] = {}
            if self.embedder is not None:
                query_vector = self.embedder.embed(query).get(space)
                expansion = self._expand(query, total)
            vectors = self._vectors.get(space, {})
            floor, span = CALIBRATION.get(space, (0.0, 1.0))

            scored = []
            for record_id, record in self._records.items():
                if (record.archived and not deep) or (kinds and record.kind not in kinds):
                    continue
                counts = self._tokens[record_id]
                matched = sum(w for t, w in weight.items() if t in counts)
                if self.embedder is None:
                    if matched == 0:
                        continue
                    score = matched * (0.75 + 0.5 * record.importance)
                    if score >= (0.5 if min_score is None else min_score):
                        scored.append((score, record.created, record))
                    continue
                soft = sum(w for t, w in expansion.items() if t in counts)
                lexical = min(1.0, (matched + soft) / weight_total)
                vector = vectors.get(record_id)
                meaning = 0.0
                if vector is not None and query_vector is not None:
                    meaning = min(1.0, max(0.0, (cosine(query_vector, vector) - floor) / span))
                relevance = 1 - (1 - lexical) * (1 - meaning)   # either signal can surface a memory
                score = relevance * (0.75 + 0.15 * record.retention(now) + 0.1 * record.importance)
                if record.archived:
                    score *= 0.7
                if score >= (0.12 if min_score is None else min_score):
                    scored.append((score, record.created, record))

            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            hits = []
            for score, _, record in scored[:limit]:
                record.score = score
                if touch:
                    record.access_count += 1
                    record.last_access = now
                hits.append(record)
            if hits and touch:
                self._save(*hits)
            return hits

    def _expand(self, query: str, total: int) -> dict[str, float]:
        """Soft query terms: CJK characters, English stems and word-vector neighbours, with weights."""
        terms: dict[str, float] = {}

        def idf(token: str) -> float:
            return math.log(1 + total / self._df[token]) if self._df[token] else 0.0

        for token in char_tokens(query):
            terms[token] = max(terms.get(token, 0.0), 0.35 * idf(token))
        words = [w for w in _WORD.findall(query.lower()) if len(w) >= 3]
        for word in words:
            token = f"s:{stem(word)}"
            terms[token] = max(terms.get(token, 0.0), 0.8 * idf(token))
        for word, near in self.embedder.neighbors(words).items():
            for neighbour, distance in near:
                closeness = max(0.0, 1.0 - distance)  # NLEmbedding distances: ~0.6 close .. 1.0 unrelated
                token = f"s:{stem(neighbour.lower())}"
                if closeness > 0.05:
                    terms[token] = max(terms.get(token, 0.0), min(0.7, 2.0 * closeness) * idf(token))
        return terms

    ASSOCIATE_KINDS = ("note", "fact", "summary", "preference")

    def associations(self, recent_hours: float = 48.0, limit: int = 12, pool: int = 400,
                     exclude: set[str] | frozenset[str] = frozenset(),
                     kinds: tuple[str, ...] = ASSOCIATE_KINDS) -> list[dict]:
        """Pairs of memories that mean something alike but share few words (M30, the subconscious): a
        recent memory and another one, in the same vector space, ranked by meaning x (1 - shared words).
        Nothing without vectors. ``exclude`` holds pair keys ("a-b", a < b) already thought over. Only
        Aether's own notes by default (readings, games, programs, quizzes, lessons), not conversations.

        The vectors are centred first (the mean of the pool taken away): Apple's Chinese embedding puts any
        two Chinese sentences at a cosine of 0.85 or more, so raw, every pair looked alike (12-09).

        The data is copied under the lock and compared outside it, so searches are not held up."""
        if self.embedder is None:
            return []
        with self._lock:
            now = self.clock()
            alive = sorted((r for r in self._records.values() if not r.archived and r.kind in kinds),
                           key=lambda r: r.created)[-pool:]
            fresh = [r for r in alive if now - r.created < recent_hours * 3600]
            fresh_ids = {r.id for r in fresh}
            words = {r.id: set(self._tokens[r.id]) for r in alive}
            vectors = {space: {r.id: list(v[r.id]) for r in alive if r.id in v} for space, v in self._vectors.items()}
        for space, table in vectors.items():
            if len(table) >= 3:
                mean = [sum(column) / len(table) for column in zip(*table.values())]
                for record_id, vec in table.items():
                    centred = [x - m for x, m in zip(vec, mean)]
                    norm = math.sqrt(sum(x * x for x in centred)) or 1.0
                    table[record_id] = [x / norm for x in centred]
        # 12-13: "b in fresh" compared whole records (dataclass __eq__, 12 million calls, two thirds of the
        # time); with launchd's Background process type the scan passed 30 s and held Memory and Drives up
        # every 10 minutes from 03:42. Ids in a set, and titles found once per record.
        titles = {r.id: _titles(r.text) for r in alive}
        pairs: dict[str, dict] = {}
        for a in fresh:
            for b in alive:
                if a.id == b.id or (b.id in fresh_ids and b.id < a.id):
                    continue
                key = f"{min(a.id, b.id)}-{max(a.id, b.id)}"
                if key in exclude or key in pairs:
                    continue
                meaning = 0.0
                for table in vectors.values():
                    if a.id in table and b.id in table:
                        meaning = max(meaning, cosine(table[a.id], table[b.id]))
                if meaning < 0.3:
                    continue
                union = words[a.id] | words[b.id]
                shared = len(words[a.id] & words[b.id]) / len(union) if union else 1.0
                if shared > 0.5:  # the same thing told twice is not an association
                    continue
                if titles[a.id] & titles[b.id]:  # two parts of one book go together anyway
                    continue
                first, second = sorted((a, b), key=lambda r: r.created)
                pairs[key] = {"key": key, "meaning": round(meaning, 3), "shared": round(shared, 3),
                              "days_apart": round(abs(a.created - b.created) / DAY, 2),
                              "a": {"id": first.id, "kind": first.kind, "text": first.text[:600],
                                    "created": first.created},
                              "b": {"id": second.id, "kind": second.kind, "text": second.text[:600],
                                    "created": second.created}}
        ranked = sorted(pairs.values(), key=lambda p: p["meaning"] * (1 - p["shared"]), reverse=True)
        return ranked[:limit]

    def set_keys(self, record_id: int, keys: str) -> None:
        """Elaborative encoding: extra index terms for a memory (e.g. synonyms, the other language)."""
        with self._lock:
            record = self._records[record_id]
            record.keys = keys.strip()[:400]
            self.conn.execute("UPDATE memories SET keys = ? WHERE id = ?", (record.keys, record_id))
            self.conn.commit()
            self._index(record)

    def unencoded(self, limit: int = 5) -> list[MemoryRecord]:
        """Memories worth encoding that have no index terms yet: semantic ones, or important episodes."""
        with self._lock:
            pool = [r for r in self._records.values() if not r.keys and not r.archived
                    and (r.tier == "semantic" or r.importance >= 0.5)]
            return sorted(pool, key=lambda r: -r.created)[:limit]

    def unrecalled(self, older_than_days: float = 7.0) -> list[MemoryRecord]:
        """Live episodes nobody has needed since they were stored, at least this old (M13's negatives)."""
        with self._lock:
            cutoff = self.clock() - older_than_days * DAY
            return [r for r in self._records.values()
                    if r.tier == "episodic" and not r.archived and r.access_count == 0 and r.created < cutoff]

    def recent(self, limit: int = 10, *, deep: bool = False) -> list[MemoryRecord]:
        with self._lock:
            pool = [r for r in self._records.values() if deep or not r.archived]
            return sorted(pool, key=lambda r: r.created, reverse=True)[:limit]

    def timeline(self, start: float, end: float, limit: int = 50) -> list[MemoryRecord]:
        """What happened between ``start`` and ``end`` (archived episodes included), oldest first."""
        with self._lock:
            pool = [r for r in self._records.values() if start <= r.created < end]
            return sorted(pool, key=lambda r: r.created)[:limit]

    # ------------------------------------------------------------------
    # Upkeep: forgetting and consolidation
    # ------------------------------------------------------------------

    def forget(self, threshold: float = 0.05) -> list[int]:
        """Archive episodes that faded: low retention, low importance, never recalled."""
        with self._lock:
            now = self.clock()
            faded = [r for r in self._records.values()
                     if not r.archived and r.tier == "episodic" and r.importance < 0.4 and r.access_count == 0
                     and r.retention(now) < threshold]
            for record in faded:
                record.archived = True
            if faded:
                self._save(*faded)
            return [r.id for r in faded]

    def consolidate(self, summarize: Callable[[list[str]], str] | None = None, *, older_than_days: float = 2.0,
                    min_group: int = 4, max_groups: int = 3) -> list[MemoryRecord]:
        """Compress each old day of episodes into one semantic summary; archive the episodes."""
        with self._lock:
            cutoff = self.clock() - older_than_days * DAY
            days: dict[str, list[MemoryRecord]] = {}
            for record in self._records.values():
                if record.tier == "episodic" and not record.archived and record.created < cutoff:
                    days.setdefault(time.strftime("%Y-%m-%d", time.localtime(record.created)), []).append(record)
            groups = [sorted(g, key=lambda r: r.created) for _, g in sorted(days.items()) if len(g) >= min_group]
        summaries = []
        for group in groups[:max_groups]:
            # semantic extraction: what the user said about themselves becomes a memory of its own,
            # instead of a clause in a day's summary
            promoted = [r for r in group if r.importance >= PROMOTE]
            for episode in promoted:
                with self._lock:
                    self.store(said_by_user(episode.text), kind="fact", source="Memory.Consolidate",
                               importance=episode.importance, created=episode.created, summary_of=[episode.id])
            group_rest = [r for r in group if r.importance < PROMOTE] or group
            texts = [r.text for r in group_rest]
            summary = (summarize(texts) if summarize else "") or extractive_summary(group_rest)
            day = time.strftime("%Y-%m-%d", time.localtime(group[0].created))
            with self._lock:
                record = self.store(f"[{day}] {summary.strip()}", kind="summary", source="Memory.Consolidate",
                                    importance=max(r.importance for r in group), created=group[-1].created,
                                    summary_of=[r.id for r in group_rest])
                for episode in group:
                    episode.archived = True
                self._save(*group)
            summaries.append(record)
        return summaries

    def stats(self) -> dict:
        with self._lock:
            records = list(self._records.values())
            now = self.clock()
            live = [r for r in records if not r.archived]
            return {
                "total": len(records), "archived": len(records) - len(live),
                "episodic": sum(r.tier == "episodic" for r in live), "semantic": sum(r.tier == "semantic" for r in live),
                "summaries": sum(r.kind == "summary" for r in records),
                "with_vectors": len(set(self._vectors.get("en", {})) | set(self._vectors.get("cjk", {}))),
                "mean_retention": round(sum(r.retention(now) for r in live) / len(live), 3) if live else 0.0,
                "vectors": bool(self.embedder and self.embedder.spaces),
            }

    def digest(self) -> dict:
        """A fingerprint of every memory (M14): signed into the life log as provenance."""
        import hashlib
        with self._lock:
            h = hashlib.sha256()
            for record in sorted(self._records.values(), key=lambda r: r.id):
                h.update(f"{record.id}\x00{record.kind}\x00{int(record.archived)}\x00{record.text}\x01".encode())
            return {"digest": h.hexdigest(), "records": len(self._records)}

    def close(self) -> None:
        if self.embedder is not None:
            self.embedder.close()
        self.conn.close()


PROMOTE = 0.5
_SAID = re.compile(r"^(User|[^:\n]{1,40} \(visitor\)):\s*(.*?)\s*→\s*Aether:", re.DOTALL)


_TITLE = re.compile(r"[《«]([^》»]{1,120})[》»]")


def _titles(text: str) -> set[str]:
    return set(_TITLE.findall(text))


def said_by_user(text: str) -> str:
    """What was said, as a memory of its own. A visitor's words keep the visitor's name (M30): they are not
    something the user said about themselves."""
    match = _SAID.match(text)
    if not match:
        return text
    said = match.group(2).strip()
    return said if match.group(1) == "User" else f"{match.group(1).removesuffix(' (visitor)')} (a visitor) said: {said}"


def extractive_summary(group: list[MemoryRecord], keep: int = 4) -> str:
    """No-LLM compression: the most important episodes of the group, in order, trimmed."""
    best = sorted(group, key=lambda r: (r.importance, r.access_count, len(r.text)), reverse=True)[:keep]
    chosen = sorted(best, key=lambda r: r.created)
    parts = [r.text if len(r.text) <= 160 else r.text[:157] + "..." for r in chosen]
    rest = len(group) - len(chosen)
    return " / ".join(parts) + (f" (+{rest} more)" if rest > 0 else "")
