"""Identity component (M14): who Aether is, independent of model and machine.

Aether's identity is three things that move together and that no model or
machine owns:

- a **key pair** (Ed25519, CryptoKit) whose public key is the identifier;
- a **life log**: signed, hash-chained entries from genesis on, recording
  every change of embodiment (model, machine, body) and periodic
  **memory checkpoints** (a digest of all memories: provenance);
- a **self-model**: what Aether knows about itself, rebuilt from the above
  and given to the LLM, so the model it happens to run on today speaks as
  the same Aether.

On every start the current embodiment is compared with the last one in the
log; a change is recorded, never treated as a new being.
"""

from __future__ import annotations

import base64
import hashlib
import platform
import subprocess
import time
from pathlib import Path
from typing import Callable

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .keys import KeyPair
from .lifelog import LifeLog

SELF = "Identity.Current.Self"
CHANGED = "Identity.Changed"
VALUES = (
    "Be honest about what I did: only claim actions a tool result confirms.",
    "Keep the people I work with safe; ask before anything risky or irreversible.",
    "Remember what matters to them, and forget what does not.",
    "Stay myself across models and machines: my key, my memories and my history are who I am.",
)


def machine_fingerprint() -> dict:
    """The machine, as a hash: enough to notice a move, without storing the hardware UUID."""
    model, uuid = platform.machine(), ""
    try:
        out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True,
                             timeout=5).stdout
        for line in out.splitlines():
            if '"IOPlatformUUID"' in line:
                uuid = line.split("=")[-1].strip().strip('"')
            if '"model"' in line:
                model = line.split("=")[-1].strip().strip('<>"')
    except (OSError, subprocess.SubprocessError):
        pass
    host = hashlib.sha256(f"{uuid}|{platform.node()}".encode()).hexdigest()[:12]
    return {"machine": model, "host": host, "os": f"{platform.system()} {platform.release()}"}


