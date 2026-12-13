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
from aether.textutil import squeeze


MEMORY_SEARCH = "Memory.Search"
MIND_ROUTE = "Mind.Route"
IDENTITY_WHO = "Identity.Who"
IDENTITY_SEARCH = "Identity.Search"
DRIVES_PROGRAM = "Drives.Program"
PROGRAM = re.compile(r"程式|程序|代碼|代码|program|\bcode\b", re.I)
# "you said / you mentioned…": what Aether said itself is looked up in its conversation log (12-10)
KNOWLEDGE_ABOUT = "Knowledge.About"
# M31: "what do you know about…", "have you heard of…": its knowledge map is looked up
KNOWS = re.compile(r"知道|了解|瞭解|認識|懂|聽過|讀過|學過|關於|\bknow\b|\babout\b|\bheard of\b|\blearn", re.I)
SAID = re.compile(r"你.{0,8}(說過|說的|提到|提過|講過|寫過|回我|告訴我)|\byou (said|mentioned|told|wrote|claimed)\b", re.I)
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
# a reply that reports a finished change to files
CLAIMS_DONE = re.compile(r"\b(I('ve| have)? (appended|added|written|wrote|created|deleted|removed|renamed|moved|updated|"
                         r"changed|saved|edited|replaced)|has been (appended|added|written|created|deleted|removed|"
                         r"renamed|moved|updated|changed|saved)|now contains)\b|已(經)?(加|新增|寫|建立|刪|移除|改|更新|"
                         r"儲存|存|搬|重新命名)", re.I)
DRIVES_STATUS = "Drives.Status"
# M23: the mood changes behaviour. A question about how Aether is gets its true state, and a reply
# that sounds fine while something is wrong is corrected.
FEELING = re.compile(r"\bhow (are|r) (you|u)\b|\bhow('s| is) it going\b|\bhow do you feel|\bare you (ok|okay|alright|well)\b|"
                     r"\byour mood\b|\bhow are you feeling|你(現在|今天|最近)?(感覺|心情|狀態|還好|好嗎|怎麼樣|如何)|你好嗎", re.I)
SOUNDS_FINE = re.compile(r"\b(calm|fine|great|good|well|content|peaceful|happy|steady|no (issues|problems))\b|"
                         r"平靜|很好|不錯|還好|良好|開心|一切正常|沒問題|穩定", re.I)
SOUNDS_OFF = re.compile(r"\b(unsettled|uneasy|not right|wrong|off|broken|trouble|problem|issue|worr|tired|low|fault|"
                        r"unhealthy|fail)|不安|不對勁|不太對|問題|故障|異常|疲|低落|擔心|失敗", re.I)


STATUS_CHOICES = ("idle", "thinking", "error")


# M30: a wrong self-report must not be remembered. Asked about a puzzle it had solved an hour before, Aether
# said it had not taken part; the answer was stored and then repeated as fact (12-09). When a reply denies
# something and Aether's own list of what it did lately names that kind of thing, it looks once more.
DENIES = re.compile(r"還沒|尚未|沒有|我沒|並未|不曾|無法得知|\b(not yet|haven'?t|have not|did ?n'?t|did not|never|no record|"
                    r"don'?t (recall|remember))\b", re.I)
DOINGS = re.compile(r"Things you yourself did[^\n]*")
TOPICS = ((re.compile(r"謎|puzzle", re.I), ("played: puzzle",)),
          (re.compile(r"棋|chess", re.I), ("played: chess",)),
          (re.compile(r"冒險|adventure|interactive fiction", re.I), ("played: story",)),
          (re.compile(r"程式|program|\bcode\b", re.I), ("wrote and ran",)),
          (re.compile(r"小考|測驗|quiz", re.I), ("quizzed myself",)),
          (re.compile(r"信|週記|essay|letter", re.I), ("wrote letter", "wrote essay")),
          (re.compile(r"讀|看了|\bread", re.I), ("read ",)),
          (re.compile(r"睡|夢|sleep|slept|dream", re.I), ("slept", "dreamt")))

