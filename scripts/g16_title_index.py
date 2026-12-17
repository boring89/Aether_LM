"""Build the library's title index on the G16 (12-17, step 2 of the library retrieval plan).

Runs on the G16 as the user ych, with numpy unpacked in ~/retrieval/pylib (no pip there, no sudo):

    PYTHONPATH=~/retrieval/pylib python3 g16_title_index.py titles.tsv.gz index/

titles.tsv.gz holds "id<TAB>lang<TAB>title" lines, exported from the Mac's library.db. Each shard of SHARD titles
is embedded through the CPU embedding server (bge-m3 on 127.0.0.1:8082), normalised, and saved as float16 with
its ids. Shards already written are skipped, so the job can be stopped and started again at any time.
"""

from __future__ import annotations

import gzip
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

URL = "http://127.0.0.1:8082/v1/embeddings"
SHARD = 16384
BATCH = 256


def embed(texts: list[str]) -> np.ndarray:
    body = json.dumps({"input": texts}).encode()
    for attempt in range(5):
        try:
            req = urllib.request.Request(URL, body, {"Content-Type": "application/json"})
            data = json.load(urllib.request.urlopen(req, timeout=600))["data"]
            return np.array([d["embedding"] for d in sorted(data, key=lambda d: d["index"])], dtype=np.float32)
        except Exception as e:  # noqa: BLE001 - the server may be restarting
            print(f"retry {attempt + 1}: {e}", flush=True)
            time.sleep(30 * (attempt + 1))
    raise SystemExit("the embedding server does not answer")


def main(titles: str, out: str) -> None:
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    with gzip.open(titles, "rt", encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t", 2)
            if len(parts) == 3 and parts[2].strip():
                rows.append((int(parts[0]), parts[2].strip()))
    shards = (len(rows) + SHARD - 1) // SHARD
    print(f"{len(rows)} titles, {shards} shards", flush=True)
    start = time.time()
    done = 0
    for s in range(shards):
        path = out_dir / f"shard_{s:05d}.npz"
        if path.exists():
            continue
        part = rows[s * SHARD:(s + 1) * SHARD]
        vecs = np.concatenate([embed([t for _, t in part[i:i + BATCH]]) for i in range(0, len(part), BATCH)])
        vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-12
        tmp = path.with_suffix(".tmp.npz")
        np.savez(tmp, ids=np.array([i for i, _ in part], dtype=np.int64), vecs=vecs.astype(np.float16))
        tmp.rename(path)
        done += len(part)
        rate = done / (time.time() - start)
        left = sum(len(rows[k * SHARD:(k + 1) * SHARD]) for k in range(s + 1, shards)) / max(rate, 1e-9)
        print(f"shard {s + 1}/{shards}: {rate:.0f} titles/s, about {left / 3600:.1f} h left", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
