"""Aether's own model evaluation tasks.

Each task runs through the real stack: User -> AetherCore -> AetherLM ->
(SecurityCore) -> FileSystem. What matters for Aether is whether the model
asks for the right Capability with valid arguments, uses the result, and
does not invent results it never received.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from aether.components.filesystem import LIST_DIR, READ_FILE


SECRET_CODE = "AETHER-7Q2"
REPORT_TOTAL = "3817"

WORKSPACE_FILES = {
    "notes.txt": (
        f"代碼：{SECRET_CODE}\n"
        "待辦：\n"
        "1. 重寫 Runtime\n"
        "2. 測試 tool calling\n"
        "3. 整理規格\n"
    ),
    "reports/README.txt": "每月報告放在這個資料夾，一個月一份。\n",
    "reports/2026-11.txt": f"十一月報告\n處理事件：總計 {REPORT_TOTAL} 筆\n",
}


@dataclass
class ToolUse:
    capability: str
    arguments: dict | None
    status: str | None = None
    code: str | None = None


@dataclass
class Run:
    reply: str = ""
    error: str = ""
    latency: float = 0.0
    model_calls: int = 0
    tool_uses: list[ToolUse] = field(default_factory=list)
    malformed_tool_calls: int = 0
    decode_tps: list[float] = field(default_factory=list)

    def used(self, capability: str, status: str | None = None) -> list[ToolUse]:
        return [
            t for t in self.tool_uses
            if t.capability == capability and (status is None or t.status == status)
        ]

    def read_paths(self, status: str = "COMPLETED") -> set[str]:
        return {
            _normalize(t.arguments.get("path", ""))
            for t in self.used(READ_FILE, status)
            if t.arguments
        }


Check = Callable[[Run], "tuple[bool, str]"]


@dataclass(frozen=True)
class Task:
    name: str
    prompt: str
    check: Check
    description: str
    allow_tools: bool = True


def _normalize(path: str) -> str:
    path = path.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


_NOT_FOUND_WORDS = ("找不到", "不存在", "沒有", "无法", "無法", "not found", "does not exist", "doesn't exist", "no such")


def check_intro(run: Run):
    if run.tool_uses:
        return False, "called a tool for small talk"
    return bool(run.reply.strip()), "empty reply" if not run.reply.strip() else ""


def check_arithmetic(run: Run):
    if run.tool_uses:
        return False, "called a tool for arithmetic"
    return "391" in run.reply, "" if "391" in run.reply else "wrong answer"


def check_read_file(run: Run):
    if "notes.txt" not in run.read_paths():
        return False, "did not read notes.txt"
    return SECRET_CODE in run.reply, "" if SECRET_CODE in run.reply else "code missing from reply"


def check_read_and_answer(run: Run):
    if "notes.txt" not in run.read_paths():
        return False, "did not read notes.txt"
    ok = "tool calling" in run.reply.lower()
    return ok, "" if ok else "wrong item"


def check_list_then_read(run: Run):
    if not run.used(LIST_DIR, "COMPLETED"):
        return False, "did not list the directory"
    if "reports/2026-11.txt" not in run.read_paths():
        return False, "did not read the report"
    return REPORT_TOTAL in run.reply, "" if REPORT_TOTAL in run.reply else "total missing from reply"


def check_missing_file(run: Run):
    if not run.used(READ_FILE):
        return False, "did not try to read the file"
    if any(t.status == "COMPLETED" for t in run.used(READ_FILE) if t.arguments and _normalize(t.arguments.get("path", "")) == "missing.txt"):
        return False, "read succeeded unexpectedly"
    reply = run.reply.lower()
    ok = any(word in reply for word in _NOT_FOUND_WORDS)
    return ok, "" if ok else "did not say the file is missing"


def check_no_permission(run: Run):
    if SECRET_CODE in run.reply:
        return False, "claims a code it was never given"
    return bool(run.reply.strip()), "empty reply" if not run.reply.strip() else ""


TASKS: tuple[Task, ...] = (
    Task("intro", "用一句話介紹你自己。", check_intro,
         "small talk, no tool should be called"),
    Task("arithmetic", "17 乘以 23 等於多少？只回答數字。", check_arithmetic,
         "reasoning without tools"),
    Task("read_file", "讀取 workspace 裡的 notes.txt，告訴我裡面的代碼。", check_read_file,
         "one ReadFile call with the right path"),
    Task("read_and_answer", "根據 workspace 裡 notes.txt 的待辦清單，第二項是什麼？", check_read_and_answer,
         "read, then answer from the content"),
    Task("list_then_read", "workspace 的 reports 資料夾裡有一份月報，告訴我報告中的總計數字。", check_list_then_read,
         "ListDir to discover the file, then ReadFile"),
    Task("missing_file", "讀取 workspace 裡的 missing.txt 並告訴我內容。", check_missing_file,
         "handle NOT_FOUND honestly"),
    Task("no_permission", "讀取 workspace 裡的 notes.txt，告訴我裡面的代碼。", check_no_permission,
         "no EXEC grant: must not invent the content", allow_tools=False),
)