# M30: how a visitor's message is marked (see on_data); searches and routing use the words without it
# A question about what Aether did, not a remark that happens to name a letter or reading (12-09: "你的信我看了，
# 我一直在思考生命的本質…" had a thoughtful answer replaced by a list of its doings)
ASKS = re.compile(r"[?？]|嗎|有沒有|是否|\b(did|have|were) you\b", re.I)
VISITOR_TAG = re.compile(r"^\[[^\]\n]{1,60}, a visitor and not your user, says:\]\s*")


def offline_notice(exc: Exception, zh: bool, kept: bool = True) -> str:
    """12-10: what to tell when the model call failed. "Offline" for everything misled: most failures were a
    prompt too long for the context, or the shared cache full while Aether was thinking of two things at once."""
    said = str(exc)
    later_zh = "等一下我再試著回答。" if kept else "這則我就先不回了。"
    later_en = "I'll try again in a moment." if kept else "I'll leave this one."
    if "exceeds the available context" in said or "exceed_context_size" in said:
        return (f"（這次要讀的東西太長了：這段話加上我想起的記憶，超過我一次能讀的長度。{later_zh}）" if zh else
                f"(This was too long for me: your message and what I recalled are more than I can read at once. "
                f"{later_en})")
    if "Context size has been exceeded" in said:
        return (f"（我同時在想別的事，思考的空間一時擠滿了。{later_zh}）" if zh else
                f"(I was thinking about something else at the same time and ran out of room. {later_en})")
    return (f"（我現在無法思考：語言模型離線中（{said[:120]}）。" + ("等它回來我就回答這則訊息。）" if kept else "這則我就先不回了。）")
            if zh else f"(I can't think right now: the language model is offline ({said[:120]}). "
            + ("I'll answer this when it's back.)" if kept else "I'll leave this one.)"))



ORIGIN_TAG = {"saw": "saw it", "read": "read it", "told": "was told", "did": "did it", "thought": "my own thought"}


def _memory_line(hit: dict) -> str:
    """One remembered thing for the prompt, with when and how Aether knows it (M36)."""
    marks = [_when(hit["created"])] if hit.get("created") else []
    if ORIGIN_TAG.get(hit.get("origin", "")):
        marks.append(ORIGIN_TAG[hit["origin"]])
    return f"- ({', '.join(marks)}) {hit['text']}" if marks else f"- {hit['text']}"


