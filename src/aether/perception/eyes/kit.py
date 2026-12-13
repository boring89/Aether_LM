"""The eyes' Swift helper (eyes.swift), built and run as the vision and motion helpers are (M40, 12-13).

It is compiled with the Command Line Tools' swiftc into its own binary (``settings.EYES_BIN``), rebuilt by
``ensure`` when the source is newer: the daemon calls it in the background at start (``Eyes.start``). 12-13
(review): a verb never compiles. A newer eyes.swift merged into the live checkout mid-run makes ``ready`` false,
so the desk steps back to M39's reader until the next restart builds it off the action path. Nothing is
downloaded: Vision's text recognizer and feature prints ship with the OS. Frames reach the helper as files in a
private temporary folder that lives as long as the kit.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from ..vision import PerceptionError

SOURCE = Path(__file__).resolve().parent.parent / "eyes.swift"
VERSION = 1  # eyes.swift's VERSION: recorded parses of another version are re-recorded


def default_binary() -> Path:
    from aether.config.settings import EYES_BIN

    return Path(EYES_BIN)


class EyesKit:
    _lock = threading.Lock()

    def __init__(self, binary: Path | None = None, timeout: float = 15.0):
        self.binary = Path(binary or default_binary())
        self.timeout = timeout
        self._tmp: Path | None = None

    @staticmethod
    def available() -> bool:
        return shutil.which("swiftc") is not None or Path("/usr/bin/swiftc").exists()

    def ready(self) -> bool:
        """Built and up to date, so a call will not compile first (12-13: a compile is never on the open path)."""
        return self.binary.exists() and self.binary.stat().st_mtime >= SOURCE.stat().st_mtime

    def ensure(self) -> Path:
        with self._lock:
            if self.ready():
                return self.binary
            self.binary.parent.mkdir(parents=True, exist_ok=True)
            built = subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(self.binary)],
                                   capture_output=True, text=True, timeout=600)
            if built.returncode != 0:
                raise PerceptionError("BUILD_FAILED", built.stderr.strip()[-500:])
            return self.binary

    def _run(self, *args: str) -> dict:
        binary = self.binary if self.binary.exists() else self.ensure()   # never a compile once built (12-13)
        try:
            done = subprocess.run([str(binary), *args], capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise PerceptionError("TIMEOUT", f"the eyes took longer than {self.timeout:.0f}s") from exc
        if done.returncode != 0:
            raise PerceptionError("EYES_FAILED", done.stderr.strip()[-300:])
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise PerceptionError("BAD_OUTPUT", f"the eyes said something unreadable: {exc}") from exc

    # --- frames as files ---

    def _dir(self) -> Path:
        if self._tmp is None or not self._tmp.exists():
            self._tmp = Path(tempfile.mkdtemp(prefix="aether-eyes-"))  # 0700: only this user
        return self._tmp

    def _file(self, data: bytes, suffix: str = ".png") -> Path:
        path = self._dir() / f"{uuid.uuid4().hex}{suffix}"
        path.write_bytes(data)
        return path

    def close(self) -> None:
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None

    # --- the verbs ---

    def parse_file(self, path: str | Path, prev: str | Path | None = None, skip: tuple[str, ...] = (),
                   prints: int = 16, langs: tuple[str, ...] = ("en-US", "zh-Hant")) -> dict:
        """One frame measured: OCR lines with word boxes, edges, flats, rules, rects, candidates with dHashes and
        feature prints, and the difference from ``prev`` (M39's OCR languages and threshold)."""
        args = ["parse", str(path), "--langs", ",".join(langs), "--prints", str(int(prints))]
        if prev is not None:
            args += ["--prev", str(prev)]
        skip_file = None
        if skip:
            skip_file = self._file("\n".join(skip).encode(), ".txt")
            args += ["--skip", str(skip_file)]
        try:
            return self._run(*args)
        finally:
            if skip_file is not None:
                skip_file.unlink(missing_ok=True)

    def parse(self, png: bytes, prev: bytes | None = None, **kw) -> dict:
        files = [self._file(png)] + ([self._file(prev)] if prev is not None else [])
        try:
            return self.parse_file(files[0], files[1] if prev is not None else None, **kw)
        finally:
            for f in files:
                f.unlink(missing_ok=True)

    def diff(self, before: bytes, after: bytes) -> dict:
        """Only the difference between two frames (``{"diff": ..., "ms": ...}``): the cheap settle poll."""
        files = [self._file(before), self._file(after)]
        try:
            return self._run("diff", str(files[0]), str(files[1]))
        finally:
            for f in files:
                f.unlink(missing_ok=True)

    def crop(self, png: bytes, box: tuple[int, int, int, int], pad: int = 12, side: int = 128) -> bytes:
        """A box with some context around it, scaled (nearest neighbour) to ``side`` on its longer side: a 16 px
        icon is too small for her sight as it is."""
        source, out = self._file(png), self._dir() / f"{uuid.uuid4().hex}-crop.png"
        try:
            x, y, w, h = (int(v) for v in box)
            self._run("crop", str(source), str(x), str(y), str(w), str(h), str(out), "--pad", str(int(pad)),
                      "--side", str(int(side)))
            return out.read_bytes()
        finally:
            source.unlink(missing_ok=True)
            out.unlink(missing_ok=True)

    def print_box(self, png: bytes, box: tuple[int, int, int, int]) -> dict:
        """One box's dHash and feature print (``{"dh", "sd", "fp"}``): for a picture the parse left unprinted (it
        prints at most 16 a frame), before a word is stored for it (12-13, review)."""
        source = self._file(png)
        try:
            x, y, w, h = (int(v) for v in box)
            return self._run("print", str(source), str(x), str(y), str(w), str(h))
        finally:
            source.unlink(missing_ok=True)

    def dist(self, path: str | Path, a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> dict:
        """Vision's own distance between the prints of two boxes, and both prints (calibration only)."""
        return self._run("dist", str(path), *(str(int(v)) for v in (*a, *b)))