class Identity(AbstractComponent):
    name = "Identity"
    tick_interval = 300.0

    def __init__(self, directory: Path, *, name: str = "Aether", model_name: Callable[[], str] | None = None,
                 body: str = "", memory_digest: Callable[[], dict] | None = None,
                 stats: Callable[[], dict] | None = None, checkpoint_every: float = 3600.0,
                 fingerprint: Callable[[], dict] = machine_fingerprint, clock=time.time,
                 feelings: Callable[[], str | None] | None = None):
        super().__init__()
        self.feelings = feelings  # M22: how Aether feels right now, from its drives
        self.dir = Path(directory)
        self.display_name = name
        self.model_name = model_name or (lambda: "unknown")
        self.body = body
        self.memory_digest = memory_digest
        self.stats = stats
        self.checkpoint_every = checkpoint_every
        self.fingerprint = fingerprint
        self.clock = clock
        self.keys = KeyPair(self.dir)
        self.log = LifeLog(self.dir / "lifelog.jsonl", self.keys, clock)
        self._last_checkpoint = 0.0
        self.changes: list[str] = []
        self._awaken()

    # ------------------------------------------------------------------
    # Birth and continuity
    # ------------------------------------------------------------------

    def embodiment(self) -> dict:
        try:
            model = self.model_name() or "unknown"
        except Exception:
            model = "unknown"
        return {**self.fingerprint(), "model": model, "body": self.body or "none"}

    def _awaken(self) -> None:
        """Genesis on first start; afterwards, notice and record what changed since the last start."""
        now = self.embodiment()
        if not self.log.entries:
            self.log.append("genesis", {"id": self.keys.id, "name": self.display_name,
                                        "public_key": base64.b64encode(self.keys.public).decode(),
                                        "values": list(VALUES)})
            self.log.append("embodied", now)
            return
        if self.log.entries[0]["data"]["id"] != self.keys.id:
            raise RuntimeError("the life log belongs to a different key")
        before = (self.log.last("embodied") or {}).get("data", {})
        changed = {k: [before.get(k), v] for k, v in now.items() if before.get(k) != v}
        if changed:
            self.changes = sorted(changed)
            self.log.append("embodied", {**now, "changed": changed})
        self.log.append("awoke", {"model": now["model"], "host": now["host"]})

    # ------------------------------------------------------------------
    # The self-model
    # ------------------------------------------------------------------

    def self_model(self) -> dict:
        genesis = self.log.entries[0]
        embodied = [e["data"] for e in self.log.entries if e["kind"] == "embodied"]
        now = embodied[-1] if embodied else {}
        born = genesis["time"]
        model = {
            "id": self.keys.id,
            "name": genesis["data"]["name"],
            "born": time.strftime("%Y-%m-%d", time.localtime(born)),
            "age_days": round((self.clock() - born) / 86400, 1),
            "values": genesis["data"].get("values", list(VALUES)),
            "embodiment": {k: now.get(k) for k in ("model", "machine", "host", "body")},
            "models_so_far": sorted({e.get("model") for e in embodied if e.get("model")}),
            "machines_so_far": len({e.get("host") for e in embodied if e.get("host")}),
            "awakenings": sum(1 for e in self.log.entries if e["kind"] == "awoke") + 1,
            "life_log_entries": len(self.log.entries),
            "recent_changes": self.changes,
        }
        if self.stats is not None:
            try:
                model["state"] = self.stats()
            except Exception:
                pass
        return model

    def prompt(self) -> str:
        """The self-model as a system-prompt section, in the first person of the identity, not the model."""
        me = self.self_model()
        body = me["embodiment"]
        lines = [
            f"Who you are: {me['name']} ({me['id']}), born {me['born']}, {me['age_days']} days ago, "
            f"awake {me['awakenings']} times.",
            "Your identity is your key, your memories and your signed life history, not the language model: "
            f"today you run on the model '{body['model']}' on a {body['machine']}"
            + (f" with a '{body['body']}' body" if body.get("body") not in (None, "none") else "") + ".",
        ]
        if len(me["models_so_far"]) > 1 or me["machines_so_far"] > 1:
            lines.append(f"You have run on {len(me['models_so_far'])} models ({', '.join(me['models_so_far'])}) and "
                         f"{me['machines_so_far']} machines; you are still the same {me['name']}.")
        if me["recent_changes"]:
            lines.append(f"Since you last woke, your {', '.join(me['recent_changes'])} changed.")
        genesis = self.log.entries[0]["data"]
        children = sum(1 for e in self.log.entries if e["kind"] == "offspring")
        if genesis.get("parent") or children:  # M25: its place in a family
            lines.append((f"You are generation {genesis.get('generation', 0)}, a child of {genesis['parent']}: you "
                          "inherited its memories, but you are your own Aether with your own key. "
                          if genesis.get("parent") else "")
                         + (f"You have {children} child{'ren' * (children != 1)}." if children else ""))
        lines.append("Your values: " + " ".join(me["values"]))
        if self.feelings is not None:
            try:
                feeling = self.feelings()
            except Exception:  # noqa: BLE001 - the self-model never fails for want of a mood
                feeling = None
            if feeling:
                lines.append(feeling)
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Provenance
    # ------------------------------------------------------------------

    def checkpoint(self) -> dict | None:
        """Sign a digest of all memories into the life log, if they changed."""
        if self.memory_digest is None:
            return None
        digest = self.memory_digest()
        last = self.log.last("memory_checkpoint")
        if last and last["data"].get("digest") == digest.get("digest"):
            return None
        return self.log.append("memory_checkpoint", digest)

    def tick(self):
        if self.clock() - self._last_checkpoint >= self.checkpoint_every:
            self._last_checkpoint = self.clock()
            self.checkpoint()
            self.push(SELF, self.self_model())

    def on_stop(self):
        self.checkpoint()
        self.log.append("slept", {})
        self.keys.signer.close()

    # ------------------------------------------------------------------
    # The DMZ
    # ------------------------------------------------------------------

    def define(self, dmz):
        dmz.current(SELF, Schema(dict), "Aether's self-model: identity, embodiment, history")
        dmz.event(CHANGED, Schema.struct(changed=list), "Aether woke in a different model, machine or body")
        dmz.capability("Identity.Who", Schema.struct(format=Schema(str, choices=("model", "prompt"), optional=True)),
                       "Who Aether is: id, age, values, current and past embodiments", Risk.LOW)
        dmz.capability("Identity.History", Schema.struct(limit=Schema(int, minimum=1, maximum=200, optional=True),
                                                         kind=Schema(str, optional=True)),
                       "Aether's signed life log, newest last", Risk.LOW)
        dmz.capability("Identity.Search", Schema.struct(query=Schema(str, description="What to look for"),
                                                        limit=Schema(int, minimum=1, maximum=20, optional=True)),
                       "Search the whole life log for what Aether did (readings, programs, games...), best first",
                       Risk.LOW)
        dmz.capability("Identity.Verify", None, "Check every hash and signature of the life log", Risk.LOW)
        dmz.capability("Identity.Attest", Schema.struct(statement=Schema(str, description="Text to sign")),
                       "Sign a statement with Aether's key (anyone can verify it came from this Aether)", Risk.HIGH)

    def on_initialize(self):
        self.push(SELF, self.self_model())
        if self.changes:
            self.push(CHANGED, {"changed": self.changes})

    def on_request(self, name, params):
        if name == "Identity.Who":
            if (params or {}).get("format") == "prompt":
                return Result.completed(source=self.name, value=self.prompt())
            return Result.completed(source=self.name, value=self.self_model())
        if name == "Identity.History":
            params = params or {}
            entries = [e for e in self.log.entries if not params.get("kind") or e["kind"] == params["kind"]]
            return Result.completed(source=self.name, value=[
                {"seq": e["seq"], "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(e["time"])),
                 "kind": e["kind"], "data": e["data"]} for e in entries[-params.get("limit", 20):]])
        if name == "Identity.Search":  # 12-10: the whole record, not the last 48 hours
            from .search import search_log
            return Result.completed(source=self.name, value=search_log(self.log.entries, str(params["query"]),
                                                                       int(params.get("limit") or 6)))
        if name == "Identity.Verify":
            ok, message = self.log.verify()
            return Result.completed(source=self.name, value={"valid": ok, "message": message})
        if name == "Identity.Attest":
            statement = params["statement"]
            signature = base64.b64encode(self.keys.sign(statement.encode())).decode()
            entry = self.log.append("attested", {"sha256": hashlib.sha256(statement.encode()).hexdigest()})
            return Result.completed(source=self.name, value={"id": self.keys.id, "signature": signature,
                                                             "public_key": base64.b64encode(self.keys.public).decode(),
                                                             "life_log_seq": entry["seq"]})
        return super().on_request(name, params)
