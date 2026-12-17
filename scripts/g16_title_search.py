"""Library retrieval step 2: search the title index on the G16 (CPU only).

    PYTHONPATH=~/retrieval/pylib python3 g16_title_search.py titles.tsv.gz index/ "query" [...]

The query is embedded through bge-m3 (127.0.0.1:8082). The nearest TOP titles by cosine are then reranked by
bge-reranker-v2-m3 (127.0.0.1:8083). Prints id, lang, title, cosine and rerank score.
"""

from __future__ import annotations

import gzip
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

EMBED = "http://127.0.0.1:8082/v1/embeddings"
RERANK = "http://127.0.0.1:8083/v1/rerank"
TOP = 40


def post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=120))


def load(titles: str, folder: str):
    names = {}
    with gzip.open(titles, "rt", encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t", 2)
            if len(parts) == 3:
                names[int(parts[0])] = (parts[1], parts[2])
    ids, vecs = [], []
    for shard in sorted(Path(folder).glob("shard_*.npz")):
        with np.load(shard) as z:
            ids.append(z["ids"])
            vecs.append(z["vecs"])
    return names, np.concatenate(ids), np.concatenate(vecs)


def search(query: str, names, ids, vecs, k: int = 8) -> list[dict]:
    q = np.asarray(post(EMBED, {"input": [query]})["data"][0]["embedding"], dtype=np.float32)
    q /= np.linalg.norm(q) or 1.0
    scores = vecs @ q.astype(np.float16)
    near = np.argpartition(-scores, TOP)[:TOP]
    near = near[np.argsort(-scores[near])]
    found = [{"id": int(ids[i]), "lang": names[int(ids[i])][0], "title": names[int(ids[i])][1],
              "cos": round(float(scores[i]), 3)} for i in near]
    ranked = post(RERANK, {"query": query, "documents": [f["title"] for f in found]})["results"]
    for r in ranked:
        found[r["index"]]["rerank"] = round(float(r["relevance_score"]), 3)
    return sorted(found, key=lambda f: -f.get("rerank", -99))[:k]


def near(query: str, ids, vecs, top: int = TOP) -> list[list]:
    """The ``top`` nearest titles by cosine alone, as [id, cosine] (for the Mac's hybrid search)."""
    q = np.asarray(post(EMBED, {"input": [query]})["data"][0]["embedding"], dtype=np.float32)
    q /= np.linalg.norm(q) or 1.0
    scores = vecs @ q.astype(np.float16)
    best = np.argpartition(-scores, top)[:top]
    return [[int(ids[i]), round(float(scores[i]), 3)] for i in best[np.argsort(-scores[best])]]


def main(titles: str, folder: str, queries: list[str]) -> None:
    t = time.time()
    names, ids, vecs = load(titles, folder)
    if queries and queries[0] == "--near":
        print(json.dumps({q: near(q, ids, vecs) for q in queries[1:]}, ensure_ascii=False))
        return
    print(f"loaded {len(ids)} titles in {time.time() - t:.0f} s")
    for query in queries:
        t = time.time()
        hits = search(query, names, ids, vecs)
        print(f"\n{query}  ({time.time() - t:.1f} s)")
        for h in hits:
            print(f"  {h['rerank']:7.3f} {h['cos']:.3f} {h['lang']} {h['title']}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
