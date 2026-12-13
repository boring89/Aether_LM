"""Attention: turns internal events into task proposals (M2).

A rule table maps an event pattern to a goal template and a priority.
Attention only *proposes*; Tasks decides whether to queue, and SecurityCore
decides what the executor may do. User input is not routed here: chat
answers it directly, and it always comes before background work.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, Callable, Mapping

from ...core import AbstractComponent, DataHandle
from ...perception.router import media_kind


def _not_media(value) -> bool:
    """Images and recordings go to Perception (M10), which needs no LLM task."""
    return media_kind(value["path"]) is None


PROPOSE = "Tasks.Propose"


@dataclass(frozen=True)
class Rule:
    pattern: str
    goal: str
    priority: int = 5
    context: str = ""
    when: Callable[[Mapping], bool] | None = None   # extra condition on the event's value
    executor: str = ""                              # "" = default (Cognition); "Operator" acts in the world (M8)

    def matches(self, name: str, value: Any = None) -> bool:
        if not fnmatchcase(name, self.pattern):
            return False
        if self.when is None:
            return True
        try:
            return bool(self.when(value))
        except (KeyError, TypeError, ValueError):
            return False

    def proposal(self, name: str, value: Any) -> dict:
        fields = dict(value) if isinstance(value, Mapping) else {"value": value}
        proposal = {
            "goal": self.goal.format_map(fields),
            "source": name,
            "priority": self.priority,
        }
        if self.context:
            proposal["context"] = self.context.format_map(fields)
        if self.executor:
            proposal["executor"] = self.executor
        return proposal


DEFAULT_RULES = (
    Rule(
        "Workspace.FileAdded",
        "讀取 workspace 中新加入的檔案 {path}，然後用 Memory.Store 存一則摘要（kind 用 summary）。"
        "摘要以「檔案 {path}：」開頭，寫出重點：主題、人、時間、數字、待辦。",
        priority=5,
        when=_not_media,
    ),
    Rule(
        "Workspace.FileChanged",
        "workspace 中的檔案 {path} 內容有更新。讀取它，然後用 Memory.Store 存一則新的摘要（kind 用 summary），"
        "以「檔案 {path}（更新）：」開頭。",
        priority=4,
        when=_not_media,
    ),
    Rule(
        "Reflection.Due",
        "回顧 context 裡最近的對話，把值得長期記住的事（使用者的偏好、做出的決定、提到的重要事實）"
        "用 Memory.Store 各存一則，kind 用 preference 或 fact，每則要能獨立看懂。沒有值得記的就不要存。"
        "標成「（訪客，不是使用者）」的人說的話，寫成那位訪客的名字說的，絕不寫成「使用者」。"
        "使用者的偏好只能來自標成「使用者」的話；別人指出的你自己的習慣，寫成你自己的事。",
        priority=2,
        context="{transcript}",
    ),
    Rule(
        "Eye.Event",
        "螢幕上出現了重要狀況：「{summary}」。先用 Eye.Describe 看清楚現在的畫面，"
        "再用 Memory.Store 記下發生了什麼、在哪個 app、可能的原因（kind 用 event）。不要操作畫面。",
        priority=6,
        when=lambda value: value["importance"] >= 0.8,
    ),
)


class Attention(AbstractComponent):
    name = "Attention"

    def __init__(self, rules: tuple[Rule, ...] = DEFAULT_RULES, propose: str = PROPOSE,
                 propose_timeout: float = 5.0):
        super().__init__()
        self.rules = tuple(rules)
        self.propose = propose
        self.propose_timeout = propose_timeout

    def define(self, dmz):
        dmz.subscribe(*dict.fromkeys(rule.pattern for rule in self.rules))

    def on_data(self, handle: DataHandle):
        for rule in self.rules:
            if not rule.matches(handle.name, handle.value):
                continue
            try:
                proposal = rule.proposal(handle.name, handle.value)
            except (KeyError, IndexError, ValueError) as exc:
                self.log.warning("rule %s cannot use %s: %s", rule.pattern, handle.name, exc)
                continue

            ticket = self.request(self.propose, proposal)
            result = ticket.wait(self.propose_timeout) if ticket.ok else ticket.result
            if result.ok:
                self.log.info("%s -> task %s", handle.name, json.dumps(result.value))
            else:
                self.log.warning("%s: proposal rejected: %s %s", handle.name, result.code, result.message)


# M8: mail is the closed world's inbound channel. A new message becomes a task
# for the Operator, the only identity that may act in the world on its own.
WORLD_RULES = (
    Rule(
        "Eye.Event",
        "桌面世界的 Mail 收到新郵件（{summary}）。點 Mail 分頁，打開未讀（* 開頭）的郵件讀內容。"
        "如果它請你對這個世界裡的筆記或檔案做事，而且無害，就用 Body 動作完成，並確認畫面顯示了結果"
        "（例如 status 顯示 saved）。最後用 Memory.Store 記下：誰寄的、要求什麼、你做了什麼（kind 用 event）。",
        priority=6,
        when=lambda value: value["kind"] == "mail",
        executor="Operator",
    ),
)
