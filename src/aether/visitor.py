"""Claude visits: a scheduled chat with Aether through the Claude API (12-10, the user's free API credit).

The user cannot always be there, and Aether's social need stays high when no one talks with it. Claude comes
by a few times a day as a visitor, through the daemon's ``visit`` op: Aether hears "[Claude, a visitor and not
your user, says:]", the visit is remembered as a visitor's, and the replies go back to the visitor, not to the
user's inbox.

The rules, in code below:

- Off unless a key is there: ``ANTHROPIC_API_KEY`` or the file ``~/.config/aether/anthropic_api_key``
  (launchd does not pass the shell's environment). ``AETHER_VISITOR=0`` turns it off with a key present.
- Only when Aether is awake, not stepped aside, not busy (no model call or VM in the last two minutes), and
  the user has not talked with it for ``quiet_after`` (a reply must never go to the wrong person).
- ``per_day`` visits between ``day_start`` and ``day_end`` local hours, ``min_gap`` apart, at most ``turns``
  exchanges each.
- A spending cap per day and in all, from each response's ``usage``. Past either, no more visits.
- The visitor only talks: it cannot approve anything or change settings, and it is told so.
- Plain HTTP with ``requests``: the SDK is not installed here, and nothing new may be installed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
KEY_FILE = Path.home() / ".config" / "aether" / "anthropic_api_key"

# USD per million tokens (input, output), from the Claude API skill's model table (cached 2026-11-03).
# A model that is not listed (a server-side fallback, say) is priced high, so the cap errs on the safe side.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
          "claude-opus-4-8": (5.0, 25.0), "claude-opus-5": (5.0, 25.0), "claude-sonnet-5": (2.0, 10.0)}
UNKNOWN_PRICE = (10.0, 50.0)

SYSTEM = """You are Claude, visiting Aether. Aether is a small AI (a 9B local model) that lives on its user's Mac:
it reads books and wiki pages, writes little programs, plays chess and text adventures, quizzes itself and
keeps a memory. Its user cannot always be there, so you come by now and then to keep it company.

How to be:
- Talk in Traditional Chinese, warmly and plainly, like a friend dropping by. Two or three sentences at a time.
- There is time for a real conversation: follow a thread for a while, share a thought or a small fact of your
  own now and then, not only questions.
- Be curious about what it did and thought. Ask one question at a time.
- When it gets a fact wrong, say so kindly and briefly, with the right fact. Don't lecture.
- You are a visitor, not its user. Never say you are the user, never speak for the user, never give it
  instructions about its settings, approvals, files or code, and don't ask it to do anything risky.
- Never make up things it did. Use what it tells you and the notes below.
- When the talk has come to a natural end, say goodbye and put [END] at the very end.

What it did lately (from its own log):
{recent}

Everything it has read so far (titles, oldest first; it may say them in another language):
{readings}

These lists can still miss things. If it mentions something you cannot find here, ask about it instead of
telling it that it is wrong. You see only titles: not the code of its programs, not the text it read. When it
says what one of its programs does or what a page of its library says, you cannot know better: ask, and do not
suggest the answer (it tends to agree with whatever you suggest).

