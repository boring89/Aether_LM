"""Moving Aether to another machine (M14): one signed bundle of everything that is Aether.

What is Aether, and so what moves: the key and life log (``identity/``),
long-term memory (``memory.db``), the conversation, tasks and the learned
modules (``mind/``). Not the workspace, the audit log or caches.

``export`` writes a tar.gz with a manifest (SHA-256 of every file) signed by
Aether's key and recorded in its life log. ``restore`` checks the signature
against the bundled genesis key, every file hash and the life log before it
unpacks anything into an empty data directory.

    PYTHONPATH=src .venv/bin/python -m aether.identity.migrate export aether.tar.gz
    PYTHONPATH=src .venv/bin/python -m aether.identity.migrate restore aether.tar.gz /new/data
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

from .keys import KeyPair, identifier
from .lifelog import LifeLog

PARTS = ("identity/key.json", "identity/lifelog.jsonl", "memory.db", "conversation.db", "tasks.db", "mind")


def _files(data: Path) -> list[Path]:
    found = []
    for part in PARTS:
        path = data / part
        if path.is_dir():
            found += sorted(p for p in path.rglob("*") if p.is_file())
        elif path.is_file():
            found.append(path)
    return found


def export(data: Path, out: Path, keys: KeyPair | None = None) -> dict:
    data = Path(data)
    keys = keys or KeyPair(data / "identity")
    log = LifeLog(data / "identity" / "lifelog.jsonl", keys)
    ok, message = log.verify()
    if not ok:
        raise ValueError(f"refusing to export a broken life log: {message}")
    log.append("exported", {"to": Path(out).name})  # recorded before hashing, so the bundle includes it
    files = _files(data)
    manifest = {"id": keys.id, "files": {str(f.relative_to(data)): hashlib.sha256(f.read_bytes()).hexdigest()
                                         for f in files}}
    body = json.dumps(manifest, sort_keys=True).encode()
    signed = {"manifest": manifest, "signature": base64.b64encode(keys.sign(body)).decode()}
    with tarfile.open(out, "w:gz") as tar:
        blob = json.dumps(signed, indent=1).encode()
        info = tarfile.TarInfo("MANIFEST.json")
        info.size = len(blob)
        tar.addfile(info, io.BytesIO(blob))
        for f in files:
            tar.add(f, arcname=str(f.relative_to(data)))
    return manifest


def restore(bundle: Path, data: Path, keys_signer=None) -> str:
    """Check and unpack a bundle into ``data`` (which must hold no Aether yet); returns the id."""
    data = Path(data)
    if (data / "identity" / "key.json").exists():
        raise FileExistsError(f"{data} already holds an Aether")
    staging = Path(tempfile.mkdtemp(prefix="aether-restore-"))
    try:
        with tarfile.open(bundle, "r:gz") as tar:
            tar.extractall(staging, filter="data")
        signed = json.loads((staging / "MANIFEST.json").read_text())
        manifest = signed["manifest"]
        for name, digest in manifest["files"].items():
            if hashlib.sha256((staging / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"{name}: altered in transit")
        keys = KeyPair(staging / "identity", keys_signer)
        public = keys.public
        if identifier(public) != manifest["id"]:
            raise ValueError("the bundle's key is not the identity named in the manifest")
        body = json.dumps(manifest, sort_keys=True).encode()
        if not keys.verify(body, base64.b64decode(signed["signature"]), public):
            raise ValueError("the manifest signature is invalid")
        ok, message = LifeLog(staging / "identity" / "lifelog.jsonl", keys).verify()
        if not ok:
            raise ValueError(f"life log: {message}")
        data.mkdir(parents=True, exist_ok=True)
        for name in manifest["files"]:
            target = data / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staging / name, target)
        (data / "identity" / "key.json").chmod(0o600)
        return manifest["id"]
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main(argv: list[str]) -> int:
    from aether.config.settings import DATA_DIR
    if len(argv) >= 2 and argv[0] == "export":
        manifest = export(DATA_DIR, Path(argv[1]))
        print(f"exported {manifest['id']}: {len(manifest['files'])} files -> {argv[1]}")
        return 0
    if len(argv) >= 3 and argv[0] == "restore":
        print(f"restored {restore(Path(argv[1]), Path(argv[2]))} into {argv[2]}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
