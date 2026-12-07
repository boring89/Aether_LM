"""AetherLM: the language / reasoning component (spec §53–58).

It only knows Data and Capabilities. It reads user input routed by Core,
and may *request* capabilities; SecurityCore decides whether it is
allowed and the owning component executes (spec §50, principle 5).
"""

from __future__ import annotations

import re
import time

from ...core import AbstractComponent, DataHandle, Schema
from ..memory import ConversationMemory
from .base import ModelBackend, ModelError
from .toolloop import ToolLoop


MEMORY_SEARCH = "Memory.Search"
MIND_ROUTE = "Mind.Route"
IDENTITY_WHO = "Identity.Who"
SIM_REHEARSE = "Sim.Rehearse"
# M17: requests that would change files are rehearsed on a twin first
CHANGES_FILES = re.compile(
    r"\b(write|add|append|insert|create|make|save|delete|remove|erase|clean|tidy|rename|move|edit|fix|change|"
    r"replace|update|correct|rewrite|organi[sz]e|merge|split)\b|寫|加|新增|建立|存|刪|移除|清|整理|改|修|替換|更新|"
    r"重新命名|搬|合併|拆", re.I)
ABOUT_FILES = re.compile(r"\b(files?|folders?|notes?|workspace|document|list|todo)\b|\.\w{1,5}\b|檔|文件|資料夾|工作區|筆記|清單",
                         re.I)
# losing something is what rehearsal is for: these verbs are rehearsed even when no file is named
DESTRUCTIVE = re.compile(r"\b(delete|remove|erase|clean ?up|tidy|get rid of|rename|move|wipe|purge)\b|刪|移除|清掉|清理|"
                         r"整理|重新命名|改名|搬", re.I)
YES = re.compile(r"^\s*(yes|y|yeah|yep|ok|okay|sure|go ahead|do it|please do|confirm|好|好的|可以|是|對|確定|執行|"
                 r"沒問題|行)\b", re.I)
MIND_OBSERVE = "Mind.Observe"


STATUS_CHOICES = ("idle", "thinking", "error")


