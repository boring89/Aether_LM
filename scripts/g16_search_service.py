"""Library retrieval: the title-index service on the G16 (CPU only, no sudo).

    cd ~/retrieval && PYTHONPATH=~/retrieval/pylib setsid nohup python3 g16_search_service.py titles.tsv.gz index \
        > service.log 2>&1 &

Loads the title index once and answers on 127.0.0.1:8084 (reached from the Mac through the SSH tunnel):
  GET  /health        → {"status": "ok", "titles": N}
  POST /near {"query": str, "top": int ≤ 100} → {"near": [[id, cosine], ...]}
Embedding goes through bge-m3 on 127.0.0.1:8082. Reranking is the Mac's job, through 8083 and the tunnel.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from g16_title_search import load, near

PORT = 8084


def main(titles: str, folder: str) -> None:
    _names, ids, vecs = load(titles, folder)
    count = len(ids)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"status": "ok", "titles": count})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/near":
                return self._send(404, {"error": "not found"})
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 65536)))
                query = str(body["query"])[:1000]
                top = max(1, min(int(body.get("top") or 40), 100))
                return self._send(200, {"near": near(query, ids, vecs, top)})
            except Exception as exc:  # noqa: BLE001 - a bad request must not stop the service
                return self._send(400, {"error": str(exc)[:200]})

        def log_message(self, *args):
            pass

    print(f"serving {count} titles on 127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
