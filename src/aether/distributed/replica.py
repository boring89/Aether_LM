"""Aether spread over nodes (M19): losing a node does not end it.

A **node** is any directory Aether can write to on another device: an
external disk, a NAS or SMB share, another Mac's shared folder, a synced
cloud folder. ``replicate`` turns Aether's state into ``n`` pieces, one per node:

1. A consistent snapshot (M15) is bundled and signed (M14 migration format).
2. The bundle is sealed with a fresh random key (ChaChaPoly via CryptoKit),
   so no node holds readable memories.
3. The sealed bundle is erasure-coded into ``n`` shards, any ``k`` of which
   rebuild it. Storage is ``n/k`` times the bundle, not ``n`` times.
4. The key is split with Shamir's scheme: any ``k`` shares give it back, and
   fewer reveal nothing about it. A thief needs ``k`` nodes, not one.
5. Each node gets its shard, its share and a manifest signed by Aether's
   key (with the hashes of every shard), so a damaged or forged shard is
   noticed and skipped.

``recover`` collects the newest generation with ``k`` sound shards, checks
everything, rebuilds the bundle and restores it into an empty data
directory (``identity.migrate.restore``): same id, same memories, same history.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

from ..identity.keys import KeyPair, Signer, identifier
from ..identity.migrate import export, restore
from .erasure import decode, encode, join, split

KEEP_GENERATIONS = 2


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Replicator:

    def __init__(self, data: Path, keys: KeyPair, nodes: list[Path], k: int = 3, snapshot=None,
                 clock=time.time):
        """``snapshot``: a callable returning the path of a fresh consistent copy of the state (M15)."""
        self.data = Path(data)
        self.keys = keys
        self.nodes = [Path(n) for n in nodes]
        self.k = k
        self.snapshot = snapshot
        self.clock = clock

    @property
    def n(self) -> int:
        return len(self.nodes)

    def _home(self, node: Path) -> Path:
        return node / f"aether-{self.keys.id.split(':')[-1]}"

    def replicate(self) -> dict:
        if self.n < self.k:
            raise ValueError(f"{self.n} nodes cannot hold a {self.k}-of-n replica")
        work = Path(tempfile.mkdtemp(prefix="aether-replica-"))
        try:
            source = Path(self.snapshot()) if self.snapshot else self.data
            bundle_path = work / "bundle.tar.gz"
            export(source, bundle_path, KeyPair(source / "identity", self.keys.signer))
            bundle = bundle_path.read_bytes()
            key = os.urandom(32)
            sealed = self.keys.signer.seal(key, bundle)
            shards = encode(sealed, self.k, self.n - self.k)
            shares = split(key, self.k, self.n)
            generation = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
            manifest = {"id": self.keys.id, "public_key": base64.b64encode(self.keys.public).decode(),
                        "generation": generation, "k": self.k, "n": self.n, "sealed_length": len(sealed),
                        "bundle_sha256": _digest(bundle), "shards": [_digest(s) for s in shards],
                        "shares": [_digest(shares[i + 1]) for i in range(self.n)]}
            signature = base64.b64encode(self.keys.sign(json.dumps(manifest, sort_keys=True).encode())).decode()
            written, failed = [], {}
            for index, node in enumerate(self.nodes):
                try:
                    target = self._home(node) / generation
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "shard.bin").write_bytes(shards[index])
                    (target / "share.bin").write_bytes(shares[index + 1])
                    (target / "manifest.json").write_text(json.dumps(
                        {"manifest": manifest, "signature": signature, "index": index}, indent=1))
                    for old in sorted(p for p in self._home(node).iterdir() if p.is_dir())[:-KEEP_GENERATIONS]:
                        shutil.rmtree(old, ignore_errors=True)
                    written.append(str(node))
                except OSError as exc:
                    failed[str(node)] = str(exc)
            return {"generation": generation, "k": self.k, "n": self.n, "written": len(written),
                    "failed": failed, "bundle_bytes": len(bundle),
                    "stored_bytes": sum(len(s) for s in shards[:len(written)]),
                    "survives_losing": max(0, len(written) - self.k)}
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def status(self) -> list[dict]:
        rows = []
        for node in self.nodes:
            home = self._home(node)
            generations = sorted(p.name for p in home.iterdir() if p.is_dir()) if home.is_dir() else []
            rows.append({"node": str(node), "reachable": node.is_dir(), "generations": generations})
        return rows


def scan(nodes: list[Path], expected_id: str | None = None, signer: Signer | None = None) -> dict:
    """Every sound piece on the nodes: generation -> {"manifest", "shards": {i: bytes}, "shares": {x: bytes}}."""
    signer = signer or Signer()
    found: dict[str, dict] = {}
    for node in nodes:
        for manifest_path in Path(node).glob("aether-*/*/manifest.json"):
            try:
                signed = json.loads(manifest_path.read_text())
                manifest, index = signed["manifest"], int(signed["index"])
                public = base64.b64decode(manifest["public_key"])
                if identifier(public) != manifest["id"] or (expected_id and manifest["id"] != expected_id):
                    continue
                body = json.dumps(manifest, sort_keys=True).encode()
                if not signer.verify(public, body, base64.b64decode(signed["signature"])):
                    continue  # forged or altered manifest
                shard = (manifest_path.parent / "shard.bin").read_bytes()
                share = (manifest_path.parent / "share.bin").read_bytes()
                if _digest(shard) != manifest["shards"][index] or _digest(share) != manifest["shares"][index]:
                    continue  # damaged piece
            except (OSError, ValueError, KeyError, IndexError):
                continue
            entry = found.setdefault(f"{manifest['id']}/{manifest['generation']}",
                                     {"manifest": manifest, "shards": {}, "shares": {}})
            if entry["manifest"] != manifest:
                continue
            entry["shards"][index] = shard
            entry["shares"][index + 1] = share
    return found


def recover(nodes: list[Path], target: Path, expected_id: str | None = None, signer: Signer | None = None) -> dict:
    """Rebuild Aether from any ``k`` sound nodes into the empty data directory ``target``."""
    signer = signer or Signer()
    found = scan(nodes, expected_id, signer)
    usable = sorted((key for key, e in found.items() if len(e["shards"]) >= e["manifest"]["k"]),
                    key=lambda key: found[key]["manifest"]["generation"])
    if not usable:
        best = max((len(e["shards"]), e["manifest"]["k"]) for e in found.values()) if found else (0, "?")
        raise ValueError(f"not enough sound pieces: {best[0]} found, {best[1]} needed")
    entry = found[usable[-1]]
    manifest = entry["manifest"]
    sealed = decode(entry["shards"], manifest["k"], manifest["sealed_length"])
    key = join(dict(list(entry["shares"].items())[:manifest["k"]]))
    bundle = signer.open(key, sealed)
    if _digest(bundle) != manifest["bundle_sha256"]:
        raise ValueError("the rebuilt bundle does not match its manifest")
    work = Path(tempfile.mkdtemp(prefix="aether-recover-"))
    try:
        (work / "bundle.tar.gz").write_bytes(bundle)
        restored = restore(work / "bundle.tar.gz", target, signer)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"id": restored, "generation": manifest["generation"], "used_nodes": len(entry["shards"]),
            "k": manifest["k"], "n": manifest["n"]}
