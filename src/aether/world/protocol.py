"""The world's wire format (M45), shared by the Godot server, the fake and the bridge.

One JSON object per line, UTF-8, at most ``MAX_LINE`` bytes. A request carries ``id`` (an int) and ``op``; the
answer carries the same ``id`` and ``ok``, and on failure ``error`` (a code) and ``message``. Spectators also
get pushed ``{"event": {...}}`` lines, without an id.

Ops:

- ``hello {role: agent|spectator, name}``: first; one agent at a time (a second gets ``BUSY``).
- ``observe``: the observation (see ``rules.Rules.observe``).
- ``act {action, target?, where?, text?}``: one high-level action; ``go_to`` starts a walk and answers at once.
  ``text`` is her own words for ``look_text`` (a name or pronouns; M52).
- ``wait {seconds}``: answers when the body is idle again or the seconds are up, with an observation.
- ``state``: the whole world (for spectators and replays).
- ``subscribe``: push every event from now on (spectators).
- ``bye``.
"""

from __future__ import annotations

import json
import re

PROTOCOL = 6
MAX_LINE = 16_384
MAX_REPLY = 262_144  # 01-02: a reply may be longer than a request: the state grew past 16 KiB as the world grew
MAX_WAIT = 60.0
DEFAULT_PORT = 7471

OPS = ("hello", "observe", "act", "wait", "state", "subscribe", "bye")
ROLES = ("agent", "spectator")
ACTIONS = ("look_around", "go_to", "pick_up", "place", "look_at", "stop", "break", "make", "plant", "fill", "water",
           "throw", "balance", "practise", "set", "camera_place", "camera_switch", "camera_take",
           "sit", "lie_down", "get_up", "mirror", "look_choose", "look_set", "look_text", "look_back", "see")
MAX_TEXT = 200  # M52: her words for a name or pronouns, before the rules clean and shorten them
ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

# error codes, the same on both sides
ERRORS = ("BAD_REQUEST", "UNKNOWN_OP", "UNKNOWN_ACTION", "NO_HELLO", "BUSY", "NO_TARGET", "NOT_VISIBLE",
          "TOO_FAR", "NOT_PORTABLE", "HANDS_FULL", "NOT_HOLDING", "NOT_A_CONTAINER", "FULL", "WALKING",
          "ALREADY_THERE", "NOT_ALLOWED", "NOT_BREAKABLE", "NO_RECIPE", "NOT_PLANTABLE", "NO_ROOM", "NO_WATER",
          "NOT_A_PLANT", "NOT_THROWABLE", "OUT_OF_RANGE", "NOT_STANDABLE", "NOT_STANDING",
          "NOT_A_SEAT", "NO_MIRROR", "BAD_TEXT")


class ProtocolError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code, self.message = code, message


def encode(message: dict) -> bytes:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(data) > MAX_LINE:
        raise ProtocolError("BAD_REQUEST", "line too long")
    return data


def decode(line: bytes | str, limit: int = MAX_LINE) -> dict:
    if isinstance(line, bytes):
        if len(line) > limit:
            raise ProtocolError("BAD_REQUEST", "line too long")
        line = line.decode("utf-8", errors="replace")
    try:
        message = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError("BAD_REQUEST", "not JSON") from exc
    if not isinstance(message, dict):
        raise ProtocolError("BAD_REQUEST", "not an object")
    return message


def check_act(params: dict) -> dict:
    """The act request's own shape (the world checks whether it is possible)."""
    action = params.get("action")
    if action not in ACTIONS:
        raise ProtocolError("UNKNOWN_ACTION", str(action)[:40])
    out = {"action": action}
    for key in ("target", "where"):
        value = params.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or not ID.match(value):
            raise ProtocolError("NO_TARGET", f"bad {key}")
        out[key] = value
    text = params.get("text")
    if text is not None:  # her words, for "look_text" (M52)
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ProtocolError("BAD_REQUEST", "text")
        out["text"] = text
    numbers = params.get("params")
    if numbers is not None:  # a controller's numbers, for "set"
        if not isinstance(numbers, dict) or len(numbers) > 8:
            raise ProtocolError("BAD_REQUEST", "params")
        out["params"] = {}
        for key, value in numbers.items():
            if not isinstance(key, str) or not ID.match(key) or isinstance(value, bool) or \
                    not isinstance(value, (int, float)) or value != value or abs(value) > 1e6:
                raise ProtocolError("BAD_REQUEST", "params")
            out["params"][key] = float(value)
    return out
