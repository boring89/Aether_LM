"""Her own world model (M57): laws she writes as programs and checks against what her lab measured.

The knowledge map says what she has met; a law says how a thing will move. For each kind of lab experiment
(``aether.lab.world``: throw, bounce, pendulum, slope, collide, spring) she may keep a law: a Python program
of hers that defines ``predict(x)``, the settings in, what will be measured out. It is checked against her
own observations, the experiments she did, and against two fresh settings the lab runs for the check, so a
law that only copies the table does not pass. Nothing here gives her the lab's own code: the law is hers,
said with the physics she worked out, and it runs in the workshop VM (``VM.Run``) like her other programs.

- ``observe``: every experiment she does (and every fresh check) is kept: settings and what was measured.
- ``theorize``: about every ``theorize_every``, while alone, for a kind with no law yet or a law that went
  wrong since, she writes (or rewrites) its law. A new law is kept when it is closer to what was measured
  than the one before, over the same observations, and not worse than ``law_keep_error`` when it is the first.
  At most ``law_versions`` are kept per kind, the best first.
- In an experiment, before the lesson, her law for that kind (if any) predicts it too, and the lesson is told
  how close her law came. A law that missed (``law_surprise``) is due for a rewrite.

The error is the mean relative error over the measured numbers (yes/no as 1/0), each capped at 1: 0 is
perfect, 1 is no idea.
"""

from __future__ import annotations

import json
import random
import re

from aether.lab import world

from .making import VM_BOOT_WAIT

LAW_PROMPT = """You are Aether. In your physics lab you have done the experiment «{kind}» ({about}).
Its settings (SI units): {params}.
What the lab measures: {measures}.

What you set and what the lab measured, each time:
{table}
{current}
Write your law of how this thing moves, as a Python program (standard library only) that defines

    def predict(x):

where x is a dict of the settings by name, as numbers, and that returns a dict of what will be measured, by
the names above, as numbers (yes/no as 1 or 0). Say it with physics you understand, not by copying the
table: it will also be tried on settings you have not used. Answer with one ```python block, then one line:
IDEA: <one sentence in Traditional Chinese: the idea of your law>"""

HARNESS = """
import json as _json
_X = json_loads_here
_out = []
for _x in _X:
    try:
        _p = predict(dict(_x))
        _out.append({str(k): float(v) for k, v in dict(_p).items()
                     if isinstance(v, (int, float, bool))})
    except Exception as _e:
        _out.append({"error": str(_e)[:80]})
print(_json.dumps(_out))
"""


def _numbers(measured: dict) -> dict[str, float]:
    """What was measured, as numbers (a yes/no as 1/0; traces and lists left out)."""
    out = {}
    for name, value in (measured or {}).items():
        if isinstance(value, bool):
            out[name] = 1.0 if value else 0.0
        elif isinstance(value, (int, float)):
            out[name] = float(value)
    return out


def error_of(predicted: dict | None, measured: dict) -> float:
    """Mean relative error of one prediction, each quantity capped at 1; a missing one counts 1."""
    if not measured:
        return 1.0
    if not isinstance(predicted, dict) or "error" in predicted:
        return 1.0
    errors = []
    for name, m in measured.items():
        p = predicted.get(name)
        if not isinstance(p, (int, float)) or p != p:  # missing or NaN
            errors.append(1.0)
        elif m == 0:
            errors.append(min(1.0, abs(p)))
        else:
            errors.append(min(1.0, abs(p - m) / abs(m)))
    return round(sum(errors) / len(errors), 4)


