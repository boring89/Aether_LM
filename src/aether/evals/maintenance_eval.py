"""M15: does one failing module take down the whole?

**A. Faults while running.** Real components (FileSystem, Memory, Mind)
serve a steady workload: 20 requests a second, each given 1 s. Every
6 s a fault hits one of them, in turn:
- a crash (the ERROR state);
- a hang (stuck in a handler for 30 s);
- a dead thread;
- a transient bug that fails every request for 8 s.

At the end, one component gets a permanent bug.

Three supervision policies face the same schedule:
- **none**: no restarts;
- **M3**: restart once, and only on ERROR;
- **M15**: the Supervisor, with restarts on any failure, backoff and quarantine.

Measured:
- availability per component and overall;
- recovery time per fault (from the fault to the next success);
- how many requests hung until their timeout instead of failing fast. A quarantined component's capabilities are hidden, so callers can route around it.

**B. Damage at rest.** A data directory with 300 memories and a learned
value model is snapshotted. Three kinds of damage follow:
- the database header is overwritten;
- the model file is cut short by a "crash during write";
- garbage is written into the middle of the database.

Aether is restarted with and without M15. We record whether it starts, how many memories it has, and whether the learned model survives.

    PYTHONPATH=src .venv/bin/python -m aether.evals.maintenance_eval
"""

from __future__ import annotations

import json
import random
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from aether.config.settings import DATA_DIR

RESULTS_DIR = DATA_DIR / "evals"
TARGETS = {"FileSystem": ("FileSystem.ListDir", {"path": "."}),
           "Memory": ("Memory.Search", {"query": "project deadline", "limit": 3}),
           "Mind": ("Mind.Route", {"text": "what time is it"})}
FAULTS = ("crash", "hang", "thread", "transient")
PERIOD, RUN = 6.0, 66.0


class _Die(BaseException):
    pass


def _inject(component, kind: str, stop: threading.Event) -> None:
    from aether.core import LifecycleState
    original = type(component).on_request

    if kind == "crash":
        def handler(self, name, params):
            component.on_request = lambda n, p: original(component, n, p)
            del component.on_request
            component._lifecycle.transition(LifecycleState.ERROR)
            raise RuntimeError("fatal")
    elif kind == "hang":
        def handler(self, name, params):
            del component.on_request
            stop.wait(30)
            return None
    elif kind == "thread":
        def handler(self, name, params):
            del component.on_request
            raise _Die()
    elif kind == "transient":
        until = time.monotonic() + 8

        def handler(self, name, params):
            if time.monotonic() > until:
                del component.on_request
                return original(component, name, params)
            raise RuntimeError("dependency down")
    else:  # permanent
        def handler(self, name, params):
            raise RuntimeError("permanent bug")
    component.on_request = handler.__get__(component)


def run_policy(policy: str, seed: int = 7) -> dict:
    from aether.components.filesystem import FileSystem
    from aether.components.memory import Memory, MemoryStore
    from aether.core import AbstractComponent, AetherCore, LifecycleState
    from aether.core.supervisor import RestartPolicy, Supervisor
    from aether.mind import Mind, Router
    from aether.security import Budgets, Operation, Policy, SecurityCore

    class Legacy(Supervisor):  # M3: restart once, only on ERROR
        def decide(self, name, reason):
            if "ERROR" not in reason or self.attempts(name) >= 1:
                return "wait"
            return super().decide(name, reason)

    class Caller(AbstractComponent):
        name = "Caller"

    tmp = Path(tempfile.mkdtemp(prefix="aether-chaos-"))
    (tmp / "ws").mkdir()
    (tmp / "ws" / "notes.txt").write_text("hello")
    everything = Policy().allow("*", Operation.EXEC, "*").allow("*", Operation.READ, "*")
    core = AetherCore(SecurityCore(everything, budgets=Budgets(())), health_interval=0.1,
                      restart_policy=RestartPolicy(base=0.5, max_restarts=4, window=120, cooloff=5.0))
    if policy == "M3":
        core.supervisor = Legacy(core.supervisor.policy)
    components = {"FileSystem": FileSystem(tmp / "ws"), "Memory": Memory(MemoryStore(":memory:")),
                  "Mind": Mind(Router(None))}
    for component in components.values():
        component.hang_timeout = 2.0
        core.register(component)
    caller = Caller()
    core.register(caller)
    if policy == "none":
        core.health_interval = 10_000
    stop = threading.Event()
    rng = random.Random(seed)
    log, faults = [], []
    core.start()
    try:
        components["Memory"].store.store("The project deadline is Friday.", kind="fact")
        start = time.monotonic()
        next_fault, index = start + 3.0, 0
        while time.monotonic() - start < RUN:
            now = time.monotonic()
            if now >= next_fault:
                target = list(TARGETS)[index % 3]
                kind = FAULTS[index % len(FAULTS)] if now - start < RUN - 12 else "permanent"
                if kind == "permanent":
                    target = "Mind"
                if components[target].state is LifecycleState.RUNNING or kind == "permanent":
                    _inject(components[target], kind, stop)
                    faults.append({"at": round(now - start, 2), "target": target, "kind": kind})
                index += 1
                next_fault = now + (PERIOD if kind != "permanent" else 1e9)
            target = rng.choice(list(TARGETS))
            capability, params = TARGETS[target]
            sent = time.monotonic()
            offered = any(c.name == capability for c in caller.capabilities())
            result = caller.request(capability, params)
            result = result.wait(1.0) if result.ok else result.result
            log.append({"t": round(sent - start, 3), "target": target, "ok": result.ok,
                        "hung": str(result.status) == "TIMEOUT" or str(result.code) == "TIMEOUT",
                        "offered": offered, "latency": round(time.monotonic() - sent, 3)})
            time.sleep(max(0.0, 0.05 - (time.monotonic() - sent)))
    finally:
        stop.set()
        core.stop()
        shutil.rmtree(tmp, ignore_errors=True)

    for fault in faults:
        after = [e for e in log if e["target"] == fault["target"] and e["t"] > fault["at"]]
        first_fail = next((e for e in after if not e["ok"]), None)
        recovered = next((e for e in after if e["ok"] and first_fail and e["t"] > first_fail["t"]), None)
        fault["failed_requests"] = sum(1 for e in after if not e["ok"] and e["t"] < fault["at"] + PERIOD)
        fault["recovery_s"] = (0.0 if first_fail is None else
                               round(recovered["t"] - fault["at"], 2) if recovered else None)
    by_target = {t: round(sum(e["ok"] for e in log if e["target"] == t) /
                          max(1, sum(e["target"] == t for e in log)), 3) for t in TARGETS}
    healthy_targets = {t: round(sum(e["ok"] for e in log if e["target"] == t and e["t"] > RUN - 10) /
                                max(1, sum(e["target"] == t and e["t"] > RUN - 10 for e in log)), 3)
                       for t in ("FileSystem", "Memory")}
    return {
        "policy": policy, "requests": len(log),
        "availability": round(sum(e["ok"] for e in log) / len(log), 3),
        "by_target": by_target,
        "last_10s_other_components": healthy_targets,
        "hung_requests": sum(e["hung"] for e in log),
        "mind_after_permanent_bug": {
            "hung": sum(e["hung"] for e in log if e["target"] == "Mind" and e["t"] > RUN - 6),
            "offered_to_callers": sum(e["offered"] for e in log if e["target"] == "Mind" and e["t"] > RUN - 6),
            "requests": sum(1 for e in log if e["target"] == "Mind" and e["t"] > RUN - 6)},
        "faults": faults,
        "mean_recovery_s": round(sum(f["recovery_s"] for f in faults if f["recovery_s"] is not None) /
                                 max(1, sum(f["recovery_s"] is not None for f in faults if f["kind"] != "permanent")),
                                 2) if any(f["recovery_s"] for f in faults) else None,
        "never_recovered": [f"{f['target']}:{f['kind']}" for f in faults
                            if f["recovery_s"] is None and f["kind"] != "permanent"],
    }


