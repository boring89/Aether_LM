"""Reflex experts (M11): requests answered without the LLM.

An expert fires only when the intent module is confident *and* its own
parser finds every slot it needs; otherwise the request goes to the LLM.
An expert does not act itself: it names capability calls, which AetherLM
makes under its own identity (so SecurityCore judges them as usual), and
then renders the reply from the results. A failed call sends the request
back to the LLM.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

_CJK = re.compile(r"[㐀-鿿]")
_FILE = re.compile(r"(?<![\w/.-])((?:[\w-]+/)*[\w-]+\.(?:txt|md|py|json|csv|log|toml|yaml|yml|ini|html|css|js))\b",
                   re.IGNORECASE)
# words that turn "open x.txt" into something more than showing it
_MORE = re.compile(r"write|add|append|create|delete|remove|edit|fix|change|rename|summar|translate|explain|"
                   r"compare|count|why|how|find|check|correct|寫|加|新增|建立|刪|改|修|摘要|總結|翻譯|解釋|"
                   r"比較|找|檢查|為什麼|怎麼|幾", re.IGNORECASE)
_LIST = re.compile(r"\b(list|show|what)\b.*\bfiles?\b|列出.*檔|有哪些檔|檔案列表|哪些檔案", re.IGNORECASE)
_READ = re.compile(r"\b(read|open|show|display|cat|print)\b|讀|打開|開啟|顯示|給我看|裡面寫了什麼|內容",
                   re.IGNORECASE)
_REMEMBER = re.compile(
    r"^\s*(?:please\s+|pls\s+)?(?:remember|note|keep in mind)(?:\s+that)?\s*[:：,]?\s*(?P<en>.+)$"
    r"|^\s*(?:請|幫我)?(?:你要)?(?:記住|記得|記下來|記一下)(?:這件事)?\s*[:：，,]?\s*(?P<zh>.+)$",
    re.IGNORECASE | re.DOTALL)
_TIME = re.compile(r"\btime\b|\bdate\b|\bday\b|幾點|幾號|星期幾|禮拜幾|時間|日期", re.IGNORECASE)

WEEKDAYS_ZH = "一二三四五六日"


def chinese(text: str) -> bool:
    return bool(_CJK.search(text))


@dataclass
class Plan:
    expert: str
    calls: list[dict] = field(default_factory=list)   # {"capability": ..., "params": {...}}
    data: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"expert": self.expert, "calls": self.calls, "data": self.data}


class Expert:
    name = ""
    intent = ""
    min_confidence = 0.5
    # M26: an expert whose parser only accepts explicit commands (anchored, with the command word) may
    # take a request the intent module is unsure about; a long sentence can dilute the intent features
    explicit = False

    def plan(self, text: str) -> Plan | None:
        raise NotImplementedError

    def render(self, text: str, plan: dict, results: list[Any]) -> str:
        raise NotImplementedError


class TimeExpert(Expert):
    name, intent = "time", "time"

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock

    def plan(self, text):
        return Plan(self.name) if _TIME.search(text) and len(text) < 60 else None

    def render(self, text, plan, results):
        now = time.localtime(self.clock())
        if chinese(text):
            return (f"現在是 {now.tm_year} 年 {now.tm_mon} 月 {now.tm_mday} 日（星期{WEEKDAYS_ZH[now.tm_wday]}）"
                    f" {now.tm_hour:02d}:{now.tm_min:02d}。")
        return time.strftime("It is %A, %d %B %Y, %H:%M.", now)


class ListFilesExpert(Expert):
    name, intent = "list_files", "files"

    def plan(self, text):
        if not _LIST.search(text) or _MORE.search(text) or _FILE.search(text):
            return None
        return Plan(self.name, [{"capability": "FileSystem.ListDir", "params": {}}])

    def render(self, text, plan, results):
        entries = results[0] or []
        names = [e.get("name") or e.get("path") if isinstance(e, dict) else str(e) for e in entries]
        if not names:
            return "工作區是空的。" if chinese(text) else "The workspace is empty."
        head = (f"工作區有 {len(names)} 個項目：" if chinese(text)
                else f"The workspace has {len(names)} {'entry' if len(names) == 1 else 'entries'}:")
        return head + "\n" + "\n".join(f"- {n}" for n in names)


class ReadFileExpert(Expert):
    name, intent = "read_file", "files"

    def plan(self, text):
        files = _FILE.findall(text)
        if len(files) != 1 or not _READ.search(text) or _MORE.search(text.replace(files[0], "")):
            return None
        return Plan(self.name, [{"capability": "FileSystem.ReadFile", "params": {"path": files[0]}}],
                    {"path": files[0]})

    def render(self, text, plan, results):
        path, content = plan["data"]["path"], results[0] or ""
        if not content.strip():
            return f"{path} 是空的。" if chinese(text) else f"{path} is empty."
        return f"{path}:\n\n{content}"


class RememberExpert(Expert):
    name, intent = "remember", "remember"
    explicit = True  # "remember …" / 「請記住…」 at the start of the message

    def plan(self, text):
        match = _REMEMBER.match(text)
        if not match:
            return None
        fact = (match.group("en") or match.group("zh") or "").strip().rstrip("。.!！")
        if len(fact) < 3 or "?" in fact or "？" in fact:
            return None
        return Plan(self.name, [{"capability": "Memory.Store",
                                 "params": {"text": fact, "kind": "fact", "importance": 0.7}}], {"fact": fact})

    def render(self, text, plan, results):
        fact = plan["data"]["fact"]
        return f"好，記住了：{fact}" if chinese(text) else f"Got it, I'll remember: {fact}"


EXPERTS: dict[str, Expert] = {e.name: e for e in (TimeExpert(), ListFilesExpert(), ReadFileExpert(),
                                                  RememberExpert())}


def render(name: str, text: str, plan: dict, results: list[Any]) -> str:
    return EXPERTS[name].render(text, plan, results)
