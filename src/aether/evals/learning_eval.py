"""M13: does Aether's behaviour improve from experience?

Two simulations, no LLM needed (the "LLM" is a stand-in that always does
the richer thing), so learning is the only thing that changes:

A. **Routing from reward.** A simulated user sends 160 requests: the time,
   the file list, chat, and "show me <file>". This user wants a *summary*
   when asking about a file, so the reflex expert (which prints the whole file)
   gets a correction ("不對，我要摘要" / "I wanted a summary"). The time and the file
   list are answered well by experts and get thanks. Measured per block of 20:
   satisfaction, and how many requests stay LLM-free. A good learner
   escalates only the file requests and keeps the rest cheap.

B. **Salience from recall.** 60 simulated days of episodes: project work the
   user keeps asking about, family news asked about sometimes, and small
   talk never asked about. Each day the user's questions recall memories
   (positive) and forgetting archives the faded ones (negative). Measured:
   the importance the learned module gives to *new* episodes of each kind,
   against the hand-written rule, and how many project episodes survive
   forgetting.

    PYTHONPATH=src .venv/bin/python -m aether.evals.learning_eval
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from aether.config.settings import DATA_DIR

RESULTS_DIR = DATA_DIR / "evals"

FILES = ["notes.txt", "plan.md", "todo.txt", "report.md", "ideas.txt", "diary.md"]
READ = ["讀 {f}", "打開 {f}", "show me {f}", "open {f}", "read {f}", "顯示 {f}", "{f} 給我看", "can you open {f}"]
TIME = ["現在幾點", "what time is it", "今天幾號", "what's the date today", "現在時間"]
LIST = ["列出檔案", "list the files", "我有哪些檔案", "what files are in the workspace"]
CHAT = ["tell me a fun fact", "講個笑話", "explain gravity briefly", "你覺得貓可愛嗎", "say something nice"]
THANKS = ["謝謝", "thanks", "很好", "perfect", "太好了", "great, thanks"]
CORRECT = ["不對，我要摘要", "I wanted a summary, not the whole file", "不是這樣", "that's not what I asked", "太長了"]


class StandIn:
    """The LLM stand-in: summarises files and chats; never fails."""

    def chat(self, messages, tools=None):
        from aether.components.lm import ModelReply
        last = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if any(f in last for f in FILES):
            return ModelReply(f"Summary of the file: three short points. [{last[:20]}]")
        return ModelReply("Sure! " + last[:40])


def routing(seed: int = 3, n: int = 160, block: int = 20) -> dict:
    from aether.app.application import Application

    rng = random.Random(seed)
    blocks, rows = [], []
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        for f in FILES:
            (ws / f).write_text(f"{f}: " + "lorem ipsum dolor sit amet " * 30)
        # weeks of use squeezed into a minute: per-minute rate limits would only measure the squeeze
        from aether.security import Budgets
        app = Application(StandIn(), workspace=ws, data_dir=Path(tmp) / "data", body=None, vectors=False,
                          budgets=Budgets(()))
        app.memory.idle_seconds = 1e9
        with app:
            for i in range(n):
                kind = rng.choice(["read", "read", "time", "list", "chat"])
                template = rng.choice({"read": READ, "time": TIME, "list": LIST, "chat": CHAT}[kind])
                text = template.format(f=rng.choice(FILES))
                reply = app.chat(text, timeout=20)
                route = app.lm.last_route or {}
                llm_free = bool(route.get("expert"))
                happy = not (kind == "read" and not reply.startswith("Summary"))
                if rng.random() < 0.05:
                    happy = not happy  # users are not perfectly consistent
                app.chat(rng.choice(THANKS if happy else CORRECT), timeout=20)
                rows.append({"kind": kind, "text": text, "llm_free": llm_free, "happy": happy,
                             "escalated": route.get("escalated", ""), "value": route.get("value")})
            stats = app.ui.request("Mind.Stats", None).wait(5).value
    for start in range(0, n, block):
        part = rows[start:start + block]
        reads = [r for r in part if r["kind"] == "read"]
        others = [r for r in part if r["kind"] in ("time", "list")]
        blocks.append({
            "requests": f"{start + 1}-{start + len(part)}",
            "satisfaction": round(sum(r["happy"] for r in part) / len(part), 2),
            "read_via_expert": round(sum(r["llm_free"] for r in reads) / max(1, len(reads)), 2),
            "time_list_via_expert": round(sum(r["llm_free"] for r in others) / max(1, len(others)), 2),
        })
    return {"blocks": blocks, "escalated": stats.get("escalated"), "learning": stats.get("learning", {}).get(
        "experience"), "mean_surprise": stats.get("learning", {}).get("mean_surprise")}


PROJECT = ["Bluebird sprint {n}: the API is {pct}% done", "Bluebird bug #{n} fixed in the parser",
           "Bluebird demo moved to day {n}", "Bluebird 第 {n} 次會議決定先做登入", "Bluebird 部署到 staging，版本 {n}"]
FAMILY = ["my sister Lena called, she starts a new job on day {n}", "我媽媽說週末要來，帶了 {n} 個包子",
          "my dad's checkup went fine, next one in {n} weeks"]
SMALL = ["it rained again today, {n} mm", "had noodles for lunch, number {n}", "今天天氣不錯，{n} 度",
         "watched a random video #{n}", "the bus was {n} minutes late"]
ASK_PROJECT = ["how is Bluebird going", "Bluebird 進度如何", "what did we decide for Bluebird"]
ASK_FAMILY = ["any news from my family", "my sister's job"]


def salience(seed: int = 5, days: int = 60, learn: bool = True) -> dict:
    from aether.components.memory.component import salience as rule
    from aether.components.memory.longterm import DAY, MemoryStore
    from aether.mind.learning import SalienceModel

    rng = random.Random(seed)
    clock = {"now": time.time() - days * DAY}
    store = MemoryStore(":memory:", clock=lambda: clock["now"])
    model = SalienceModel(None)
    kinds: dict[int, str] = {}
    taught: set[int] = set()
    for day in range(days):
        for _ in range(6):
            kind = rng.choice(["project", "project", "family", "small", "small", "small"])
            text = rng.choice({"project": PROJECT, "family": FAMILY, "small": SMALL}[kind]).format(
                n=rng.randint(1, 99), pct=rng.randint(10, 90))
            clock["now"] += rng.uniform(1, 3) * 3600
            importance = model.blend(text, rule(text)) if learn else rule(text)
            record = store.store(f"User: {text} → Aether: noted", kind="episode", importance=importance)
            kinds[record.id] = kind
        for question in rng.sample(ASK_PROJECT, 2) + ([rng.choice(ASK_FAMILY)] if rng.random() < 0.3 else []):
            hits = store.search(question, limit=3)
            if hits and learn:  # as Memory: the top two hits were needed again
                for hit, weight in zip(hits, (1.0, 0.5)):
                    model.learn(hit.text, 1.0, weight)
        for record_id in store.forget(threshold=0.3):
            if learn and record_id not in taught:
                model.learn(store.get(record_id).text, 0.0)
                taught.add(record_id)
        if learn:  # as Memory.teach_salience: not needed for a week counts as unimportant, once
            for record in store.unrecalled(7.0):
                if record.id not in taught:
                    model.learn(record.text, 0.0, weight=0.5)
                    taught.add(record.id)
        clock["now"] = time.time() - (days - day - 1) * DAY

    def mean(values):
        return round(sum(values) / len(values), 3) if values else 0.0

    held_out = {"project": ["Bluebird sprint 99: the API is 95% done", "Bluebird 第 100 次會議決定上線"],
                "family": ["my sister Lena got promoted", "我媽媽下週要來"],
                "small": ["it was sunny today", "今天午餐吃了便當"]}
    learned = {k: mean([model.blend(t, rule(t)) for t in v]) for k, v in held_out.items()}
    ruled = {k: mean([rule(t) for t in v]) for k, v in held_out.items()}
    survived = {k: round(sum(1 for i, kk in kinds.items() if kk == k and not store.get(i).archived) /
                         max(1, sum(1 for kk in kinds.values() if kk == k)), 3) for k in ("project", "family", "small")}
    return {"experience": model.experience, "new_episode_importance": {"learned": learned, "rule": ruled},
            "not_archived_after_60_days": survived}


def main(argv: list[str] | None = None) -> int:
    report = {"when": datetime.now().isoformat(timespec="seconds")}
    report["A_routing"] = {seed: routing(seed=seed, n=240, block=40) for seed in (3, 4, 5)}
    for seed, run in report["A_routing"].items():
        print(f"[A seed {seed}] escalations {run['escalated']}, mean |prediction error| {run['mean_surprise']}")
        for b in run["blocks"]:
            print(f"   {b['requests']:>7}: satisfaction {b['satisfaction']:.0%}  file reads by expert "
                  f"{b['read_via_expert']:.0%}  time/list by expert {b['time_list_via_expert']:.0%}")
    report["B_salience"] = salience()
    report["B_salience_rule_only"] = salience(learn=False)
    b = report["B_salience"]
    print(f"[B] importance of new episodes, learned: {b['new_episode_importance']['learned']}")
    print(f"[B]                         rule only: {b['new_episode_importance']['rule']}")
    print(f"[B] share not archived after 60 days, learned: {b['not_archived_after_60_days']}  ({b['experience']} updates)")
    print(f"[B]                              rule only: {report['B_salience_rule_only']['not_archived_after_60_days']}")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"learning-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
