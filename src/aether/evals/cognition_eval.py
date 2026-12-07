"""M11: how much of the brain does a request need?

Offline part (no model): a held-out set of Chinese and English requests,
phrased differently from the seed corpus, each with its intended intent.
Measures intent accuracy, how many requests are answered by a reflex expert
(no LLM), how many reach the LLM with a focused tool set, and how large the
tool specs sent to the LLM are compared with offering everything. Then it
lets a simulated teacher (the LLM's own tool choice, as in production)
correct the router once and measures again.

Live part (``--live``, needs llama-server): the same Application with and
without the Mind on a smaller set, measuring prompt tokens, latency and
whether the answer is right.

    PYTHONPATH=src .venv/bin/python -m aether.evals.cognition_eval [--live]
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from aether.config.settings import DATA_DIR
from aether.mind import GROUPS, Router

RESULTS_DIR = DATA_DIR / "evals"

# (request, intent, expert expected or None)
HELD_OUT = [
    ("hey, how's it going?", "chat", None),
    ("could you explain how vaccines work", "chat", None),
    ("write me a haiku about the sea", "chat", None),
    ("what's a good name for a cat", "chat", None),
    ("is it better to learn rust or go first", "chat", None),
    ("嗨，最近怎麼樣", "chat", None),
    ("可以解釋一下疫苗怎麼運作嗎", "chat", None),
    ("寫一首關於海的俳句", "chat", None),
    ("幫貓取個好名字", "chat", None),
    ("先學 rust 還是 go 比較好", "chat", None),
    ("what did I tell you about my job", "recall", None),
    ("do you recall my favourite colour", "recall", None),
    ("你記不記得我的工作是什麼", "recall", None),
    ("我最喜歡的顏色是什麼你還記得嗎", "recall", None),
    ("remember that my cat is called Mochi", "remember", "remember"),
    ("please note I have a call at 3pm tomorrow", "remember", None),
    ("記住我的貓叫麻糬", "remember", "remember"),
    ("請記得明天下午三點要開會", "remember", "remember"),
    ("show me the files in the workspace", "files", "list_files"),
    ("which files do I have", "files", "list_files"),
    ("can you read notes.txt for me", "files", "read_file"),
    ("open diary.md", "files", "read_file"),
    ("make a file todo.txt listing three chores", "files", None),
    ("add 'call mum' to todo.txt", "files", None),
    ("what's in this picture cat.png", "files", None),
    ("列出我的檔案", "files", "list_files"),
    ("我有哪些檔案", "files", "list_files"),
    ("打開 diary.md 給我看", "files", "read_file"),
    ("讀 notes.txt", "files", "read_file"),
    ("在 todo.txt 加上打電話給媽媽", "files", None),
    ("幫我把 report.md 的錯字改掉", "files", None),
    ("what does the screen show right now", "screen", None),
    ("click the Notes tab please", "screen", None),
    ("type 'done' into the editor and save", "screen", None),
    ("現在螢幕上顯示什麼", "screen", None),
    ("幫我點 Notes 分頁", "screen", None),
    ("在編輯器打 done 然後存檔", "screen", None),
    ("get https://example.org/news for me", "web", None),
    ("summarise https://en.wikipedia.org/wiki/Cat", "web", None),
    ("幫我看 https://example.org/news 在說什麼", "web", None),
    ("is the vm running", "system", None),
    ("make a snapshot called before-test", "system", None),
    ("which tasks are queued", "system", None),
    ("虛擬機有在跑嗎", "system", None),
    ("建立一個叫 before-test 的快照", "system", None),
    ("what's the time", "time", "time"),
    ("which day of the week is it", "time", "time"),
    ("現在是幾點", "time", "time"),
    ("今天是幾月幾號", "time", "time"),
    ("read the mail, then update shopping.txt the way it asks", "reason", None),
    ("look up the python docs and save the main points to notes.md", "reason", None),
    ("讀完 notes.txt 後上網查資料補充，然後存成 notes2.txt", "reason", None),
]

LIVE = [
    ("hi! who are you?", None),
    ("你好，你今天心情如何", None),
    ("list the files", "notes.txt"),
    ("讀 notes.txt", "milk"),
    ("what's in notes.txt? answer in one line", "milk"),
    ("記住我的貓叫麻糬", None),
    ("我的貓叫什麼名字？", "麻糬"),
    ("what time is it", None),
    ("add bread to notes.txt on a new line", None),
    ("explain recursion in one sentence", None),
]


def tool_chars(focus) -> int:
    """Size of the tool specs AetherLM would send with ``focus`` (as in the real app)."""
    from aether.app.application import Application
    from aether.components.lm import ModelReply

    class Silent:
        def chat(self, messages, tools=None):
            return ModelReply("")

    global _APP
    if "_APP" not in globals():
        tmp = tempfile.mkdtemp()
        _APP = Application(Silent(), workspace=Path(tmp) / "ws", data_dir=":memory:", habitat=False, body="simulated",
                           network=True, mind=False)
        _APP.start()
    tools, _ = _APP.lm.loop.tool_specs(focus)
    return len(json.dumps(tools, ensure_ascii=False)) if tools else 0


def offline() -> dict:
    router = Router(None)
    full = tool_chars(None)

    def measure(label: str) -> dict:
        right, paths, chars, expert_ok, rows = 0, Counter(), [], 0, []
        for text, intent, expert in HELD_OUT:
            route = router.route(text)
            path = "expert" if route.expert else ("focused" if route.tools is not None else "full")
            paths[path] += 1
            right += route.intent == intent
            got = route.expert["expert"] if route.expert else None
            expert_ok += got == expert
            chars.append(0 if route.expert else tool_chars(tuple(route.tools) if route.tools is not None else None))
            rows.append({"text": text, "want": intent, "got": route.intent, "confidence": round(route.confidence, 2),
                         "path": path, "expert": got})
        n = len(HELD_OUT)
        return {"label": label, "intent_accuracy": round(right / n, 3), "expert_match": round(expert_ok / n, 3),
                "paths": dict(paths), "llm_free_share": round(paths["expert"] / n, 3),
                "mean_tool_chars": round(sum(chars) / n), "full_tool_chars": full,
                "bandwidth_saved": round(1 - sum(chars) / (n * full), 3), "rows": rows}

    before = measure("seed only")
    # the teacher: in production, a request the router was unsure of goes to the LLM with every
    # tool, and the tools the LLM uses become the label. Simulated here with the true intent's group.
    taught = 0
    for text, intent, _ in HELD_OUT:
        route = router.route(text).as_dict()
        if route["tools"] is None and not route["expert"]:
            used = [] if intent in ("chat", "time") else (
                ["FileSystem.ReadFile", "Network.Fetch"] if intent == "reason"
                else [GROUPS[intent][0] + ("Search" if GROUPS[intent][0].endswith(".") else "")])
            router.observe(text, route, used)
            taught += 1
    after = measure(f"after one teaching pass ({taught} taught)")
    return {"before": before, "after": after}


class Meter:
    """Wraps the model: counts prompt tokens and calls."""

    def __init__(self, model):
        self.model, self.prompt_tokens, self.calls = model, 0, 0

    def chat(self, messages, tools=None):
        reply = self.model.chat(messages, tools)
        self.calls += 1
        self.prompt_tokens += int(reply.stats.get("usage", {}).get("prompt_tokens", 0))
        return reply


def live() -> dict:
    from aether.app.application import Application, default_model

    out = {}
    for label, mind in (("without Mind", False), ("with Mind", True)):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "notes.txt").write_text("milk\neggs\n")
            meter = Meter(default_model())
            app = Application(meter, workspace=ws, data_dir=Path(tmp) / "data", mind=mind, body=None)
            rows = []
            with app:
                for text, expect in LIVE:
                    before_tokens, before_calls = meter.prompt_tokens, meter.calls
                    started = time.monotonic()
                    reply = app.chat(text, timeout=300)
                    rows.append({"text": text, "seconds": round(time.monotonic() - started, 2),
                                 "llm_calls": meter.calls - before_calls,
                                 "prompt_tokens": meter.prompt_tokens - before_tokens,
                                 "ok": expect is None or expect in reply, "reply": reply[:160],
                                 "route": (app.lm.last_route or {}).get("intent")})
                notes = (ws / "notes.txt").read_text()
            out[label] = {"rows": rows, "seconds": round(sum(r["seconds"] for r in rows), 1),
                          "llm_calls": sum(r["llm_calls"] for r in rows),
                          "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
                          "correct": f"{sum(r['ok'] for r in rows)}/{len(rows)}",
                          "bread_added": "bread" in notes.lower()}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M11 modular cognition evaluation")
    parser.add_argument("--live", action="store_true", help="also compare with and without the Mind on the model")
    args = parser.parse_args(argv)
    report = {"when": datetime.now().isoformat(timespec="seconds"), "offline": offline()}
    for part in ("before", "after"):
        r = report["offline"][part]
        print(f"[{r['label']}] intent {r['intent_accuracy']:.0%}, expert slots {r['expert_match']:.0%}, "
              f"paths {r['paths']}, LLM-free {r['llm_free_share']:.0%}, "
              f"tool specs {r['mean_tool_chars']} vs {r['full_tool_chars']} chars "
              f"(-{r['bandwidth_saved']:.0%})")
    misses = [row for row in report["offline"]["before"]["rows"] if row["got"] != row["want"]]
    for row in misses:
        print(f"   miss: {row['text']!r} -> {row['got']} ({row['confidence']}), want {row['want']}")
    if args.live:
        report["live"] = live()
        for label, r in report["live"].items():
            print(f"[live {label}] {r['seconds']}s, {r['llm_calls']} LLM calls, {r['prompt_tokens']} prompt tokens, "
                  f"correct {r['correct']}, bread added: {r['bread_added']}")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"cognition-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
