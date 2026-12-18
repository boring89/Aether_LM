"""The world as capabilities (M45): ``World.Enter``, ``Observe``, ``Act``, ``Wait``, ``Leave``, ``Status``.

One body, one connection. ``World.Enter`` connects (the only capability that does); the others are refused
with ``NOT_IN_WORLD`` when Aether is not there, and with ``WORLD_AWAY`` when the connection is lost, after
which she is no longer there. The world's own refusals (too far, hands full, …) come back as a completed
result whose value carries ``refused``, so the model can be shown them: they are part of the world, not a
failure of the request.
"""

from __future__ import annotations

import itertools
import time
from pathlib import Path
from typing import Callable

from ..core import AbstractComponent, Result, Schema
from ..security import Risk
from .bridge import WorldAway, WorldBridge, WorldRefused
from .protocol import ACTIONS, ID, MAX_WAIT

AWAY = "WORLD_AWAY"
NOT_IN = "NOT_IN_WORLD"


class WorldComponent(AbstractComponent):
    name = "World"
    hang_timeout = None  # a wait in the world is up to a minute

    def __init__(self, connect: Callable[[], object], name: str = "aether", drawings: Path | None = None,
                 painter: Callable | None = None):
        """``connect()`` gives a fresh transport (``bridge.connect`` on the configured address, or a fake).
        ``drawings`` (M52): Sight's drawings folder; given, ``World.Mirror`` and ``World.See`` draw her pictures
        into it with ``painter(kind, state_reply, path)`` (``mirror.render``: where AETHER_WORLD_RENDER_AT says)."""
        super().__init__()
        self.connect = connect
        self.drawings = Path(drawings) if drawings else None
        if painter is None:
            from .mirror import render as painter
        self.painter = painter
        self._mirrors = itertools.count(1)
        self.visitor = name
        self.bridge: WorldBridge | None = None
        self.visits = 0
        self.last_error = ""

    def define(self, dmz):
        dmz.capability("World.Enter", None, "Come into the 3D world; answers with what is there", Risk.LOW)
        dmz.capability("World.Observe", None, "What Aether perceives in the world now, and what she may do", Risk.LOW)
        dmz.capability("World.Act", Schema.struct(
            action=Schema(str, choices=ACTIONS), target=Schema(str, optional=True),
            where=Schema(str, optional=True), text=Schema(str, optional=True),
            params=Schema(dict, optional=True, description="a controller's numbers, for set (at most 8)")),
            "One action in the world (go to, pick up, place, look at, the mirror)", Risk.LOW)
        dmz.capability("World.Wait", Schema.struct(seconds=Schema(float, optional=True, minimum=0, maximum=MAX_WAIT)),
                       "Let time pass in the world, until the body is idle or the seconds are up", Risk.LOW)
        dmz.capability("World.Leave", None, "Leave the world (it goes on)", Risk.LOW)
        if self.drawings is not None:
            dmz.capability("World.Mirror", None, "Draw what she sees in the mirror now, as one of her drawings "
                                                 "(for Sight.See)", Risk.LOW)
            dmz.capability("World.See", None, "Draw what she sees ahead of her now, as one of her drawings "
                                              "(for Sight.See)", Risk.LOW)
        dmz.capability("World.Status", None, "Whether Aether is in the world", Risk.LOW)

    def on_stop(self):
        self._leave()

    def _leave(self) -> None:
        bridge, self.bridge = self.bridge, None
        if bridge is not None:
            bridge.close()

    def _done(self, value) -> Result:
        return Result.completed(source=self.name, value=value)

    def on_request(self, name, params):
        params = params or {}
        if name == "World.Status":
            return self._done({"inside": self.bridge is not None, "visits": self.visits,
                               "world": (self.bridge.info if self.bridge else {}).get("world"),
                               "last_error": self.last_error})
        if name == "World.Leave":
            self._leave()
            return self._done(True)
        try:
            if name == "World.Enter":
                self._leave()
                bridge = WorldBridge(self.connect(), self.visitor)
                try:
                    info = bridge.hello("agent")
                    observation = bridge.observe()
                except Exception:
                    bridge.transport.close()
                    raise
                self.bridge = bridge
                self.visits += 1
                return self._done({"world": info.get("world"), "server": info.get("server"),
                                   "observation": observation})
            if self.bridge is None:
                return self.reject(NOT_IN, "enter the world first")
            if name == "World.Observe":
                return self._done({"observation": self.bridge.observe()})
            if name in ("World.Mirror", "World.See") and self.drawings is not None:
                kind = "mirror" if name == "World.Mirror" else "eyes"
                self.drawings.mkdir(parents=True, exist_ok=True)
                out = self.drawings / f"{time.strftime('%Y%m%d-%H%M%S')}-{kind}-{next(self._mirrors)}.png"
                try:
                    self.painter(kind, self.bridge.state(), out)
                except (RuntimeError, OSError, ValueError) as exc:  # no Godot, no screen, a timeout
                    return self.reject("NO_PICTURE", str(exc)[:200])
                return self._done({"drawing": out.name})
            if name == "World.Wait":
                seconds = params.get("seconds")
                return self._done(self.bridge.wait(5.0 if seconds is None else float(seconds)))
            if name == "World.Act":
                for key in ("target", "where"):
                    value = params.get(key)
                    if value and not (ID.match(value) or (key == "where" and value == "here")):
                        return self.reject("INVALID_PARAMS", f"bad {key}")
                where = params.get("where")
                numbers = params.get("params")
                if numbers is not None and (len(numbers) > 8 or not all(
                        isinstance(v, (int, float)) and not isinstance(v, bool) for v in numbers.values())):
                    return self.reject("INVALID_PARAMS", "params: at most 8 numbers")
                try:
                    return self._done(self.bridge.act(params["action"], params.get("target") or None,
                                                      None if where in (None, "", "here") else where,
                                                      params.get("text"), numbers=numbers))
                except WorldRefused as exc:
                    return self._done({"refused": exc.code, "message": exc.message,
                                       "observation": self.bridge.observe()})
        except WorldAway as exc:
            self.last_error = str(exc)[:200]
            self._leave()
            return self.reject(AWAY, self.last_error)
        except WorldRefused as exc:  # hello refused (BUSY), or anything else the world said no to
            self.last_error = f"{exc.code}: {exc.message}"[:200]
            if name == "World.Enter":
                return self.reject(AWAY, self.last_error)
            return self.reject(exc.code, exc.message)
        except (OSError, ValueError) as exc:
            self.last_error = str(exc)[:200]
            self._leave()
            return self.reject(AWAY, self.last_error)
        return super().on_request(name, params)