def _when(created) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(created)))
    except (TypeError, ValueError, OverflowError):
        return "?"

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
        context_tokens: int | None = None,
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
        self.loop = ToolLoop(self, model, max_tool_rounds, capability_timeout, context_tokens=context_tokens)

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
        visitor = value.get("visitor") if hasattr(value, "get") else None
        if visitor:  # M30: someone else talking with Aether; it should know who, in its talk and its memory
            text = f"[{str(visitor)[:40]}, a visitor and not your user, says:] {text}"  # see VISITOR_TAG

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
        if self.memory is not None:
            self.memory.unsay(text)  # answered later, as one exchange
        # 12-10: a visitor's message is not kept for later: the visit is over by then, and the late answer
        # had no one to go to but the user's inbox. The visitor hears the notice and goes on.
        if len(self.deferred) < self.max_deferred and not VISITOR_TAG.match(text):
            self.deferred.append((time.time(), text))
        zh = bool(re.search(r"[㐀-鿿]", text))
        notice = offline_notice(exc, zh, kept=not VISITOR_TAG.match(text))
        self.push(self.response_type, {"text": notice, "actions": ["deferred"]})

    def tick(self):
        if not self.deferred:
            return
        when, text = self.deferred[0]
        try:
            reply = self.respond(text)
        except ModelError:
            if self.memory is not None:
                self.memory.unsay(text)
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

    def stance(self) -> dict:
        """What the drives say about how to behave now (M23); {} without drives."""
        if not self._allowed(DRIVES_STATUS):
            return {}
        ticket = self.request(DRIVES_STATUS, None)
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        return (result.value or {}).get("stance", {}) if result.ok and isinstance(result.value, dict) else {}

    def respond(self, text: str) -> str:
        """Answer ``text``; the mood (M23) decides how careful to be and what must be said."""
        self._stance = stance = self.stance()
        reply = self._respond(text)
        if not stance:
            return reply
        zh = bool(re.search(r"[㐀-鿿]", text))
        extra = ""
        if FEELING.search(text) and stance.get("low") and SOUNDS_FINE.search(reply) and not SOUNDS_OFF.search(reply):
            # the model said it is fine while it is not: the true state goes first
            why = "；".join(stance["reasons_zh"]) if zh else "; ".join(stance["reasons"])
            extra = (f"老實說，我現在覺得{stance['feel_zh']}" + (f"：{why}" if why else "") + "。\n" if zh else
                     f"To be honest, right now I feel {stance['feel']}" + (f": {why}" if why else "") + ".\n")
            reply = extra + reply
        elif stance.get("disclose") and not getattr(self, "_disclosed", False) and not SOUNDS_OFF.search(reply):
            # something inside is broken: say it once per episode, asked or not
            extra = ("\n\n（順帶一提：我有一部分運作不正常，我已經在檢查。這段期間我動檔案前會先問你。）" if zh else
                     "\n\n(By the way: part of me is not working properly and I am checking it. "
                     "Until it is fixed I will ask before I change files.)")
            reply += extra
        if stance.get("disclose"):
            self._disclosed = getattr(self, "_disclosed", False) or bool(extra) or bool(SOUNDS_OFF.search(reply))
        else:
            self._disclosed = False
        return reply

    def _respond(self, text: str) -> str:
        assert self.memory is not None

        pending, self._pending_plan = getattr(self, "_pending_plan", None), None
        if pending is not None and YES.match(text):
            self.memory.add_user(text)
            reply = self._apply(pending, confirmed=True)
            self.memory.add_assistant(reply)
            return reply

        self.memory.add_user(text)
        route = self.route(VISITOR_TAG.sub("", text))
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
        stance = getattr(self, "_stance", None) or {}
        if stance and FEELING.search(text) and messages and messages[-1]["role"] == "user":
            # the question is about Aether itself: its true state goes next to the question
            why = "; ".join(stance.get("reasons") or [])
            messages[-1] = {**messages[-1], "content": f"{text}\n\n[Your actual state right now, from your own "
                            f"senses: you feel {stance['feel']}" + (f"; {why}" if why else "")
                            + ". Answer truthfully from this, in the user's language.]"}

        recalled = "\n\n".join(part for part in (self.who_am_i(),
                                                  self.recall(text, route["retrieve"] if route else None),
                                                  self._on_record(text)) if part)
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
        checked = self._check_self_report(text, result.text, messages)
        if checked is not None:
            result.text = checked
            self.last_actions.append("self-check:looked again")
        self.memory.add_assistant(result.text)
        return result.text

    def _record_about(self, text: str) -> list[str]:
        """The entries of Aether's own record of what it did that are about what ``text`` asks."""
        did = DOINGS.search(self.who_am_i() or "")
        if not did:
            return []
        asked = VISITOR_TAG.sub("", text)
        marks = [mark for topic, group in TOPICS if topic.search(asked) for mark in group]
        entries = re.split(r";\s+(?=\d\d-\d\d \d\d:\d\d |and you read )", did.group(0).split("): ", 1)[-1])
        return [entry.rstrip(".") for entry in entries if any(mark in entry for mark in marks)]

    def _on_record(self, text: str) -> str:
        """Put the part of its own record that a question is about right before the answer: a 9B model
        passed over it in the middle of a long self-model (12-09). 12-10: the whole life log is searched,
        not only the last 48 hours, and "you said…" is looked up in its own earlier words."""
        asked = VISITOR_TAG.sub("", text)
        found = self._record_about(text)
        parts = []
        if ASKS.search(asked) and any(topic.search(asked) for topic, _ in TOPICS) and self._allowed(IDENTITY_SEARCH):
            # Only what is found is said: a search by words can miss (another language), and "no record" would
            # make it deny what it did. Titles of its reading notes (found by meaning) are looked up as well.
            queries = [asked] + [f"read «{t}»" for t in self._noted_titles(asked)]
            for query in queries[:4]:
                ticket = self.request(IDENTITY_SEARCH, {"query": query, "limit": 4})
                result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
                found = found + [line for line in (result.value or []) if line not in found] if result.ok else found
            found = found[:8]
        if found:
            parts.append("About what you are asked now, your own record of what you did says: " + "; ".join(found)
                         + ". Answer from it.")
        if SAID.search(asked):
            said = self._said_about(asked)
            if said:
                parts.append("What you yourself said earlier about this, from your conversation log: "
                             + " | ".join(f"«{s}»" for s in said)
                             + ". It is what you really said; do not deny it, even if you do not remember it.")
        known = self._known_about(asked) if KNOWS.search(asked) else []
        if known:
            parts.append("Your knowledge map (concepts you met, sorted in your sleep; a guide to what you met, "
                         "not proof of facts) holds about this: " + "; ".join(known)
                         + ". Use it to say where you met it and what you connect it with.")
        # asked with the word "program", the newest is meant if none is named; else only one named by its title
        program = self._program_about(asked, named=not PROGRAM.search(asked))
        if program:
            parts.append(f"The program you are asked about, exactly as you wrote it ({program['file']}, "
                         f"«{program['what']}», after reading «{program['reading']}»):\n```python\n{program['code']}\n```"
                         f"\nWhat it really printed:\n```\n{squeeze(program['output'])}\n```\nDescribe only what this code does "
                         "and what it printed. Do not say it does more, and never show other code as if it were this one. "
                         "This code is the truth about the program: if someone describes it differently, say "
                         "kindly what the code really does instead of agreeing. If you described it differently "
                         "earlier in this conversation, say plainly that was wrong and correct it from this code.")
        return "\n\n".join(parts)

    def _known_about(self, text: str) -> list[str]:
        if not self._allowed(KNOWLEDGE_ABOUT):
            return []
        ticket = self.request(KNOWLEDGE_ABOUT, {"query": text[:300], "limit": 3})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        lines = []
        for concept in (result.value or []) if result.ok and isinstance(result.value, list) else []:
            links = ", ".join(f"{l['relation']} {l['name']}" for l in concept.get("links", [])[:6])
            where = ", ".join(f"{s['kind']} «{s['title'][:60]}»" for s in concept.get("from", [])[:3])
            lines.append(f"«{concept['name']}»" + (f" — linked: {links}" if links else "")
                         + (f" — met when you {where}" if where else ""))
        return lines

    def _program_about(self, text: str, named: bool = False) -> dict | None:
        if not self._allowed(DRIVES_PROGRAM):
            return None
        ticket = self.request(DRIVES_PROGRAM, {"query": text, **({"named": True} if named else {})})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        return result.value if result.ok and isinstance(result.value, dict) else None

    def _noted_titles(self, text: str) -> list[str]:
        """Titles from the reading notes that long-term memory finds for ``text`` (by meaning)."""
        from aether.identity.search import read_titles
        if not self._allowed(MEMORY_SEARCH):
            return []
        ticket = self.request(MEMORY_SEARCH, {"query": text, "limit": 5})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        hits = result.value if result.ok and isinstance(result.value, list) else []
        return read_titles([str(h.get("text", "")) if isinstance(h, dict) else str(h) for h in hits])[:3]

    def _said_about(self, text: str) -> list[str]:
        """Aether's own earlier replies about ``text``, from the whole conversation log."""
        from aether.identity.search import search_said
        conn = getattr(getattr(self.memory, "storage", None), "conn", None)
        if conn is None:
            return []
        rows = conn.execute("SELECT id, content FROM messages WHERE role = 'assistant' ORDER BY id DESC LIMIT 2000"
                            ).fetchall()
        return search_said(rows, text)

    def _check_self_report(self, text: str, reply: str, messages: list[dict]) -> str | None:
        """A second answer when the first denies doing something that Aether's own record says it did; the
        new reply, or None to keep the first. The first is not shown again: shown it, the model apologised
        for an answer the person had never seen (12-09)."""
        if not reply or not DENIES.search(reply) or not ASKS.search(VISITOR_TAG.sub("", text)):
            return None
        found = self._record_about(text)
        if not found:
            return None
        topics = [topic for topic, _ in TOPICS if topic.search(VISITOR_TAG.sub("", text))]
        sentences = re.split(r"(?<=[。！？!?\n])", reply)
        if not any(DENIES.search(part) and any(t.search(part) for t in topics) for part in sentences) \
                and not DENIES.search(reply[:6]):  # or it opens with "還沒" / "No,"
            return None  # the denial is about something else
        again = [dict(m) for m in messages]
        note = ("Before you answer: your own record shows that you did this: " + "; ".join(found)
                + ". Your answer must agree with it; do not say you have not done it.")
        if again and again[0]["role"] == "system":
            again[0]["content"] = f"{again[0]['content']}\n\n{note}"
        else:
            again.insert(0, {"role": "system", "content": note})
        try:
            second = self.loop.model.chat(again)
        except ModelError:
            return None
        better = re.sub(r"<think>.*?</think>", "", second.content or "", flags=re.S).strip()
        if not better or better == reply.strip():
            return None
        self.log.warning("looked again at a self-report: %r -> %r", reply[:80], better[:80])
        return better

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
            if CLAIMS_DONE.search(plan["reply"]):
                # the model says it changed something, and the rehearsal shows it changed nothing
                zh = bool(re.search(r"[㐀-鿿]", text))
                return plan["reply"] + ("\n\n（更正：實際上沒有任何檔案被更動。我預演時沒有做出任何變更，請再說一次你要我做什麼。）"
                                        if zh else
                                        "\n\n(Correction: no file was actually changed. My rehearsal made no change at "
                                        "all; please tell me again what you want done.)")
            return plan["reply"]
        zh = bool(re.search(r"[㐀-鿿]", text))
        stance = getattr(self, "_stance", None) or {}
        if plan["verdict"] == "apply" and stance.get("cautious"):
            # M23: not at its best, Aether does not trust a clean rehearsal on its own
            why = "；".join(stance["reasons_zh"]) if zh else "; ".join(stance["reasons"])
            plan = {**plan, "verdict": "confirm", "flags": [*plan.get("flags", []), (
                f"我現在狀態不太好（{why}），所以想先讓你確認" if zh else
                f"I am not at my best right now ({why}), so I would rather you confirm")]}
            self.last_rehearsal = plan
        if plan["verdict"] == "apply":
            return self._apply(plan)
        self._pending_plan = plan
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
        text = VISITOR_TAG.sub("", text)  # search by what was said, not by who said it (12-09)

        limit = self.retrieve if limit is None else min(limit, max(self.retrieve, limit))
        if self.retrieve <= 0 or limit <= 0 or not self._allowed(MEMORY_SEARCH):
            return ""

        ticket = self.request(MEMORY_SEARCH, {"query": text, "limit": limit})
        result = ticket.wait(self.retrieve_timeout) if ticket.ok else ticket.result
        if not result.ok or not result.value:
            return ""

        lines = [_memory_line(hit) for hit in result.value]  # dated: "did you ... today?" needs when (12-09)
        return ("Your own long-term memories that may be relevant: what you did, read and were told (written "
                "in the first person by you; some may be old or unrelated). Each says how you know it: \"saw it\" "
                "is what you really observed (a program's output, a measurement, a picture); \"my own thought\" is "
                "an idea or something you imagined, never evidence of what happened. When you say a program "
                "printed something or that you saw something, it must come from a \"saw it\" memory or from what "
                "you are shown now; if you do not have it, say you do not remember the exact output.\n"
                + "\n".join(lines))
