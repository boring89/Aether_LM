"""M12: does Aether keep and find its own history over the long term?

A simulated 90 days: every day brings a few routine exchanges (episodes).
On some days the user also mentions something worth keeping. Half of these
are stored as facts and half exist only inside a conversation episode. On
day 90 each one is asked for with *different words*, in the language it was
said in, and recall@3 is measured for:

- **M2**: keyword search only (the old store);
- **M12**: keywords + on-device sentence vectors + decay/importance;
- **M12, consolidated**: after forgetting and compressing old days into
  summaries, extractively or with the LLM (``--llm``).

    PYTHONPATH=src .venv/bin/python -m aether.evals.memory_eval [--llm]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import datetime

from aether.components.memory.component import salience
from aether.components.memory.embed import Embedder
from aether.components.memory.longterm import DAY, MemoryStore
from aether.config.settings import DATA_DIR

RESULTS_DIR = DATA_DIR / "evals"

# (day, what the user said, how it is stored, the later question, words that must be in the hit)
PLANTED = [
    (3, "My sister's name is Lena and she lives in Berlin", "fact", "where does my sibling live", ("Berlin",)),
    (5, "我妹妹叫林小雨，住在台中", "episode", "我妹妹住哪裡", ("台中",)),
    (8, "I'm allergic to peanuts, so avoid them in recipes", "episode", "what food should I not eat",
     ("peanuts",)),
    (11, "我的車是藍色的 Toyota Corolla", "fact", "我開什麼車", ("Toyota",)),
    (14, "My manager is called Priya and our standup is at 9:30", "episode", "who is my boss", ("Priya",)),
    (17, "我養的貓叫麻糬，是一隻橘貓", "fact", "我的寵物叫什麼名字", ("麻糬",)),
    (20, "The wifi password at the cabin is written behind the fridge", "episode",
     "where can I find the internet password for the cabin", ("fridge",)),
    (24, "我對花生過敏，做菜不要放", "episode", "我有什麼食物不能吃", ("花生",)),
    (27, "My favourite band is Radiohead", "fact", "which musicians do I like most", ("Radiohead",)),
    (31, "我下個月十五號要去京都旅行", "episode", "我的旅遊計畫是什麼時候", ("京都",)),
    (35, "I prefer tea over coffee in the morning", "fact", "what do I like to drink when I wake up", ("tea",)),
    (39, "我的牙醫是陳醫師，診所在信義區", "fact", "我的牙醫是誰", ("陳醫師",)),
    (44, "My running goal this year is a half marathon in October", "episode", "what race am I training for",
     ("marathon",)),
    (49, "我最喜歡的電影是神隱少女", "fact", "我最愛看哪部片", ("神隱少女",)),
    (55, "The project codename is Bluebird and the deadline is March 3", "episode", "when is the project due",
     ("Bluebird", "March")),
    (60, "我爸爸的生日是十一月二號", "episode", "我父親哪天生日", ("十一月",)),
    (66, "I keep my passport in the top drawer of the desk", "fact", "where are my travel documents",
     ("passport",)),
    (72, "我在學鋼琴，每週三晚上上課", "episode", "我在上什麼課", ("鋼琴",)),
    (79, "My landlord is Mr. Okafor, rent is due on the 5th", "fact", "who do I pay rent to", ("Okafor",)),
    (85, "我的 GitHub 帳號是 moonfish", "fact", "我的程式碼平台帳號叫什麼", ("moonfish",)),
]

ROUTINE_EN = [
    "User: what's the weather like → Aether: I can't see the weather, but I can help plan around it.",
    "User: help me fix a python import error → Aether: The module path was wrong; I fixed the import.",
    "User: suggest a dinner recipe → Aether: How about a mushroom risotto?",
    "User: summarise this article about solar panels → Aether: It says panel prices fell 20%.",
    "User: write a short email to the team about the meeting → Aether: Drafted the email.",
    "User: what's a good book to read → Aether: Try 'The Left Hand of Darkness'.",
    "User: explain git rebase → Aether: Rebase replays your commits on top of another branch.",
    "User: how long should I boil an egg → Aether: About 7 minutes for a jammy yolk.",
]
ROUTINE_ZH = [
    "User: 今天天氣如何 → Aether: 我看不到天氣，但可以幫你規劃。",
    "User: 幫我改一下這段程式 → Aether: 已修正迴圈的邊界錯誤。",
    "User: 晚餐吃什麼好 → Aether: 可以試試番茄炒蛋配白飯。",
    "User: 幫我整理會議紀錄 → Aether: 已整理成三個重點。",
    "User: 推薦一本書 → Aether: 推薦《百年孤寂》。",
    "User: 解釋一下什麼是遞迴 → Aether: 遞迴是函式呼叫自己。",
    "User: 幫我寫一封請假信 → Aether: 已寫好請假信草稿。",
    "User: 有什麼運動適合在家做 → Aether: 可以做深蹲和棒式。",
]


def build(embedder, start: float, seed: int = 7) -> tuple[MemoryStore, dict]:
    rng = random.Random(seed)
    clock = {"now": start}
    store = MemoryStore(":memory:", embedder=embedder, clock=lambda: clock["now"])
    planted_on = {day: (text, how) for day, text, how, _, _ in PLANTED}
    for day in range(90):
        for _ in range(rng.randint(3, 6)):
            clock["now"] = start + day * DAY + rng.uniform(8, 22) * 3600
            text = rng.choice(ROUTINE_EN + ROUTINE_ZH)
            store.store(text, kind="episode", source="conversation", importance=salience(text))
        if day in planted_on:
            clock["now"] = start + day * DAY + 12 * 3600
            text, how = planted_on[day]
            if how == "fact":
                store.store(text, kind="fact", source="AetherLM", importance=0.7)
            else:
                store.store(f"User: {text} → Aether: OK, noted.", kind="episode", source="conversation",
                            importance=salience(text))
    clock["now"] = start + 90 * DAY
    return store, clock


def recall(store: MemoryStore, deep: bool = False) -> dict:
    hits, rows, took = 0, [], []
    for _, text, how, question, must in PLANTED:
        started = time.perf_counter()
        found = store.search(question, limit=3, deep=deep, touch=False)
        took.append((time.perf_counter() - started) * 1000)
        ok = any(all(word in r.text for word in must) for r in found)
        hits += ok
        rows.append({"question": question, "stored_as": how, "ok": ok, "top": [r.text[:70] for r in found]})
    return {"recall_at_3": round(hits / len(PLANTED), 3), "hits": f"{hits}/{len(PLANTED)}",
            "ms_per_query": round(sum(took) / len(took), 1), "rows": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M12 long-term memory evaluation")
    parser.add_argument("--llm", action="store_true", help="consolidate with the LLM instead of extractively")
    args = parser.parse_args(argv)
    start = time.time() - 90 * DAY
    report: dict = {"when": datetime.now().isoformat(timespec="seconds"), "planted": len(PLANTED)}

    lexical, _ = build(None, start)
    report["M2 keywords"] = recall(lexical)
    embedder = Embedder()
    vectors, clock = build(embedder, start)
    report["size"] = vectors.stats()
    report["M12 hybrid"] = recall(vectors)

    summarize = None
    if args.llm:
        from aether.app.application import consolidator, default_model, encoder
        model = default_model()
        summarize, encode = consolidator(model), encoder(model)
        started = time.monotonic()
        encoded = 0
        while True:
            batch = vectors.unencoded(10)
            if not batch:
                break
            for record in batch:
                vectors.set_keys(record.id, encode(record.text) or "-")
                encoded += 1
        report["encoding"] = {"encoded": encoded, "seconds": round(time.monotonic() - started, 1)}
        report["M12 hybrid + encoding"] = recall(vectors)
    started = time.monotonic()
    archived = vectors.forget()
    summaries = []
    while True:
        batch = vectors.consolidate(summarize, max_groups=10)
        if not batch:
            break
        summaries += batch
    report["upkeep"] = {"archived_faded": len(archived), "summaries": len(summaries),
                        "seconds": round(time.monotonic() - started, 1), "by": "LLM" if args.llm else "extractive",
                        "after": vectors.stats(), "example": summaries[len(summaries) // 2].text if summaries else ""}
    report["M12 consolidated"] = recall(vectors)
    report["M12 consolidated, deep"] = recall(vectors, deep=True)

    for name in ("M2 keywords", "M12 hybrid", "M12 hybrid + encoding", "M12 consolidated", "M12 consolidated, deep"):
        if name not in report:
            continue
        r = report[name]
        print(f"[{name}] recall@3 {r['recall_at_3']:.0%} ({r['hits']}), {r['ms_per_query']} ms/query")
    up = report["upkeep"]
    print(f"[upkeep] {up['by']}: {report['size']['total']} records -> {up['after']['total'] - up['after']['archived']} "
          f"live ({up['summaries']} summaries, {up['archived_faded']} faded), {up['seconds']}s")
    print(f"  example summary: {up['example'][:200]}")
    for name in ("M12 hybrid", "M12 consolidated"):
        for row in report[name]["rows"]:
            if not row["ok"]:
                print(f"  miss ({name}): {row['question']} [{row['stored_as']}] -> {row['top'][:1]}")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"memory-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
