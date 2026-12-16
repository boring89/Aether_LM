"""An observation as text for the model, and the model's reply back to an action (M45).

The model never writes an id or a coordinate: it is shown a numbered list of what it may do now and answers
with a number (``DO 3``) or ``LEAVE``. This is the game-SDK pattern: the world says what is possible, the
model chooses.
"""

from __future__ import annotations

import re

MAX_ACTIONS = 30
DO = re.compile(r"^\s*(?:DO|ACTION)?\s*[:：]?\s*\[?(\d{1,2})\]?\s*[.。)]?\s*$", re.IGNORECASE)
# M52: a choice that asks for words (a name, pronouns): "DO 7 Mira"
DO_WORDS = re.compile(r"^\s*(?:DO|ACTION)?\s*[:：]?\s*\[?(\d{1,2})\]?\s*[.。):：]?\s+(\S.*?)\s*$", re.IGNORECASE)
LEAVE = re.compile(r"^\s*LEAVE\b", re.IGNORECASE)
WHY = re.compile(r"^\s*WHY\s*[:：]\s*(.+)$", re.IGNORECASE)

WEATHER = {"clear": "clear sky", "cloudy": "cloudy", "rain": "raining", "fog": "foggy", "windy": "windy", "snow": "snowing"}


def offered(observation: dict) -> list[dict]:
    """The actions shown to the model, in the order they are numbered."""
    return list(observation.get("actions") or [])[:MAX_ACTIONS]


def describe(observation: dict) -> str:
    t, w, me = observation["time"], observation["weather"], observation["self"]
    lines = [f"Day {t['day']}, {t['clock']} ({t['phase']}). {t['season'].capitalize()}, day {t['season_day']} of "
             f"{t['season_days']}, year {t['year']}. Weather: {WEATHER.get(w['kind'], w['kind'])}, "
             f"{w['temp_c']} °C. You can see about {observation['sight']:.0f} m.",
             f"You are at {me['place']}, facing {me['facing']}."
             + (f" You are {me['doing']}." if me.get("doing") else "")
             + (f" You are holding {me['holding']['name']}"
               + (" (full of water)." if me["holding"].get("water") else ".") if me.get("holding")
               else " Your hands are empty.")]
    look = me.get("look") or {}
    if look.get("chosen"):
        who = ""
        if look.get("name"):
            who = f"You go by {look['name']}" + (f" ({look['pronouns']})." if look.get("pronouns") else ".")
        elif look.get("pronouns"):
            who = f"Your pronouns: {look['pronouns']}."
        how = f"How you look: {look['says']}." if look.get("says") else ""
        lines.append(" ".join(x for x in (who, how) if x))
    skills = me.get("skills") or {}
    if skills:
        said = []
        if "throw" in skills:
            said.append(f"throwing, {skills['throw']['tries']} tries, {skills['throw']['best']:.1f} m off at best")
        if "balance" in skills:
            said.append(f"balance, {skills['balance']['tries']} tries, {skills['balance']['best']:.1f} s at best")
        lines.append("Practised so far: " + "; ".join(said) + ".")
    cameras = observation.get("cameras") or []
    if cameras:
        said = []
        for c in cameras:
            if c.get("yours"):
                said.append(f"{c['name']} at {c['place']}, {'on' if c['on'] else 'off'}")
            else:
                said.append(f"{c['name']} (not yours; it is always on and you cannot switch it off)")
        lines.append("Cameras: " + "; ".join(said) + ".")
    near = observation.get("near") or []
    if near:
        lines.append("What you see:")
        for o in near:
            where = "right here" if o["direction"] == "here" else f"{o['distance']:.0f} m to the {o['direction']}"
            extra = ""
            if o.get("in"):
                extra += f", on or in {_name(near, o['in'])}"
            if o.get("holds"):
                extra += ", holding " + ", ".join(_name(near, i) for i in o["holds"])
            if o.get("water"):
                extra += ", full of water"
            if o.get("reach"):
                extra += " (within reach)"
            lines.append(f"- {o['name']}: {where}{extra}")
    else:
        lines.append("You see nothing close by.")
    places = [p for p in observation.get("places") or [] if p["distance"] > 1.5]
    if places:
        lines.append("Places you know: " + "; ".join(
            f"{p['name']} ({p['distance']:.0f} m {p['direction']})" for p in sorted(places, key=lambda p: p["distance"])))
    recent = observation.get("recent") or []
    if recent:
        lines.append("Lately: " + "; ".join(recent[-5:]))
    return "\n".join(lines)


def _name(near: list[dict], oid: str) -> str:
    for o in near:
        if o["id"] == oid:
            return o["name"]
    return oid


def menu(observation: dict) -> str:
    lines = []
    for i, a in enumerate(offered(observation), 1):
        ask = f"; answer DO {i} followed by {WORDS.get(a['words'], 'the words')}" if a.get("words") else ""
        lines.append(f"[{i}] {a['says']}{ask}")
    return "\n".join(lines)


WORDS = {"name": "the name", "pronouns": "the pronouns"}


def parse(reply: str, observation: dict) -> tuple[str, dict | None, str]:
    """``("do", action, why)``, ``("leave", None, why)`` or ``("unclear", None, "")``."""
    actions = offered(observation)
    choice, why, leave, words = None, "", False, None
    for line in (reply or "").strip().splitlines()[:6]:
        m = WHY.match(line)
        if m:
            why = m.group(1).strip()[:200]
            continue
        if choice is None and not leave:
            if LEAVE.match(line):
                leave = True
                continue
            m = DO.match(line)
            if m:
                choice = int(m.group(1))
                continue
            m = DO_WORDS.match(line)
            if m and 1 <= int(m.group(1)) <= len(actions) and actions[int(m.group(1)) - 1].get("words"):
                choice, words = int(m.group(1)), m.group(2)[:200]
    if leave:
        return "leave", None, why
    if choice is None or not 1 <= choice <= len(actions):
        return "unclear", None, ""
    action = actions[choice - 1]
    if action.get("words"):
        if not words:
            return "unclear", None, ""
        action = dict(action, text=words)
    return "do", action, why