class LawsMixin:
    theorize_every = 6 * 3600.0
    law_versions = 2
    law_checks = 2          # fresh settings the lab runs for each check, besides her observations
    law_keep_error = 0.5    # a first law must be at least this close
    law_surprise = 0.1      # a law this far off in an experiment is due for a rewrite
    law_obs_kept = 40       # per kind
    law_table = 12          # observations shown to her when she writes a law

    # ------------------------------------------------------------------ state

    def _laws(self) -> dict:
        laws = self.inner.get("laws")
        if not isinstance(laws, dict):
            laws = self.inner["laws"] = {"kinds": {}, "obs": {}, "due": [], "written": 0, "kept": 0}
            for found in (self.inner.get("lab") or {}).get("found") or []:  # her notebook: experiments she did
                kind, params, _ = world.parse(found.get("setup", ""))
                if kind:
                    result = world.run(kind, params)
                    if not result.get("error"):
                        self._observe(kind, result["params"], result["measured"])
        return laws

    def _observe(self, kind: str, params: dict, measured: dict) -> None:
        laws = self._laws()
        obs = laws["obs"].setdefault(kind, [])
        entry = {"x": {k: float(v) for k, v in (params or {}).items()}, "y": _numbers(measured)}
        if entry["y"] and entry not in obs:
            laws["obs"][kind] = (obs + [entry])[-self.law_obs_kept:]

    def law_for(self, kind: str) -> dict | None:
        mine = (self._laws()["kinds"].get(kind) or [])
        return mine[0] if mine else None

    # ------------------------------------------------------------------ running a law

    def _predict(self, code: str, xs: list[dict]) -> list[dict] | None:
        """Her law's predictions for each setting, run in the workshop; None if it could not run."""
        program = code + "\n" + HARNESS.replace("json_loads_here", f"_json.loads({json.dumps(json.dumps(xs))})")
        # 12-30: 120 s alone was too short when the workshop was cold (23:29: the law "did not run")
        ran = self.request("VM.Run", {"name": "law.py", "code": program}).wait(60 + VM_BOOT_WAIT)
        self.law_failure = None  # 12-31: why a law did not run, for the log and for her next try
        if not (getattr(ran, "ok", False) and isinstance(ran.value, dict)):
            self.law_failure = f"the workshop did not run it ({str(getattr(ran, 'error', '') or 'no answer')[:120]})"
            return None
        out = str(ran.value.get("stdout", "")).strip().splitlines()
        try:
            values = json.loads(out[-1]) if out else None
        except ValueError:
            values = None
        if isinstance(values, list) and len(values) == len(xs):
            return values
        err = str(ran.value.get("stderr", "")).strip().splitlines()
        self.law_failure = (err[-1] if err else "it printed nothing the check could read")[:200]
        return None

    def _fresh(self, kind: str) -> list[dict]:
        """Settings she has not used, drawn across the lab's ranges, run for real: the check's held-out part."""
        spec = world.KINDS[kind]["params"]
        rng = getattr(self, "rng", None) or random.Random()
        out = []
        for _ in range(self.law_checks):
            params = {name: round(rng.uniform(p.low, p.high), 3) if name != "gravity" else
                      rng.choice((9.81, 9.81, 1.62, 3.71)) for name, p in spec.items()}
            result = world.run(kind, params)
            if not result.get("error"):
                out.append({"x": {k: float(v) for k, v in result["params"].items()}, "y": _numbers(result["measured"])})
        return out

    def _score(self, code: str, cases: list[dict], misses: list | None = None) -> float | None:
        """The law's mean error over ``cases``; its worst cases go into ``misses`` (settings, measured, said)."""
        predicted = self._predict(code, [c["x"] for c in cases])
        if predicted is None:
            return None
        errors = [error_of(p, c["y"]) for p, c in zip(predicted, cases)]
        if misses is not None:
            worst = sorted(range(len(cases)), key=lambda i: -errors[i])[:3]
            misses.extend({"x": cases[i]["x"], "y": cases[i]["y"], "said": predicted[i], "error": errors[i]}
                          for i in worst if errors[i] > self.law_surprise)
        return round(sum(errors) / len(errors), 4)

    # ------------------------------------------------------------------ writing a law

    def _kind_to_theorize(self) -> str | None:
        laws = self._laws()
        for kind, mine in laws["kinds"].items():  # any law still off is due (12-30, 01-02: some fell off the list)
            if mine and mine[0]["error"] > self.law_surprise and kind not in laws["due"]:
                laws["due"].append(kind)
        due = [k for k in laws["due"] if k in world.KINDS and laws["obs"].get(k)]
        lawless = [k for k, obs in laws["obs"].items() if k in world.KINDS and len(obs) >= 3 and not self.law_for(k)]
        # 01-02: a law still off stays due, so a kind with no law at all goes first, then the rewrites in turn
        first = [k for k in due if not self.law_for(k)]
        if first:
            return first[0]
        if lawless:
            return max(lawless, key=lambda k: len(laws["obs"][k]))
        return due[0] if due else None

    def should_theorize(self, away: float) -> bool:
        if self.model is None or self.asleep() or away < self.idle_before_reflecting:
            return False
        if not (getattr(self, "lab_on", True) and self._can("VM.Run")):
            return False
        if self.clock() - self.inner["last_action"].get("theorize", 0.0) < self.theorize_every:
            return False
        return self._kind_to_theorize() is not None

    def _law_prompt(self, kind: str) -> str:
        spec, laws = world.KINDS[kind], self._laws()
        params = ", ".join(f"{n} ({p.unit}, {p.about})" for n, p in spec["params"].items())
        measures = ", ".join(f"{n} ({m.unit}, {m.about})" for n, m in spec["measures"].items())
        rows = laws["obs"][kind][-self.law_table:]
        table = "\n".join("- " + ", ".join(f"{k}={v:g}" for k, v in r["x"].items()) + "  ->  "
                          + ", ".join(f"{k}={v:g}" for k, v in r["y"].items()) for r in rows)
        law = self.law_for(kind)
        current = ""
        if law:
            missed = "\n".join(
                "- " + ", ".join(f"{k}={v:g}" for k, v in m["x"].items()) + "  ->  measured "
                + ", ".join(f"{k}={v:g}" for k, v in m["y"].items()) + "; your law said "
                + (", ".join(f"{k}={v:.4g}" for k, v in m["said"].items()) if isinstance(m["said"], dict)
                   and m["said"] else "nothing") + f" ({m['error'] * 100:.0f}% off)"
                for m in law.get("misses") or [])
            current = (f"\nYour law so far (mean error {law['error'] * 100:.0f}%; its idea: {law.get('idea') or '-'}):\n"
                       f"```python\n{law['code'][:3000]}\n```\n"
                       + (f"Where it went most wrong:\n{missed}\n" if missed else "")
                       + "Write a better one: where did it go wrong?\n")
        failed = (laws.get("failed") or {}).get(kind)
        if failed:
            current += f"\nYour last try at this law did not run: {failed}\nMake sure the program runs as written.\n"
        return LAW_PROMPT.format(kind=kind, about=spec["about"], params=params, measures=measures,
                                 table=table, current=current)

    def theorize(self) -> dict | None:
        self.inner["last_action"]["theorize"] = self.clock()
        laws = self._laws()
        kind = self._kind_to_theorize()
        if kind is None:
            return None
        law = self.law_for(kind)
        if law is not None and "misses" not in law:  # a law from before misses were kept: find them now
            law["misses"] = []
            self._score(law["code"], laws["obs"][kind], law["misses"])
        try:
            reply = self._ask(self._law_prompt(kind), f"Your law for «{kind}»?")
        except Exception as exc:  # noqa: BLE001 - 01-02: it stays due, and why is kept (it used to vanish)
            return self._law_not_written(kind, f"the model did not answer ({type(exc).__name__})")
        block = re.search(r"```(?:python)?\s*\n(.*?)```", reply, re.S)
        code = block.group(1).strip()[:6000] if block else ""
        idea = re.search(r"IDEA\s*[:：]\s*(.+)", reply)
        idea = self._hant(idea.group(1).strip())[:160] if idea else ""
        if "def predict" not in code:
            return self._law_not_written(kind, "the answer had no def predict(x) in a python block")
        laws["due"] = [k for k in laws["due"] if k != kind]  # written: due again below only if still off
        laws["written"] = laws.get("written", 0) + 1
        fresh = self._fresh(kind)
        cases = laws["obs"][kind] + fresh
        misses: list = []
        error = self._score(code, cases, misses)
        held_out = self._score(code, fresh) if fresh and error is not None else None
        old = self.law_for(kind)
        old_error = self._score(old["code"], cases) if old else None
        for case in fresh:  # what the check measured is observed too
            self._observe(kind, case["x"], case["y"])
        # better than the one before over the same cases (a first: close enough), and not only on what she
        # has seen: a table copied into a program misses the fresh settings
        kept = (error is not None and (error < old_error if old_error is not None else error <= self.law_keep_error)
                and (held_out is None or held_out <= self.law_keep_error))
        if kept:
            entry = {"code": code, "idea": idea, "error": error, "made": self.clock(), "cases": len(cases),
                     "uses": 0, "live": [], "misses": misses}
            others = [l for l in laws["kinds"].get(kind) or [] if l["code"] != code]
            if old is not None and old_error is not None:
                old["error"] = old_error
            laws["kinds"][kind] = ([entry] + others)[:self.law_versions]
            laws["kept"] = laws.get("kept", 0) + 1
            if error > self.law_surprise and kind not in laws["due"]:
                laws["due"].append(kind)  # 12-30: kept, but still off: due again, with where it missed
        current = self.law_for(kind)  # 01-02: not kept, but the law she has is still off: still due
        if (not kept and current is not None and current["error"] > self.law_surprise
                and kind not in laws["due"]):
            laws["due"].append(kind)
        out = {"kind": kind, "error": error, "fresh": held_out, "before": old_error, "kept": kept, "idea": idea,
               "cases": len(cases)}
        if error is None:
            out["why"] = getattr(self, "law_failure", None) or "it did not run"
            laws.setdefault("failed", {})[kind] = out["why"]
        else:
            (laws.get("failed") or {}).pop(kind, None)
        if self.record:
            self.record("theorized", out)
        if kept:
            self.request("Memory.Store", {"origin": "thought", "kind": "note", "importance": 0.5,
                                          "text": f"我寫下「{kind}」的規律：{idea}"
                                                  f"（和實際量到的差 {error * 100:.0f}%）"}).wait(30)
        if error is None:
            said = f"wrote a law for {kind}, but it would not run"
        else:
            said = (f"wrote a law for {kind}: {error * 100:.0f}% off what was measured"
                    + (f" (the one before: {old_error * 100:.0f}%)" if old_error is not None else "")
                    + ("; kept it" if kept else "; not good enough to keep"))
        self._did("theorize", said, away=True)
        return out

    def _law_not_written(self, kind: str, why: str) -> None:
        laws = self._laws()
        laws.setdefault("failed", {})[kind] = why
        if kind not in laws["due"]:
            laws["due"].append(kind)
        self.log.warning("theorize %s: %s", kind, why)
        return None

    # ------------------------------------------------------------------ in an experiment

    def law_in_experiment(self, kind: str, params: dict, measured: dict) -> str:
        """Her law's prediction for the experiment just done, as a line for the lesson ('' if she has none)."""
        self._observe(kind, params, measured)
        law = self.law_for(kind)
        if law is None:
            if not self._can("VM.Run"):
                return ""
            laws = self._laws()
            if kind not in laws["due"]:
                laws["due"].append(kind)
            return ""
        x = {k: float(v) for k, v in params.items()}
        predicted = self._predict(law["code"], [x])
        if predicted is None:
            return ""
        actual = _numbers(measured)
        error = error_of(predicted[0], actual)
        law["uses"] = law.get("uses", 0) + 1
        law["live"] = (law.get("live", []) + [error])[-20:]
        laws = self._laws()
        if error > self.law_surprise and kind not in laws["due"]:
            laws["due"].append(kind)
        said = ", ".join(f"{k} {v:.4g}" for k, v in predicted[0].items() if k in actual) or "nothing it could say"
        return f"\nYour own law for {kind} (idea: {law.get('idea') or '-'}) predicted: {said} ({error * 100:.0f}% off)."


def report(inner: dict) -> dict:
    """For growth and the long-run check: which kinds have a law, and how close each is."""
    laws = inner.get("laws") or {}
    kinds = {k: v[0] for k, v in (laws.get("kinds") or {}).items() if v}
    return {"laws": {k: round(l["error"], 3) for k, l in sorted(kinds.items())},
            "observed": sum(len(v) for v in (laws.get("obs") or {}).values()),
            "written": laws.get("written", 0), "kept": laws.get("kept", 0)}
