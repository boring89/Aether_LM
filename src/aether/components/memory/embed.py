"""Sentence vectors from macOS's on-device NaturalLanguage models (M12).

``Embedder`` runs the ``aether-embed`` Swift helper as one long-lived
process. It returns up to two vectors per text, in two separate spaces:
``en`` (Apple's English sentence embedding) and ``cjk`` (the Chinese
contextual embedding, mean-pooled). A query is compared with memories in
the space of its own language. Without swiftc or the models, ``embed``
returns {} and memory falls back to keyword search.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
from operator import mul
from pathlib import Path

SOURCE = Path(__file__).with_name("embed.swift")
log = logging.getLogger("aether.memory.embed")


def cosine(a, b) -> float:
    return _sumprod(a, b)  # both are L2-normalised


_sumprod = getattr(__import__("math"), "sumprod", lambda a, b: sum(map(mul, a, b)))  # 3.3x faster (3.12)


def has_cjk(text: str) -> bool:
    return any("㐀" <= ch <= "鿿" for ch in text)


def space_of(text: str) -> str:
    return "cjk" if has_cjk(text) else "en"


class Embedder:

    def __init__(self, binary: Path | None = None, timeout: float = 10.0):
        if binary is None:
            from aether.config.settings import DATA_DIR
            binary = DATA_DIR / "bin" / "aether-embed"
        self.binary = Path(binary)
        self.timeout = timeout
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._broken = False
        self.spaces: dict[str, bool] = {}

    def _ensure(self) -> subprocess.Popen | None:
        if self._broken:
            return None
        if self._process is not None and self._process.poll() is None:
            return self._process
        try:
            if not self.binary.exists() or self.binary.stat().st_mtime < SOURCE.stat().st_mtime:
                if shutil.which("swiftc") is None:
                    raise OSError("swiftc not found")
                self.binary.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(self.binary)], check=True,
                               capture_output=True, timeout=300)
            self._process = subprocess.Popen([str(self.binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, text=True, bufsize=1)
            ready = json.loads(self._process.stdout.readline() or "{}")
            self.spaces = {k: bool(ready.get(k)) for k in ("en", "cjk")}
            return self._process
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            log.warning("no sentence vectors (%s); memory search stays lexical", exc)
            self._broken = True
            return None

    def embed(self, text: str) -> dict[str, list[float]]:
        """{"en": [...], "cjk": [...]} (either may be missing); {} if unavailable."""
        with self._lock:
            process = self._ensure()
            if process is None:
                return {}
            try:
                process.stdin.write(json.dumps({"text": text}) + "\n")
                process.stdin.flush()
                reply = json.loads(process.stdout.readline() or "{}")
            except (OSError, ValueError) as exc:
                log.warning("embedder failed: %s", exc)
                self.close()
                return {}
        return {space: vector for space, vector in reply.items() if space in ("en", "cjk") and vector}

    def neighbors(self, words: list[str], k: int = 6) -> dict[str, list[tuple[str, float]]]:
        """Nearest English words with their distance (smaller is closer); {} if unavailable."""
        if not words:
            return {}
        with self._lock:
            process = self._ensure()
            if process is None:
                return {}
            try:
                process.stdin.write(json.dumps({"neighbors": words, "k": k}) + "\n")
                process.stdin.flush()
                reply = json.loads(process.stdout.readline() or "{}")
            except (OSError, ValueError):
                self.close()
                return {}
        return {w: [(n, float(d)) for n, d in pairs] for w, pairs in reply.get("neighbors", {}).items()}

    def close(self) -> None:
        if self._process is not None:
            try:
                self._process.stdin.close()
                self._process.wait(2)
            except (OSError, subprocess.SubprocessError):
                self._process.kill()
            self._process = None
