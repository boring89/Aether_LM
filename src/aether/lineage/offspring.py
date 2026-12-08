"""Offspring (M25): a child is a new Aether, not a copy of the parent.

A replica (M19) or a migration (M14) is the *same* Aether somewhere else: same
key, same life log. A **child** is somebody new:

- its **own key** and its own life log. The genesis entry names the parent and
  carries a *birth certificate*: the parent's signature over the child's id, the
  head of the parent's life log at that moment and the child's genome. Anyone
  holding the parent's public key can check whose child it is and when it was born;
- the parent's **memories and learned mind** (inheritance of what was learned),
  but not its conversation, its tasks or its current needs: the child starts its own day;
- a **mutated genome** (``genome.mutate``): a slightly different temperament.

The parent's life log records the birth. Lineage is therefore written twice, once
in each life, and both are signed.

Limits, on purpose:
- only the user spawns a child (the command line); Aether has no capability for it;
- a child is a directory on this machine. Nothing starts it, and nothing copies it elsewhere;
- a parent has at most ``MAX_CHILDREN`` children;
- governance is not inherited as data and cannot mutate: a child runs the same code,
  the same policy and the same security core as every Aether.
"""

from __future__ import annotations

import base64
import functools
import json
import random
import shutil
import time
from pathlib import Path

from ..identity.component import VALUES
from ..identity.keys import KeyPair, Signer
from ..identity.lifelog import LifeLog
from . import genome as genomes

MAX_CHILDREN = 8
INHERITED = ("memory.db", "mind")
NOT_INHERITED = ("drives.json", "genome.json")


class LineageError(RuntimeError):
    pass


def own_signer(function):
    """Run with one signing helper, and close it afterwards unless the caller brought its own."""
    @functools.wraps(function)
    def wrapper(*args, signer: Signer | None = None, **kwargs):
        if signer is not None:
            return function(*args, signer=signer, **kwargs)
        signer = Signer()
        try:
            return function(*args, signer=signer, **kwargs)
        finally:
            signer.close()
    return wrapper


def certificate_body(child_id: str, parent_id: str, parent_head: str, genome_digest: str) -> bytes:
    return json.dumps({"child": child_id, "parent": parent_id, "parent_head": parent_head,
                       "genome": genome_digest}, sort_keys=True).encode()


@own_signer
def lineage(data: Path, signer: Signer | None = None) -> dict:
    """Who this Aether is in its family: generation, parent, children."""
    keys = KeyPair(Path(data) / "identity", signer)
    log = LifeLog(Path(data) / "identity" / "lifelog.jsonl", keys)
    genesis = log.entries[0]["data"] if log.entries else {}
    return {"id": keys.id, "generation": int(genesis.get("generation", 0)), "parent": genesis.get("parent"),
            "children": [e["data"]["child"] for e in log.entries if e["kind"] == "offspring"],
            "genome": genomes.load(data)}


