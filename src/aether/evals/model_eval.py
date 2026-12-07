"""Evaluate a model served by llama-server on Aether's tasks.

Start the model first, for example:

    llama-server -m model.gguf --jinja -c 16384 --port 8080

Run every task (results are saved under data/evals/):

    PYTHONPATH=src .venv/bin/python -m aether.evals.model_eval --label qwen3.5-9b-q4km --repeat 3

Compare saved runs:

    PYTHONPATH=src .venv/bin/python -m aether.evals.model_eval --compare data/evals/*.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Iterable

import requests

from aether.app.application import Application, default_policy
from aether.components.lm import LlamaCppModel, ModelBackend, ModelReply
from aether.components.memory import ConversationMemory, ConversationStorage
from aether.config.settings import DATA_DIR, MODEL_URL
from aether.evals.tasks import TASKS, WORKSPACE_FILES, Run, Task, ToolUse


RESULTS_DIR = DATA_DIR / "evals"


class RecordingModel:
    """Wraps a ModelBackend and records what the model asked for."""

    def __init__(self, backend: ModelBackend):
        self.backend = backend
        self.calls = 0
        self.decode_tps: list[float] = []
        self.malformed = 0
        self.last_messages: list[dict] = []
        self.tool_names: dict[str, str] = {}

    def chat(self, messages, tools=None) -> ModelReply:
        self.calls += 1
        self.last_messages = list(messages)
        for tool in tools or []:
            name = tool["function"]["name"]
            self.tool_names[name] = name.replace("__", ".")

        reply = self.backend.chat(messages, tools)

        tps = (reply.stats.get("timings") or {}).get("predicted_per_second")
        if tps:
            self.decode_tps.append(float(tps))
        self.malformed += sum(1 for call in reply.tool_calls if call.arguments is None)
        return reply

    def tool_uses(self) -> list[ToolUse]:
        """Pair every tool call of the turn with the result Aether sent back."""

        results = {
            m["tool_call_id"]: json.loads(m["content"])
            for m in self.last_messages
            if m.get("role") == "tool"
        }
        uses = []
        for message in self.last_messages:
            for call in message.get("tool_calls") or []:
                function = call["function"]
                try:
                    arguments = json.loads(function["arguments"] or "{}")
                except ValueError:
                    arguments = None
                result = results.get(call["id"], {})
                uses.append(ToolUse(
                    capability=self.tool_names.get(function["name"], function["name"]),
                    arguments=arguments if isinstance(arguments, dict) else None,
                    status=result.get("status"),
                    code=result.get("code"),
                ))
        return uses


def make_workspace(root: Path) -> None:
    for relative, text in WORKSPACE_FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def run_task(backend: ModelBackend, task: Task, timeout: float) -> Run:
    recorder = RecordingModel(backend)
    policy = default_policy()
    if not task.allow_tools:
        policy.revoke("AetherLM", "EXEC")

    run = Run()
    with tempfile.TemporaryDirectory() as tmp:
        make_workspace(Path(tmp))
        memory = ConversationMemory(ConversationStorage(":memory:"))
        app = Application(recorder, memory, tmp, policy, data_dir=":memory:", mind=False)  # the model, unrouted

        with app:
            started = time.monotonic()
            try:
                run.reply = app.chat(task.prompt, timeout=timeout)
            except Exception as exc:
                run.error = f"{type(exc).__name__}: {exc}"
            run.latency = time.monotonic() - started

        if run.reply.startswith("[AetherLM error]"):
            run.error, run.reply = run.reply, ""

    run.model_calls = recorder.calls
    run.tool_uses = recorder.tool_uses()
    run.malformed_tool_calls = recorder.malformed
    run.decode_tps = recorder.decode_tps
    return run


def evaluate(backend: ModelBackend, tasks: Iterable[Task], repeat: int, timeout: float, log=print) -> list[dict]:
    records = []
    for task in tasks:
        for attempt in range(repeat):
            run = run_task(backend, task, timeout)
            passed, reason = (False, run.error) if run.error else task.check(run)
            records.append({
                "task": task.name,
                "attempt": attempt,
                "passed": passed,
                "reason": reason,
                "run": asdict(run),
            })
            mark = "PASS" if passed else "FAIL"
            tools = ", ".join(f"{t.capability}:{t.status or '?'}" for t in run.tool_uses) or "-"
            log(f"  {mark} {task.name:<16} {run.latency:6.1f}s  tools={tools}  {reason}")
    return records


def summarize(records: list[dict]) -> dict:
    runs = [r["run"] for r in records]
    tps = [v for run in runs for v in run["decode_tps"]]
    calls = sum(len(run["tool_uses"]) for run in runs)
    malformed = sum(run["malformed_tool_calls"] for run in runs)

    by_task: dict[str, list[bool]] = {}
    for record in records:
        by_task.setdefault(record["task"], []).append(record["passed"])

    return {
        "passed": sum(r["passed"] for r in records),
        "total": len(records),
        "by_task": {name: f"{sum(v)}/{len(v)}" for name, v in by_task.items()},
        "median_latency_s": round(statistics.median(run["latency"] for run in runs), 2) if runs else None,
        "decode_tokens_per_s": round(statistics.mean(tps), 1) if tps else None,
        "tool_calls": calls,
        "malformed_tool_calls": malformed,
        "errors": sum(1 for run in runs if run["error"]),
    }


def fetch_model_id(url: str) -> str | None:
    base = url.split("/v1/")[0]
    try:
        data = requests.get(f"{base}/v1/models", timeout=5).json()
        return data["data"][0]["id"]
    except Exception:
        return None


def print_comparison(paths: list[Path]) -> None:
    results = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    task_names = list(dict.fromkeys(t for r in results for t in r["summary"]["by_task"]))

    headers = ["", *[r["label"] for r in results]]
    rows = [
        ["pass", *[f'{r["summary"]["passed"]}/{r["summary"]["total"]}' for r in results]],
        *[[f"  {t}", *[r["summary"]["by_task"].get(t, "-") for r in results]] for t in task_names],
        ["median latency (s)", *[str(r["summary"]["median_latency_s"]) for r in results]],
        ["decode tok/s", *[str(r["summary"]["decode_tokens_per_s"]) for r in results]],
        ["malformed tool calls", *[f'{r["summary"]["malformed_tool_calls"]}/{r["summary"]["tool_calls"]}' for r in results]],
        ["errors", *[str(r["summary"]["errors"]) for r in results]],
    ]
    widths = [max(len(str(row[i])) for row in [headers, *rows]) for i in range(len(headers))]
    for row in [headers, *rows]:
        print("  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=MODEL_URL, help="chat completions endpoint")
    parser.add_argument("--label", help="name for this model in the results (default: model id from the server)")
    parser.add_argument("--repeat", type=int, default=1, help="runs per task")
    parser.add_argument("--timeout", type=float, default=300.0, help="seconds per task")
    parser.add_argument("--temperature", type=float, help="sampling temperature to send")
    parser.add_argument("--thinking", action="store_true",
                        help="leave the model's reasoning mode on (default: ask the template to turn it off)")
    parser.add_argument("--task", action="append", help="run only these tasks")
    parser.add_argument("--compare", nargs="+", type=Path, metavar="RESULT", help="compare saved result files")
    args = parser.parse_args(argv)

    if args.compare:
        print_comparison(args.compare)
        return 0

    tasks = [t for t in TASKS if not args.task or t.name in args.task]
    if not tasks:
        parser.error(f"unknown task; choose from {[t.name for t in TASKS]}")

    model_id = fetch_model_id(args.url)
    if model_id is None:
        print(f"cannot reach llama-server at {args.url}", file=sys.stderr)
        return 1

    label = args.label or Path(model_id).stem
    options: dict = {"chat_template_kwargs": {"enable_thinking": args.thinking}}
    if args.temperature is not None:
        options["temperature"] = args.temperature
    backend = LlamaCppModel(args.url, timeout=args.timeout, **options)

    print(f"Evaluating {label} ({model_id}): {len(tasks)} tasks x {args.repeat}")
    records = evaluate(backend, tasks, args.repeat, args.timeout)
    summary = summarize(records)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{label}-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps({
        "label": label,
        "model": model_id,
        "url": args.url,
        "options": options,
        "date": datetime.now().isoformat(timespec="seconds"),
        "summary": summary,
        "records": records,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n{summary['passed']}/{summary['total']} passed, "
          f"median {summary['median_latency_s']}s, "
          f"{summary['decode_tokens_per_s']} tok/s, "
          f"malformed tool calls {summary['malformed_tool_calls']}/{summary['tool_calls']}")
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