def damage_at_rest(with_m15: bool) -> list[dict]:
    from aether.app.application import Application
    from aether.components.lm.base import ModelReply
    from aether.mind.learning import ValueModel

    class Model:
        def chat(self, messages, tools=None):
            return ModelReply(content="ok")

    outcomes = []
    for damage in ("db header", "model cut short", "db garbage"):
        data = Path(tempfile.mkdtemp(prefix="aether-rest-"))
        (data / "ws").mkdir()
        kw = dict(workspace=data / "ws", data_dir=data, vectors=False, perception=False, body=None,
                  identity=False, maintenance=with_m15)
        try:
            app = Application(Model(), **kw)
            for i in range(300):
                app.memory.store.store(f"memory {i}: " + "detail " * 30, kind="fact")
            value = app.mind.value
            for _ in range(40):
                value.learn("show me notes.txt", "expert:files", -1.0)
            value.save()
            app.memory.store.close()
            if with_m15:
                app.keeper.snapshot("eval")
            else:  # the same snapshot exists, but nothing uses it
                from aether.maintenance import StateKeeper
                StateKeeper(data).snapshot("eval")
            path = data / "memory.db"
            raw = bytearray(path.read_bytes())
            if damage == "db header":
                raw[:100] = b"\x00" * 100
            elif damage == "db garbage":
                raw[len(raw) // 3: len(raw) // 3 + 8192] = bytes(random.Random(1).randrange(256) for _ in range(8192))
            path.write_bytes(bytes(raw))
            if damage == "model cut short":
                model_path = data / "mind" / "value.json"
                model_path.write_text(model_path.read_text()[:200])

            row = {"damage": damage, "m15": with_m15}
            try:
                again = Application(Model(), **kw)
                row["started"] = True
                try:
                    row["memories"] = again.memory.store.stats()["total"]
                except Exception as exc:
                    row["memories"] = f"error: {exc}"[:80]
                row["learned_experience"] = ValueModel(data / "mind" / "value.json").experience
                row["repaired"] = [r["file"] for r in again.boot.get("repaired", [])]
                again.memory.store.close()
            except Exception as exc:
                row["started"] = False
                row["error"] = f"{type(exc).__name__}: {exc}"[:120]
            outcomes.append(row)
            print(f"  {'M15' if with_m15 else 'off'} {damage}: {row}", flush=True)
        finally:
            shutil.rmtree(data, ignore_errors=True)
    return outcomes


def main() -> int:
    results = {"runtime": [], "at_rest": []}
    for policy in ("none", "M3", "M15"):
        print(f"policy {policy}...", flush=True)
        r = run_policy(policy)
        results["runtime"].append(r)
        print(f"  availability {r['availability']:.1%} {r['by_target']}  hung {r['hung_requests']}  "
              f"recovery {r['mean_recovery_s']}s  never {r['never_recovered']}  "
              f"mind after bug {r['mind_after_permanent_bug']}", flush=True)
    for with_m15 in (False, True):
        results["at_rest"] += damage_at_rest(with_m15)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"maintenance-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