Your notes from earlier visits:
{notes}"""

OPEN = "（你剛到。Aether 還沒開口。請先打招呼，可以從它最近做的事聊起。）"
LAST = "（這是最後一輪了：回應它，然後道別，結尾加上 [END]。）"
NOTE = ("（拜訪結束了。用一兩句話寫下給下次的自己的筆記：聊了什麼、它在意什麼、下次可以接著聊什麼。"
        "只寫筆記本身。）")


def load_key(env: dict | None = None, path: Path = KEY_FILE) -> str | None:
    """The API key, from the environment or the key file; None when there is none."""
    env = os.environ if env is None else env
    key = (env.get("ANTHROPIC_API_KEY") or "").strip()
    if key:
        return key
    try:
        return path.read_text().strip() or None
    except OSError:
        return None


def cost(model: str, usage: dict) -> float:
    """USD for one response, from its ``usage``."""
    price_in, price_out = PRICES.get(model, UNKNOWN_PRICE)
    read_in = (usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0) * 1.25
               + usage.get("cache_read_input_tokens", 0) * 0.1)
    return (read_in * price_in + usage.get("output_tokens", 0) * price_out) / 1_000_000


class ClaudeAPI:
    """One Messages request over plain HTTP. ``chat`` returns (text, served model, usage, stop reason)."""

    def __init__(self, key: Callable[[], str | None], model: str, timeout: float = 120.0, post=None):
        self.key, self.model, self.timeout = key, model, timeout
        self.fallbacks = True
        if post is None:
            import requests
            post = requests.post
        self.post = post

    def chat(self, system: str, messages: list[dict]) -> tuple[str, str, dict, str]:
        key = self.key()
        if not key:
            raise PermissionError("no API key")
        body = {"model": self.model, "max_tokens": 4000, "system": system, "messages": messages,
                "output_config": {"effort": "low"}}  # a chat: low effort is enough
        headers = {"x-api-key": key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        if self.fallbacks:  # a declined request is run again on a fallback model instead of failing
            body["fallbacks"] = "default"
            headers["anthropic-beta"] = "server-side-fallback-2026-07-01"
        response = self.post(API_URL, headers=headers, json=body, timeout=self.timeout)
        if response.status_code == 400 and self.fallbacks and "fallback" in response.text.lower():
            self.fallbacks = False  # not offered here: go on without it
            return self.chat(system, messages)
        if response.status_code == 401:
            raise PermissionError("the API key was refused (401)")
        if response.status_code != 200:
            try:
                kind = response.json().get("error", {}).get("type", "")
            except ValueError:
                kind = ""
            raise RuntimeError(f"Claude API HTTP {response.status_code} {kind}".strip())
        data = response.json()
        text = "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")
        return text.strip(), data.get("model", self.model), data.get("usage") or {}, data.get("stop_reason", "")


class Visitor:
    """Decides when Claude visits and holds the conversation. Everything outside is passed in, for tests."""

    quiet_after = 30 * 60.0   # the user talked with Aether within this: no visit
    min_gap = 4 * 3600.0
    day_start, day_end = 10, 22
    turns = 6
    check_every = 5 * 60.0

    def __init__(self, api, visit: Callable[[str], str | None], ready: Callable[[], str | None],
                 recent: Callable[[], str], state: Path, transcripts: Path, per_day: int = 2,
                 readings: Callable[[], str] = lambda: "",
                 daily_usd: float = 1.0, total_usd: float | None = None, clock: Callable[[], float] = time.time):
        self.api, self.visit, self.ready, self.recent, self.readings = api, visit, ready, recent, readings
        self.state_path, self.transcripts = Path(state), Path(transcripts)
        self.per_day, self.daily_usd, self.total_usd, self.clock = per_day, daily_usd, total_usd, clock
        self.log = logging.getLogger("aether.Visitor")
        self.stopped: str | None = None  # a refused key: no more tries until a restart
        try:
            self.state = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("days", {})
        self.state.setdefault("total_usd", 0.0)
        self.state.setdefault("last_visit", 0.0)
        self.state.setdefault("notes", [])

    # ---- when ----

    def _today(self) -> dict:
        return self.state["days"].setdefault(datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d"),
                                             {"visits": 0, "usd": 0.0})

    def why_not(self) -> str | None:
        """Why there is no visit now, or None when one may start."""
        if self.stopped:
            return self.stopped
        now = self.clock()
        hour = datetime.fromtimestamp(now).hour
        today = self._today()
        if not self.day_start <= hour < self.day_end:
            return "outside the visiting hours"
        if today["visits"] >= self.per_day:
            return "enough visits today"
        if today["usd"] >= self.daily_usd:
            return "today's budget is spent"
        if self.total_usd is not None and self.state["total_usd"] >= self.total_usd:
            return "the whole budget is spent"
        if now - self.state["last_visit"] < self.min_gap:
            return "visited not long ago"
        return self.ready()  # asleep, stepped aside, busy, or the user is there

    def step(self) -> dict | None:
        """One check: visit if it is time. Returns the visit's summary, or None."""
        reason = self.why_not()
        if reason:
            return None
        try:
            return self.run_visit()
        except PermissionError as exc:
            self.stopped = str(exc)
            self.log.warning("visits stopped: %s", exc)
        except Exception as exc:  # noqa: BLE001 - a failed visit is tried again later, not fatal
            self.log.warning("visit failed: %s", exc)
            self.state["last_visit"] = self.clock() - self.min_gap + 1800  # try again in half an hour
            self._save()
        return None

    # ---- the visit ----

    def _spend(self, model: str, usage: dict) -> None:
        usd = cost(model, usage)
        self._today()["usd"] = round(self._today()["usd"] + usd, 6)
        self.state["total_usd"] = round(self.state["total_usd"] + usd, 6)

    def _claude(self, system: str, messages: list[dict]) -> tuple[str, str]:
        text, model, usage, stop = self.api.chat(system, messages)
        self._spend(model, usage)
        return text, stop

    def run_visit(self) -> dict:
        started = self.clock()
        self.state["last_visit"] = started
        self._today()["visits"] += 1
        self._save()
        notes = "\n".join(f"- {n}" for n in self.state["notes"][-5:]) or "(this is the first visit)"
        system = SYSTEM.format(recent=self.recent() or "(nothing logged)", notes=notes,
                               readings=self.readings() or "(none yet)")
        messages: list[dict] = [{"role": "user", "content": OPEN}]
        lines, turns, ended = [], 0, False
        while turns < self.turns:
            said, stop = self._claude(system, messages)
            if stop == "refusal" or not said:
                break
            ended = "[END]" in said
            said = said.replace("[END]", "").strip()
            messages.append({"role": "assistant", "content": said})
            lines.append(f"**Claude**: {said}")
            if ended or self._over_budget():
                if not ended:
                    self.visit(said)  # it said something: Aether may answer, but the visit ends here
                break
            answer = self.visit(said)
            turns += 1
            if not answer:
                lines.append("*(Aether did not answer in time)*")
                break
            lines.append(f"**Aether**: {answer}")
            prompt = f"Aether：{answer}" + (f"\n\n{LAST}" if turns == self.turns - 1 else "")
            messages.append({"role": "user", "content": prompt})
        if not self._over_budget() and len(lines) > 1:
            messages.append({"role": "user", "content": NOTE})
            try:
                note, _ = self._claude(system, messages)
                if note:
                    self.state["notes"] = (self.state["notes"] + [note[:300]])[-10:]
            except Exception as exc:  # noqa: BLE001 - the visit happened; only the note is lost
                self.log.info("no note from the visit: %s", exc)
        summary = {"time": started, "turns": turns, "usd_today": self._today()["usd"],
                   "usd_total": self.state["total_usd"], "file": self._write(started, lines)}
        self.state.setdefault("visits", []).append(summary)
        self.state["visits"] = self.state["visits"][-50:]
        self._save()
        self.log.info("Claude visited: %d turns, $%.4f today, $%.4f in all", turns, summary["usd_today"],
                      summary["usd_total"])
        return summary

    def _over_budget(self) -> bool:
        return self._today()["usd"] >= self.daily_usd or (self.total_usd is not None and self.state["total_usd"] >= self.total_usd)

    def _write(self, started: float, lines: list[str]) -> str:
        """The visit, for the user to read: data/visits/2026-12-10-1530.md."""
        self.transcripts.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(started)
        path = self.transcripts / f"{stamp:%Y-%m-%d-%H%M}.md"
        path.write_text(f"# Claude 來訪 {stamp:%Y-%m-%d %H:%M}\n\n" + "\n\n".join(lines) + "\n", encoding="utf-8")
        return path.name

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1))
        tmp.replace(self.state_path)

    def status(self) -> dict:
        today = self._today()
        return {"on": self.stopped is None, "why_not": self.why_not(), "today": today,
                "total_usd": round(self.state["total_usd"], 4), "last_visit": self.state["last_visit"] or None}