@own_signer
def spawn(parent: Path, child: Path, *, rng: random.Random | None = None, rate: float = 0.25,
          name: str = "Aether", genome: dict | None = None, signer: Signer | None = None,
          clock=time.time, limit: int = MAX_CHILDREN) -> dict:
    """Make a child of the Aether in ``parent`` in the empty directory ``child``."""
    parent, child = Path(parent), Path(child)
    rng = rng or random.Random()
    if (child / "identity" / "key.json").exists() or (child.exists() and any(child.iterdir())):
        raise LineageError(f"{child} is not empty")
    if not (parent / "identity" / "key.json").exists():
        raise LineageError(f"{parent} holds no Aether")
    parent_keys = KeyPair(parent / "identity", signer)
    parent_log = LifeLog(parent / "identity" / "lifelog.jsonl", parent_keys, clock)
    ok, message = parent_log.verify()
    if not ok:
        raise LineageError(f"the parent's life log is broken: {message}")
    children = [e for e in parent_log.entries if e["kind"] == "offspring"]
    if len(children) >= limit:
        raise LineageError(f"this Aether already has {len(children)} children (the limit)")
    generation = int(parent_log.entries[0]["data"].get("generation", 0)) + 1
    parent_genome = genomes.load(parent)
    child_genome = genomes.clean(genome) if genome is not None else genomes.mutate(parent_genome, rng, rate)

    child.mkdir(parents=True, exist_ok=True)
    child.chmod(0o700)
    try:
        for part in INHERITED:
            source = parent / part
            if source.is_dir():
                shutil.copytree(source, child / part, ignore=shutil.ignore_patterns(*NOT_INHERITED))
            elif source.is_file():
                shutil.copy2(source, child / part)
        genomes.save(child, child_genome)
        keys = KeyPair(child / "identity", parent_keys.signer)
        head = parent_log.head
        signature = parent_keys.sign(certificate_body(keys.id, parent_keys.id, head, genomes.digest(child_genome)))
        log = LifeLog(child / "identity" / "lifelog.jsonl", keys, clock)
        log.append("genesis", {
            "id": keys.id, "name": name, "public_key": base64.b64encode(keys.public).decode(),
            "values": list(VALUES), "generation": generation, "parent": parent_keys.id,
            "parent_public_key": base64.b64encode(parent_keys.public).decode(), "parent_head": head,
            "genome": child_genome, "birth_certificate": base64.b64encode(signature).decode()})
        log.append("inherited", {"from": parent_keys.id, "parts": [p for p in INHERITED if (child / p).exists()],
                                 "mutations": genomes.differences(parent_genome, child_genome)})
    except Exception:
        shutil.rmtree(child, ignore_errors=True)
        raise
    parent_log.append("offspring", {"child": keys.id, "generation": generation, "genome": child_genome})
    return {"id": keys.id, "parent": parent_keys.id, "generation": generation, "genome": child_genome,
            "mutations": genomes.differences(parent_genome, child_genome), "path": str(child)}


@own_signer
def verify_birth(child: Path, parent_public: bytes | None = None, signer: Signer | None = None) -> tuple[bool, str]:
    """Is this child's life log sound, and was it really born of the parent it names?

    ``parent_public``: the parent's key from a source you trust; without it, the key the child
    itself names is used, which shows consistency but not who the parent is."""
    child = Path(child)
    try:
        keys = KeyPair(child / "identity", signer)
        log = LifeLog(child / "identity" / "lifelog.jsonl", keys)
    except Exception as exc:  # noqa: BLE001
        return False, f"unreadable: {exc}"
    ok, message = log.verify()
    if not ok:
        return False, f"life log: {message}"
    genesis = log.entries[0]["data"]
    if "parent" not in genesis:
        return False, "this Aether has no parent (generation 0)"
    public = parent_public or base64.b64decode(genesis["parent_public_key"])
    from ..identity.keys import identifier
    if identifier(public) != genesis["parent"]:
        return False, "the parent's key is not the parent named in the genesis"
    body = certificate_body(genesis["id"], genesis["parent"], genesis["parent_head"],
                            genomes.digest(genesis["genome"]))
    if not keys.verify(body, base64.b64decode(genesis["birth_certificate"]), public):
        return False, "the birth certificate is not signed by the parent"
    return True, f"generation {genesis['generation']}, child of {genesis['parent']}"


@own_signer
def adopt(data: Path, genome: dict, source: str = "", signer: Signer | None = None, clock=time.time) -> dict:
    """Give the Aether in ``data`` a new temperament (the user's decision), and sign that into its life."""
    data = Path(data)
    keys = KeyPair(data / "identity", signer)
    log = LifeLog(data / "identity" / "lifelog.jsonl", keys, clock)
    before = genomes.load(data)
    after = genomes.save(data, genome)
    log.append("genome_adopted", {"from": source, "changes": genomes.differences(before, after)})
    return after
