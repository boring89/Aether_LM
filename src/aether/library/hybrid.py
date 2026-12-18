"""Library retrieval step 2 (12-18): hybrid search. Candidates are the nearest titles by meaning (bge-m3, the
title index on the G16) and the library's own FTS hits. All are reranked by bge-reranker-v2-m3 on title plus
opening text. Both servers run on the G16's CPU and are reached through the SSH tunnel (no port opened, no sudo).

It only ever adds: when the G16 or the tunnel is away, or the reranker finds nothing good, the plain FTS result is
returned. After a failure it waits BACKOFF seconds before trying again, so a missing G16 costs one timeout.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request

NEAR_URL = "http://127.0.0.1:18084/near"
RERANK_URL = "http://127.0.0.1:18083/v1/rerank"
NEAR = 20  # 12-18: 20+10 candidates at 300 chars rerank in 9–15 s on 16 CPU threads; 40+20 at 400 took 38 s
FTS = 10
LEAD = 300
GOOD = -3.0     # a rerank score below this is not about the query (the whale test: all below −5)
BACKOFF = 300.0


def _post(url: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, json.dumps(body, ensure_ascii=False).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # 127.0.0.1 only: the tunnel's end
        return json.load(r)


class Hybrid:
    def __init__(self, near_url: str = NEAR_URL, rerank_url: str = RERANK_URL, timeout: float = 25.0,
                 post=_post, clock=time.monotonic):
        self.near_url, self.rerank_url, self.timeout = near_url, rerank_url, timeout
        self.post, self.clock = post, clock
        self.down_until = 0.0
        self.lock = threading.Lock()
        self.last = ""  # what the last search did, for the log and the tests

    def search(self, store, query: str, lang: str | None, limit: int) -> list[dict]:
        plain = store.search(query, lang, max(limit, FTS))
        if self.clock() < self.down_until:
            self.last = "away"
            return plain[:limit]
        try:
            near = [int(i) for i, _ in self.post(self.near_url, {"query": query, "top": NEAR}, self.timeout)["near"]]
            ids = list(dict.fromkeys([h["id"] for h in plain] + near))
            docs = [d for d in store.leads(ids, LEAD) if not lang or d["lang"] == lang]
            if not docs:
                self.last = "nothing"
                return plain[:limit]
            ranked = self.post(self.rerank_url, {"query": query, "documents": [
                f"{d['title']}\n{d['lead']}" for d in docs]}, self.timeout)["results"]
        except Exception as exc:  # noqa: BLE001 - the G16 away, the tunnel down, a bad answer: FTS alone
            with self.lock:
                self.down_until = self.clock() + BACKOFF
            self.last = f"failed: {type(exc).__name__}"
            return plain[:limit]
        scored = sorted(((float(r["relevance_score"]), docs[int(r["index"])]) for r in ranked),
                        key=lambda p: -p[0])
        good = [dict({k: v for k, v in d.items() if k != "lead"}, score=round(s, 2)) for s, d in scored if s >= GOOD]
        if not good:
            self.last = "none good"
            return plain[:limit]
        self.last = "hybrid"
        return good[:limit]