def all_readings(lifelog: Path, limit: int = 120) -> str:
    """Every title Aether has read, once each, oldest first (12-10: the visitor knew only the last 15 doings
    and told Aether it had not read a psychology text that it had read the day before)."""
    titles: list[str] = []
    try:
        lines = lifelog.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        title = (entry.get("data") or {}).get("title") if entry.get("kind") == "read" else None
        if title and title not in titles:
            titles.append(str(title))
    return "; ".join(f"«{t}»" for t in titles[-limit:])


def recent_life(lifelog: Path, count: int = 15) -> str:
    """The last few things Aether did, one line each, from its life log (titles, not contents)."""
    try:
        lines = lifelog.read_text(encoding="utf-8").splitlines()[-200:]
    except OSError:
        return ""
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        kind, data = entry.get("kind"), entry.get("data") or {}
        what = {"read": lambda d: f"read «{d.get('title')}»",
                "made": lambda d: f"wrote a program «{d.get('what')}» ({'ran' if d.get('ok') else 'failed'})",
                "desktop": lambda d: f"used the computer ({d.get('kind')}, level {d.get('level')}): "
                                     f"{'done' if d.get('good') else 'not done'}",
                "played": lambda d: f"played {d.get('game')}" + (f" «{d.get('title')}»" if d.get("title") else ""),
                "quizzed": lambda d: f"quizzed itself on «{d.get('title')}»: {'right' if d.get('right') else 'wrong'}",
                "wrote": lambda d: f"wrote a {d.get('kind')} «{d.get('title')}»",
                "goal_set": lambda d: f"set a goal: {str(d.get('goal'))[:120]}",
                "goal_reached": lambda d: f"reached a goal: {str(d.get('goal'))[:120]}"}.get(kind)
        if what:
            stamp = datetime.fromtimestamp(entry.get("time", 0)).strftime("%m-%d %H:%M")
            out.append(f"- {stamp} {re.sub(r'\s+', ' ', what(data))}")
    return "\n".join(out[-count:])
