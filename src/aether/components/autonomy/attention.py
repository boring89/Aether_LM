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
from typing import Any, Mapping

from ...core import AbstractComponent, DataHandle


PROPOSE = "Tasks.Propose"


@dataclass(frozen=True)
class Rule:
    pattern: str
    goal: str
    priority: int = 5
    context: str = ""

    def matches(self, name: str) -> bool:
        return fnmatchcase(name, self.pattern)

    def proposal(self, name: str, value: Any) -> dict:
        fields = dict(value) if isinstance(value, Mapping) else {"value": value}
        proposal = {
            "goal": self.goal.format_map(fields),
            "source": name,
            "priority": self.priority,
        }
        if self.context:
            proposal["context"] = self.context.format_map(fields)
        return proposal


DEFAULT_RULES = (
    Rule(
        "Workspace.FileAdded",
        "讀取 workspace 中新加入的檔案 {path}，然後用 Memory.Store 存一則摘要（kind 用 summary）。"
        "摘要以「檔案 {path}：」開頭，寫出重點：主題、人、時間、數字、待辦。",
        priority=5,
    ),
    Rule(
        "Workspace.FileChanged",
        "workspace 中的檔案 {path} 內容有更新。讀取它，然後用 Memory.Store 存一則新的摘要（kind 用 summary），"
        "以「檔案 {path}（更新）：」開頭。",
        priority=4,
    ),
    Rule(
        "Reflection.Due",
        "回顧 context 裡最近的對話，把值得長期記住的事（使用者的偏好、做出的決定、提到的重要事實）"
        "用 Memory.Store 各存一則，kind 用 preference 或 fact，每則要能獨立看懂。沒有值得記的就不要存。",
        priority=2,
        context="{transcript}",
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
            if not rule.matches(handle.name):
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
