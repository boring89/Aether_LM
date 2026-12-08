"""Simplified to Traditional Chinese with macOS's own ICU transform (``hant.swift``), built on first use."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from ..config.settings import DATA_DIR

SOURCE = Path(__file__).with_name("hant.swift")
BINARY = DATA_DIR / "bin" / "aether-hant"


def available() -> bool:
    if BINARY.exists() and BINARY.stat().st_mtime >= SOURCE.stat().st_mtime:
        return True
    if shutil.which("swiftc") is None:
        return False
    BINARY.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(BINARY)], capture_output=True, timeout=300)
    return done.returncode == 0


def to_hant(texts: list[str]) -> list[str]:
    """The texts in Traditional characters; unchanged if the helper cannot be built."""
    if not texts or not available():
        return texts
    data = "\0".join(t.replace("\0", "") for t in texts).encode()
    out = subprocess.run([str(BINARY)], input=data, capture_output=True, timeout=600).stdout.decode()
    converted = out.split("\0")[:len(texts)]
    return converted if len(converted) == len(texts) else texts