class AetherLM(AbstractComponent):
    hang_timeout = None  # M15: its work can take minutes; the model and devices have their own timeouts
    tick_interval = 20.0  # M18: retry what was deferred while the model was offline
    name = "AetherLM"

    def __init__(
        self,
        model: ModelBackend,
        memory: ConversationMemory | None = None,
        *,
        input_type: str = "User.Input",
        max_tool_rounds: int = 8,
        capability_timeout: float = 30.0,
        retrieve: int = 3,
        retrieve_timeout: float = 2.0,
        name: str | None = None,
    ):
        super().__init__(name)
        self.model = model
        self.memory = memory
        self.input_type = input_type
        self.capability_timeout = capability_timeout
        self.retrieve = retrieve
        self.retrieve_timeout = retrieve_timeout
        self.last_actions: list[str] = []
        self.last_route: dict | None = None
        self.loop = ToolLoop(self, model, max_tool_rounds, capability_timeout)

        self.deferred: list[tuple[float, str]] = []  # M18: messages that arrived while the model was offline
        self.max_deferred = 20
        self.response_type = f"{self.name}.Response"
        self.status_type = f"{self.name}.Current.Status"

    @property
    def max_tool_rounds(self) -> int:
        return self.loop.max_rounds

    @max_tool_rounds.setter
    def max_tool_rounds(self, value: int) -> None:
        self.loop.max_rounds = value

    def define(self, dmz):
        dmz.subscribe(self.input_type)
        dmz.event(
            self.response_type,
            Schema.struct(text=str, actions=Schema(list, optional=True)),
            "Natural-language reply, plus the capability calls that actually ran (capability:status)",
        )
        dmz.current(self.status_type, Schema(str, choices=STATUS_CHOICES), "What AetherLM is doing")

    def on_initialize(self):
        if self.memory is None:
            self.memory = ConversationMemory()
        self.push(self.status_type, "idle")

    def on_data(self, handle: DataHandle):
        if handle.name != self.input_type:
            return

        value = handle.value
        text = value.get("text") if hasattr(value, "get") else value
        if not isinstance(text, str) or not text.strip():
            return

        self.push(self.status_type, "thinking")
        try:
            reply = self.respond(text)
        except ModelError as exc:
            # The model backend being down is an operational condition, not a bug.
            self._error_count += 1
            self.log.warning("model unavailable: %s", exc)
            self._defer(text, exc)
            self.push(self.status_type, "error")
            return
        except Exception as exc:
            self._report_error(exc)
            raise

        self.push(self.response_type, {"text": reply, "actions": self.last_actions})
        self.push(self.status_type, "idle")

    # ------------------------------------------------------------------
    # M18: the model is offline (restarting, swapped, the machine asleep): keep the message, answer later
    # ------------------------------------------------------------------

    def _defer(self, text: str, exc: Exception) -> None:
        if self.memory is not None and self.memory.messages and self.memory.messages[-1] == {"role": "user",
                                                                                            "content": text}:
            self.memory.messages.pop()  # answered later, as one exchange
        if len(self.deferred) < self.max_deferred:
            self.deferred.append((time.time(), text))
        zh = bool(re.search(r"[㐀-鿿]", text))
        notice = (f"（我現在無法思考：語言模型離線中（{exc}）。等它回來我就回答這則訊息。）" if zh else
                  f"(I can't think right now: the language model is offline ({exc}). "
                  "I'll answer this when it's back.)")
        self.push(self.response_type, {"text": notice, "actions": ["deferred"]})

    def tick(self):
        if not self.deferred:
            return
        when, text = self.deferred[0]
        try:
            reply = self.respond(text)
        except ModelError:
            if self.memory is not None and self.memory.messages and self.memory.messages[-1].get("content") == text:
                self.memory.messages.pop()
            return  # still offline: try again next tick
        self.deferred.pop(0)
        waited = int(time.time() - when)
        prefix = (f"（{waited // 60} 分鐘前你問：{text[:60]}）\n" if re.search(r"[㐀-鿿]", text)
                  else f"(You asked {waited // 60} min ago: {text[:60]})\n")
        self.push(self.response_type, {"text": prefix + reply, "actions": self.last_actions})
        self.push(self.status_type, "idle")

    def _report_error(self, exc: Exception) -> None:
        self.push(self.status_type, "error")
        self.push(self.response_type, {"text": f"[AetherLM error] {exc}"})

    def _allowed(self, capability: str) -> bool:
        return any(c.name == capability for c in self.capabilities())

    def route(self, text: str) -> dict | None:
        """Ask the Mind (M11) how to handle ``text``; None when there is no Mind."""
        if not self._allowed(MIND_ROUTE):
            return None
        ticket = self.request(MIND_ROUTE, {"text": text})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        return result.value if result.ok else None

    def _observe(self, text: str, route: dict, used: list[str], widened: bool = False,
                 expert_failed: bool = False, failures: int = 0) -> None:
        if self._allowed(MIND_OBSERVE):
            self.request(MIND_OBSERVE, {"text": text, "route": route, "used": used, "widened": widened,
                                        "expert_failed": expert_failed, "failures": failures})

    def _run_expert(self, text: str, route: dict) -> str | None:
        """Make the expert's calls as AetherLM; None (back to the LLM) if any fails."""
        from ...mind.experts import render

        plan = route["expert"]
        results, actions = [], []
        for call in plan["calls"]:
            ticket = self.request(call["capability"], call["params"])
            outcome = ticket.wait(self.capability_timeout) if ticket.ok else ticket.result
            actions.append(f"{call['capability']}:{outcome.status}")
            if not outcome.ok:
                self.log.info("expert %s fell back to the LLM: %s %s", plan["expert"], outcome.code, outcome.message)
                return None
            results.append(outcome.value)
        self.last_actions = actions
        return render(plan["expert"], text, plan, results)

    def respond(self, text: str) -> str:
        assert self.memory is not None

        pending, self._pending_plan = getattr(self, "_pending_plan", None), None
        if pending is not None and YES.match(text):
            self.memory.add_user(text)
            reply = self._apply(pending, confirmed=True)
            self.memory.add_assistant(reply)
            return reply

        self.memory.add_user(text)
        route = self.route(text)
        self.last_route = route
        if route and route.get("expert"):
            reply = self._run_expert(text, route)
            if reply is not None:
                self._observe(text, route, [a.split(":")[0] for a in self.last_actions])
                self.memory.add_assistant(reply)
                return reply
            self._observe(text, route, [], expert_failed=True)
            route = {**route, "expert": None, "tools": None, "retrieve": self.retrieve, "max_rounds": None}

        rehearsed = self.rehearse(text)
        if rehearsed is not None:
            self.memory.add_assistant(rehearsed)
            return rehearsed

        messages = list(self.memory.get_messages())

        recalled = "\n\n".join(part for part in (self.who_am_i(),
                                                  self.recall(text, route["retrieve"] if route else None)) if part)
        if recalled:
            # Many chat templates (Qwen's included) accept one system message, first.
            if messages and messages[0]["role"] == "system":
                messages[0] = {"role": "system", "content": f"{messages[0]['content']}\n\n{recalled}"}
            else:
                messages.insert(0, {"role": "system", "content": recalled})

        if route:
            focus = tuple(route["tools"]) if route["tools"] is not None else None
            result = self.loop.run(messages, focus=focus, max_rounds=route["max_rounds"])
            failures = sum(1 for _, status in result.tool_uses if not status.startswith("COMPLETED"))
            self._observe(text, route, [capability for capability, _ in result.tool_uses], result.widened,
                          failures=failures)
        else:
            result = self.loop.run(messages)
        # Ground truth for the user, independent of what the model says it did.
        self.last_actions = [f"{capability}:{status}" for capability, status in result.tool_uses]
        self.memory.add_assistant(result.text)
        return result.text

    # ------------------------------------------------------------------
    # M17: rehearse, then act
    # ------------------------------------------------------------------

    def rehearse(self, text: str) -> str | None:
        """Rehearse a file-changing request on a twin; the reply, or None to handle it the usual way."""
        if (not ((CHANGES_FILES.search(text) and ABOUT_FILES.search(text)) or DESTRUCTIVE.search(text))
                or not self._allowed(SIM_REHEARSE)):
            return None
        history = [m for m in self.memory.get_messages()[:-1] if m["role"] in ("user", "assistant")]
        ticket = self.request(SIM_REHEARSE, {"text": text, "history": history[-8:]})
        result = ticket.wait(900) if ticket.ok else ticket.result
        if not result.ok:
            self.log.info("rehearsal unavailable (%s %s); acting directly", result.code, result.message)
            return None
        plan = result.value
        self.last_rehearsal = plan
        if plan["verdict"] == "none":
            self.last_actions = [f"(rehearsed) {a}" for a in plan["tool_uses"]]
            return plan["reply"]
        if plan["verdict"] == "apply":
            return self._apply(plan)
        self._pending_plan = plan
        zh = bool(re.search(r"[㐀-鿿]", text))
        flags = "\n".join(f"- {f}" for f in plan["flags"])
        if zh:
            return (f"我先在工作區的分身上預演了一次，結果有幾點需要你確認：\n{flags}\n\n"
                    f"實際會造成的變更：\n{plan['describe']}\n\n要照這樣執行嗎？（好 / 不要）")
        return (f"I rehearsed this on a copy of the workspace first, and something needs your OK:\n{flags}\n\n"
                f"What it would change:\n{plan['describe']}\n\nShall I go ahead? (yes / no)")

    def _apply(self, plan: dict, confirmed: bool = False) -> str:
        """Make the rehearsed effects real through the FileSystem, exactly as rehearsed."""
        effects, actions, problems = plan["effects_full"], [], []
        for path, old in effects.get("before", {}).items():
            ticket = self.request("FileSystem.ReadFile", {"path": path})
            now = ticket.wait(self.capability_timeout) if ticket.ok else ticket.result
            if not now.ok or now.value != old:
                return ("The files changed since I rehearsed this, so I did nothing. Please ask again."
                        if not re.search(r"[㐀-鿿]", plan.get("reply", "")) else
                        "預演之後檔案已經有變動，所以我沒有執行。請再說一次。")
        writes = [*effects["created"].items(), *effects["modified"].items()]
        for path, content in writes:
            ticket = self.request("FileSystem.WriteFile", {"path": path, "content": content})
            outcome = ticket.wait(self.capability_timeout) if ticket.ok else ticket.result
            actions.append(f"FileSystem.WriteFile:{outcome.status}")
            if not outcome.ok:
                problems.append(f"write {path}: {outcome.code} {outcome.message}")
        for path in effects["deleted"]:
            ticket = self.request("FileSystem.DeleteFile", {"path": path})
            outcome = ticket.wait(max(self.capability_timeout, 180)) if ticket.ok else ticket.result
            actions.append(f"FileSystem.DeleteFile:{outcome.status}")
            if not outcome.ok:
                problems.append(f"delete {path}: {outcome.code} {outcome.message}")
        self.last_actions = actions
        if problems:
            return "Some changes did not go through:\n" + "\n".join(f"- {p}" for p in problems)
        return plan["reply"] if not confirmed else ("Done. " + plan["describe"])

    def who_am_i(self) -> str:
        """The self-model (M14) as a prompt section, cached for a minute ("" without Identity)."""
        if not self._allowed(IDENTITY_WHO):
            return ""
        cached = getattr(self, "_self_cache", None)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        ticket = self.request(IDENTITY_WHO, {"format": "prompt"})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        text = result.value if result.ok and isinstance(result.value, str) else ""
        self._self_cache = (time.monotonic(), text)
        return text

    def recall(self, text: str, limit: int | None = None) -> str:
        """Long-term memories relevant to ``text``, as a prompt section ("" if none or not allowed)."""

        limit = self.retrieve if limit is None else min(limit, max(self.retrieve, limit))
        if self.retrieve <= 0 or limit <= 0 or not self._allowed(MEMORY_SEARCH):
            return ""

        ticket = self.request(MEMORY_SEARCH, {"query": text, "limit": limit})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        if not result.ok or not result.value:
            return ""

        lines = [f"- {hit['text']}" for hit in result.value]
        return "Possibly relevant long-term memories (may be outdated or unrelated):\n" + "\n".join(lines)
