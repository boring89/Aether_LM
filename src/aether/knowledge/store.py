"""The knowledge map (M31): the concepts Aether met and how they connect.

Reading, looking, drawing, making and experimenting each leave a few *concepts* (short names) and *links*
between them (``A | relation | B``). They are not taken while Aether is awake: what it did waits in a
queue, and in its sleep the model names the concepts and links of a few things at once (the ``map`` step of
the sleep), much as a day is sorted at night.

An SQLite file, ``mind/knowledge.db``:

- ``concepts``: a name (as first met) and its key (lower case, without a parenthesised gloss, so that
  "心輸出量 (cardiac output)" and "心輸出量" are one concept);
- ``mentions``: where a concept came from (what it was doing, the title, when);
- ``links``: two concepts, the relation, how often it was seen.

The map is only what the model said it saw, so it can be wrong; it is a guide to what Aether has met, not a
source of facts.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from ..dbutil import close_when_idle

SCHEMA = """
CREATE TABLE IF NOT EXISTS concepts (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    first REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS mentions (
    concept INTEGER NOT NULL REFERENCES concepts(id),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    time REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS mentions_concept ON mentions(concept);
CREATE TABLE IF NOT EXISTS links (
    a INTEGER NOT NULL REFERENCES concepts(id),
    b INTEGER NOT NULL REFERENCES concepts(id),
    relation TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    last REAL NOT NULL,
    PRIMARY KEY (a, b)
);
"""

MAX_NAME = 40


def key_of(name: str) -> str:
    """One key for the spellings of one concept: no gloss in brackets, no quotes, lower case, single spaces."""
    name = re.sub(r"[(（][^)）]*[)）]", "", name)
    name = re.sub(r"[《》「」『』\"'`*_#]", "", name)
    return re.sub(r"\s+", " ", name).strip(" .,;:，。；：、-").lower()[:MAX_NAME]


def clean_name(name: str) -> str:
    name = re.sub(r"[《》「」『』\"`*_#]", "", name)
    return re.sub(r"\s+", " ", name).strip(" .,;:，。；：、-")[:MAX_NAME + 30]


class KnowledgeMap:
    def __init__(self, path: Path | str, clock=time.time, readonly: bool = False):
        """``readonly``: for onlookers (the dashboard), who never write; the file must exist."""
        self.path, self.clock = str(path), clock
        self._lock = threading.Lock()
        if readonly:
            self.conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False, timeout=2)
        else:
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if not readonly:
            self.conn.executescript(SCHEMA)

    def close(self) -> None:
        # 12-13: never under a query another thread is still running (see dbutil.close_when_idle)
        close_when_idle(self.conn, self._lock)

    # ------------------------------------------------------------------ filling

    def _concept(self, name: str, now: float) -> int | None:
        key = key_of(name)
        if len(key) < 2 and not re.search(r"[一-鿿]", key):
            return None
        row = self.conn.execute("SELECT id FROM concepts WHERE key = ?", (key,)).fetchone()
        if row:
            return row[0]
        return self.conn.execute("INSERT INTO concepts (key, name, first) VALUES (?, ?, ?)",
                                 (key, clean_name(name), now)).lastrowid

    def add(self, kind: str, title: str, concepts: list[str], links: list[tuple[str, str, str]] = (),
            when: float | None = None) -> dict:
        """Concepts and links met in one thing Aether did; how many were new."""
        now = when if when is not None else self.clock()
        new_concepts = new_links = 0
        with self._lock:
            before = self.conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0]
            ids = {}
            for name in list(concepts) + [n for a, _, b in links for n in (a, b)]:
                if key_of(name) not in ids:
                    cid = self._concept(name, now)
                    if cid is not None:
                        ids[key_of(name)] = cid
            for name in concepts:
                if key_of(name) in ids:
                    self.conn.execute("INSERT INTO mentions (concept, kind, title, time) VALUES (?, ?, ?, ?)",
                                      (ids[key_of(name)], kind[:20], title[:200], now))
            for a, relation, b in links:
                ia, ib = ids.get(key_of(a)), ids.get(key_of(b))
                if ia is None or ib is None or ia == ib:
                    continue
                ia, ib = min(ia, ib), max(ia, ib)
                cursor = self.conn.execute("UPDATE links SET count = count + 1, last = ?, relation = ? "
                                           "WHERE a = ? AND b = ?", (now, relation[:60], ia, ib))
                if not cursor.rowcount:
                    self.conn.execute("INSERT INTO links (a, b, relation, last) VALUES (?, ?, ?, ?)",
                                      (ia, ib, relation[:60], now))
                    new_links += 1
            new_concepts = self.conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0] - before
            self.conn.commit()
        return {"concepts": new_concepts, "links": new_links}

    # ------------------------------------------------------------------ reading

    def find(self, query: str, limit: int = 3) -> list[sqlite3.Row]:
        """Concepts named in ``query`` (the longest names first), else concepts whose name contains it."""
        key = key_of(query)
        if not key:
            return []
        with self._lock:
            exact = self.conn.execute("SELECT * FROM concepts WHERE key = ?", (key,)).fetchall()
            if exact:
                return exact
            inside = self.conn.execute(
                "SELECT * FROM concepts WHERE length(key) >= 2 AND instr(?, key) > 0 ORDER BY length(key) DESC LIMIT ?",
                (key, limit)).fetchall()
            if inside:
                return inside
            return self.conn.execute("SELECT * FROM concepts WHERE key LIKE ? ORDER BY length(key) LIMIT ?",
                                     (f"%{key}%", limit)).fetchall()

    def neighbours(self, concept_id: int, limit: int = 12) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT c.name, l.relation, l.count, (l.a = ?) AS forward FROM links l "
                "JOIN concepts c ON c.id = CASE WHEN l.a = ? THEN l.b ELSE l.a END "
                "WHERE l.a = ? OR l.b = ? ORDER BY l.count DESC, l.last DESC LIMIT ?",
                (concept_id, concept_id, concept_id, concept_id, limit)).fetchall()
        return [{"name": r["name"], "relation": r["relation"], "count": r["count"]} for r in rows]

    def sources(self, concept_id: int, limit: int = 6) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT kind, title, MAX(time) AS time FROM mentions WHERE concept = ? "
                                     "GROUP BY kind, title ORDER BY time DESC LIMIT ?", (concept_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def about(self, query: str, limit: int = 3) -> list[dict]:
        """What the map holds about the concepts ``query`` names: their links and where they came from."""
        return [{"name": c["name"], "links": self.neighbours(c["id"]), "from": self.sources(c["id"])}
                for c in self.find(query, limit)]

    def graph(self, limit: int = 60) -> dict:
        """The best-connected concepts and the links among them (for the dashboard)."""
        with self._lock:
            nodes = self.conn.execute(
                "SELECT c.id, c.name, (SELECT COUNT(*) FROM mentions m WHERE m.concept = c.id) AS mentions, "
                "(SELECT COUNT(*) FROM links l WHERE l.a = c.id OR l.b = c.id) AS degree "
                "FROM concepts c ORDER BY degree * 2 + mentions DESC, c.first DESC LIMIT ?", (limit,)).fetchall()
            ids = [n["id"] for n in nodes]
            marks = ",".join("?" * len(ids)) or "NULL"
            edges = self.conn.execute(f"SELECT a, b, relation, count FROM links WHERE a IN ({marks}) "
                                      f"AND b IN ({marks})", ids + ids).fetchall()
        return {"nodes": [dict(n) for n in nodes], "edges": [dict(e) for e in edges]}

    def stats(self) -> dict:
        with self._lock:
            concepts = self.conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0]
            links = self.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0]
            things = self.conn.execute("SELECT COUNT(DISTINCT kind || title) FROM mentions").fetchone()[0]
        return {"concepts": concepts, "links": links, "things": things}


MAP_PROMPT = """You are Aether, asleep, sorting what you met. For each numbered thing below, name its 2 to 5 key
concepts: short noun phrases in Traditional Chinese (add the English term in brackets only for a technical
term), the things themselves, not words like "文章" or "內容". Then the links you see between concepts,
within one thing or across things: only real, plain relations.

Answer only with lines like these:
1: 法蘭克-史塔林定律; 心輸出量; 心肌
2: 克洛德科; 波蘭; 黃昏街景
LINK: 法蘭克-史塔林定律 | 解釋 | 心輸出量
LINK: 心肌 | 收縮產生 | 心輸出量"""


def parse_map(text: str, count: int) -> tuple[dict[int, list[str]], list[tuple[str, str, str]]]:
    """The concepts per numbered thing and the links of a ``MAP_PROMPT`` reply; anything else is ignored."""
    concepts: dict[int, list[str]] = {}
    links: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        line = line.strip().lstrip("-*• ").strip()
        link = re.match(r"LINK\s*[:：]\s*(.+?)\s*[|｜]\s*(.+?)\s*[|｜]\s*(.+)$", line, re.I)
        if link:
            a, relation, b = (clean_name(part) for part in link.groups())
            if key_of(a) and key_of(b) and key_of(a) != key_of(b):
                links.append((a, relation[:60], b))
            continue
        item = re.match(r"(?:ITEM\s*)?(\d+)\s*[:：.)]\s*(.+)$", line, re.I)
        if item and 1 <= int(item.group(1)) <= count:
            names = [clean_name(n) for n in re.split(r"[;；、,，]", item.group(2))]
            concepts[int(item.group(1))] = [n for n in names if key_of(n)][:6]
    return concepts, links[:3 * count + 6]
