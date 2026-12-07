"""Aether's state on disk (M15): snapshots, integrity checks and boot-time repair.

The state is what Aether *is* and has learned, the same set that M14's
migration moves: the key and life log, long-term memory, the conversation,
tasks and the learned modules. A **snapshot** copies all of it into
``<data>/snapshots/state/<time>/`` with a manifest of SHA-256 hashes;
SQLite files are copied with SQLite's online backup, so they are consistent
while in use.

**Checks**: SQLite ``PRAGMA integrity_check``, JSON files parse, the life log
verifies, enough free disk.

**Repair** happens in ``preflight``, before anything opens the files: a
damaged file is moved to ``<data>/quarantine/`` and replaced by the newest
snapshot copy that itself passes the check. Without this, a learned model
whose file was cut short by a crash would silently start from scratch, and
a damaged database would stop Aether from starting at all. A rollback asked
for while running is staged in ``<data>/restore.json`` and applied by the
next preflight, because the live stores hold their files open.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import time
from pathlib import Path

DATABASES = ("memory.db", "conversation.db", "tasks.db")
JSON_DIRS = ("mind",)
IDENTITY = ("identity/key.json", "identity/lifelog.jsonl")
RESTORE_MARKER = "restore.json"


def state_files(data: Path) -> list[Path]:
    files = [data / name for name in DATABASES + IDENTITY if (data / name).is_file()]
    for directory in JSON_DIRS:
        if (data / directory).is_dir():
            files += sorted(p for p in (data / directory).rglob("*.json") if p.is_file())
    return files


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_file(path: Path) -> str:
    """"" if the file is sound, otherwise what is wrong with it."""
    try:
        if path.suffix == ".db":
            with path.open("rb") as fh:
                if fh.read(16) != b"SQLite format 3\x00":
                    return "not a SQLite database"
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                rows = conn.execute("PRAGMA integrity_check").fetchall()
                conn.execute("SELECT name FROM sqlite_master").fetchall()
            finally:
                conn.close()
            return "" if rows == [("ok",)] else f"integrity: {rows[0][0]}"[:200]
        if path.suffix == ".json":
            json.loads(path.read_text())
            return ""
        if path.suffix == ".jsonl":
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if line.strip():
                    json.loads(line)
            return ""
    except (sqlite3.Error, ValueError, OSError, UnicodeDecodeError) as exc:
        return f"{type(exc).__name__}: {exc}"[:200]
    return ""


class StateKeeper:

    def __init__(self, data: Path, keep: int = 7, min_free_mb: int = 500, clock=time.time):
        self.data = Path(data)
        self.root = self.data / "snapshots" / "state"
        self.keep = keep
        self.min_free_mb = min_free_mb
        self.clock = clock

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------

    def snapshots(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted(p for p in self.root.iterdir() if (p / "MANIFEST.json").is_file())

    def snapshot(self, label: str = "") -> dict:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        target = self.root / stamp
        n = 1
        while target.exists():
            n += 1
            target = self.root / f"{stamp}-{n}"
        staging = target.with_name(target.name + ".partial")
        staging.mkdir(parents=True)
        files = {}
        for path in state_files(self.data):
            relative = path.relative_to(self.data)
            copy = staging / relative
            copy.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix == ".db":
                source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                dest = sqlite3.connect(str(copy))
                try:
                    source.backup(dest)
                finally:
                    dest.close()
                    source.close()
            else:
                shutil.copy2(path, copy)
            files[str(relative)] = _sha(copy)
        if (staging / "identity" / "key.json").exists():
            (staging / "identity" / "key.json").chmod(0o600)
        manifest = {"time": self.clock(), "label": label, "files": files}
        (staging / "MANIFEST.json").write_text(json.dumps(manifest, indent=1))
        staging.rename(target)  # a snapshot exists only once it is complete
        for old in self.snapshots()[:-self.keep] if self.keep else []:
            shutil.rmtree(old, ignore_errors=True)
        digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        return {"name": target.name, "files": len(files), "digest": digest,
                "bytes": sum((target / f).stat().st_size for f in files)}

    # ------------------------------------------------------------------
    # Checks
    # ------------------------------------------------------------------

    def check(self, verify_life=None) -> dict:
        problems = {}
        for path in state_files(self.data):
            problem = check_file(path)
            if problem:
                problems[str(path.relative_to(self.data))] = problem
        if verify_life is not None:
            ok, message = verify_life()
            if not ok:
                problems["identity/lifelog.jsonl"] = f"life log: {message}"
        free_mb = shutil.disk_usage(self.data).free // 2**20
        report = {"ok": not problems and free_mb >= self.min_free_mb, "problems": problems,
                  "free_mb": free_mb, "snapshots": len(self.snapshots())}
        if free_mb < self.min_free_mb:
            report["low_disk"] = True
        return report

    # ------------------------------------------------------------------
    # Repair
    # ------------------------------------------------------------------

    def _good_copy(self, relative: str, before: Path | None = None) -> Path | None:
        for snapshot in reversed(self.snapshots()):
            if before is not None and snapshot.name > before.name:
                continue
            copy = snapshot / relative
            manifest = json.loads((snapshot / "MANIFEST.json").read_text())
            if copy.is_file() and manifest["files"].get(relative) == _sha(copy) and not check_file(copy):
                return copy
        return None

    def _replace(self, relative: str, copy: Path, why: str) -> dict:
        path = self.data / relative
        if path.exists():
            jail = self.data / "quarantine" / time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
            jail.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), jail / path.name)
        for suffix in ("-wal", "-shm", "-journal"):  # SQLite side files belong to the damaged copy
            side = path.with_name(path.name + suffix)
            if side.exists():
                side.unlink()
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(copy, path)
        return {"file": relative, "from": copy.parent.name if copy.parent.parent == self.root
                else copy.relative_to(self.root).parts[0], "why": why}

    def stage_restore(self, snapshot: str) -> dict:
        if not (self.root / snapshot / "MANIFEST.json").is_file():
            raise FileNotFoundError(f"no snapshot {snapshot}")
        (self.data / RESTORE_MARKER).write_text(json.dumps({"snapshot": snapshot, "asked": self.clock()}))
        return {"staged": snapshot, "applies": "at the next start"}

    def preflight(self) -> dict:
        """Before the stores open: apply a staged rollback, then repair damaged files from snapshots."""
        repaired, lost, restored = [], [], None
        marker = self.data / RESTORE_MARKER
        if marker.exists():
            snapshot = self.root / json.loads(marker.read_text())["snapshot"]
            if (snapshot / "MANIFEST.json").is_file():
                self.snapshot("before rollback")  # a rollback can itself be rolled back
                for relative in json.loads((snapshot / "MANIFEST.json").read_text())["files"]:
                    if not relative.startswith("identity/"):  # history is never rolled back, only added to
                        repaired.append(self._replace(relative, snapshot / relative, "rollback"))
                restored = snapshot.name
            marker.unlink()
        for path in state_files(self.data):
            problem = check_file(path)
            if not problem:
                continue
            relative = str(path.relative_to(self.data))
            copy = self._good_copy(relative)
            if copy is None:
                jail = self.data / "quarantine"
                jail.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), jail / f"{path.name}.{int(self.clock())}")
                lost.append({"file": relative, "why": problem})  # starts fresh rather than not at all
            else:
                repaired.append(self._replace(relative, copy, problem))
        return {"repaired": repaired, "lost": lost, "rolled_back_to": restored}
