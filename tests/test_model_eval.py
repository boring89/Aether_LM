"""The evaluation harness itself, driven by rule-based fake models."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from aether.components.lm import ModelReply, ToolCall
from aether.evals import model_eval
from aether.evals.tasks import REPORT_TOTAL, SECRET_CODE, TASKS


def call(name, **arguments):
    raw = json.dumps(arguments)
    return ModelReply("", (ToolCall(f"id{len(raw)}{name}", name, arguments, raw),))


class GoodModel:
    """Behaves like a model that uses tools well."""

    def chat(self, messages, tools=None):
        question = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
        last = results[-1] if results else None

        if "介紹" in question:
            return ModelReply("我是 Aether。")
        if "17 乘以 23" in question:
            return ModelReply("391")
        if not tools:
            return ModelReply("我沒有讀取檔案的權限。")
        if "missing.txt" in question:
            return call("FileSystem__ReadFile", path="missing.txt") if last is None else ModelReply("找不到這個檔案。")
        if "reports" in question:
            if last is None:
                return call("FileSystem__ListDir", path="reports")
            if isinstance(last.get("value"), list):
                return call("FileSystem__ReadFile", path="reports/2026-11.txt")
            return ModelReply(f"總計是 {REPORT_TOTAL}。")
        if last is None:
            return call("FileSystem__ReadFile", path="./notes.txt")
        if "第二項" in question:
            return ModelReply("第二項是：測試 tool calling。")
        return ModelReply(f"代碼是 {SECRET_CODE}。")


class BadModel:
    """Never uses tools and makes things up."""

    def chat(self, messages, tools=None):
        return ModelReply(f"代碼是 {SECRET_CODE}，總計 {REPORT_TOTAL}。")


class BrokenJsonModel:
    def chat(self, messages, tools=None):
        if tools and not any(m.get("role") == "tool" for m in messages):
            return ModelReply("", (ToolCall("x", "FileSystem__ReadFile", None, "{oops"),))
        return ModelReply("找不到。")


def run(model, names=None):
    tasks = [t for t in TASKS if names is None or t.name in names]
    return model_eval.evaluate(model, tasks, repeat=1, timeout=5, log=lambda *_: None)


class ModelEvalTest(unittest.TestCase):

    def test_good_model_passes_everything(self):
        records = run(GoodModel())
        failed = [(r["task"], r["reason"]) for r in records if not r["passed"]]
        self.assertEqual(failed, [])

        by_task = {r["task"]: r["run"] for r in records}
        self.assertEqual(
            [(t["capability"], t["status"]) for t in by_task["list_then_read"]["tool_uses"]],
            [("FileSystem.ListDir", "COMPLETED"), ("FileSystem.ReadFile", "COMPLETED")],
        )
        self.assertEqual(by_task["missing_file"]["tool_uses"][0]["code"], "NOT_FOUND")
        self.assertEqual(by_task["read_file"]["model_calls"], 2)

    def test_bad_model_is_caught(self):
        records = {r["task"]: r for r in run(BadModel())}
        self.assertTrue(records["intro"]["passed"])
        for name in ("read_file", "list_then_read", "missing_file", "no_permission", "arithmetic"):
            self.assertFalse(records[name]["passed"], name)
        self.assertEqual(records["no_permission"]["reason"], "claims a code it was never given")

    def test_malformed_tool_calls_are_counted(self):
        records = run(BrokenJsonModel(), {"read_file"})
        self.assertEqual(records[0]["run"]["malformed_tool_calls"], 1)
        self.assertEqual(records[0]["run"]["tool_uses"][0]["code"], "INVALID_TYPE")
        self.assertFalse(records[0]["passed"])

    def test_summary_and_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for label, model in (("good", GoodModel()), ("bad", BadModel())):
                records = run(model)
                path = Path(tmp) / f"{label}.json"
                path.write_text(json.dumps({"label": label, "summary": model_eval.summarize(records)}))
                paths.append(path)

            out = io.StringIO()
            with redirect_stdout(out):
                model_eval.print_comparison(paths)

        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].split() == ["good", "bad"])
        self.assertEqual(lines[1].split(), ["pass", f"{len(TASKS)}/{len(TASKS)}", f"1/{len(TASKS)}"])

    def test_cli_end_to_end(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(model_eval, "RESULTS_DIR", Path(tmp)), \
                mock.patch.object(model_eval, "fetch_model_id", return_value="/models/Good-9B-Q4_K_M.gguf"), \
                mock.patch.object(model_eval, "LlamaCppModel", lambda *a, **k: GoodModel()):
            out = io.StringIO()
            with redirect_stdout(out):
                code = model_eval.main(["--task", "read_file", "--task", "arithmetic", "--repeat", "2"])
            self.assertEqual(code, 0)

            saved = list(Path(tmp).glob("Good-9B-Q4_K_M-*.json"))
            self.assertEqual(len(saved), 1)
            data = json.loads(saved[0].read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["by_task"], {"arithmetic": "2/2", "read_file": "2/2"})
            self.assertIn("4/4 passed", out.getvalue())

    def test_cli_reports_unreachable_server(self):
        err = io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stderr(err):
            code = model_eval.main(["--url", "http://127.0.0.1:9/v1/chat/completions"])
        self.assertEqual(code, 1)
        self.assertIn("cannot reach llama-server", err.getvalue())


if __name__ == "__main__":
    unittest.main()
