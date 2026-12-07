"""Aether Eye: continuous perception of the screen (M6).

Pipeline, driven by Screen.Changed (so it follows the screen, not a timer):

    Frame ─> FrameBuffer ─> Analyzer ─> Scene ─> diff with the previous Scene
          ─> Changes tagged with importance ─> timeline ─> events

Everything is published through the DMZ:
- ``Eye.Current.Scene``: what is on screen now (structured);
- ``Eye.Event``: changes at or above ``min_importance``, for Attention;
- ``Eye.Describe``, ``Eye.History``, ``Eye.Frames``: LOW-risk tools to look.
"""

from __future__ import annotations

import time
from collections import deque

from ..core import AbstractComponent, DataHandle, Result, Schema
from ..hal import Frame
from ..security import Risk
from .scene import Analyzer, Change, Scene, TextScreenAnalyzer, diff


class FrameBuffer:
    """The last N frames, oldest first."""

    def __init__(self, size: int = 120):
        self._frames: deque[Frame] = deque(maxlen=size)

    def add(self, frame: Frame) -> None:
        self._frames.append(frame)

    def latest(self) -> Frame | None:
        return self._frames[-1] if self._frames else None

    def recent(self, n: int) -> list[Frame]:
        return list(self._frames)[-n:]

    def __len__(self) -> int:
        return len(self._frames)


def _frame(value) -> Frame:
    cursor, pointer = value.get("cursor"), value.get("pointer")
    return Frame(kind=value["kind"], width=value["width"], height=value["height"], number=value["number"],
                 lines=tuple(value["lines"]), focus=value.get("focus", ""),
                 cursor=tuple(cursor) if cursor else None, pointer=tuple(pointer) if pointer else None,
                 timestamp=value.get("timestamp", time.time()))


class Eye(AbstractComponent):
    name = "Eye"

    def __init__(self, analyzer: Analyzer | None = None, *, buffer_size: int = 120,
                 timeline_size: int = 200, min_importance: float = 0.3):
        super().__init__()
        self.analyzer = analyzer or TextScreenAnalyzer()
        self.buffer = FrameBuffer(buffer_size)
        self.timeline: deque[Change] = deque(maxlen=timeline_size)
        self.min_importance = min_importance
        self.scene: Scene | None = None

    def define(self, dmz):
        dmz.subscribe("Screen.Current.Frame")
        dmz.current("Eye.Current.Scene", Schema(dict), "What is on screen now: app, title, status, body, elements")
        dmz.event("Eye.Event", Schema.struct(kind=str, summary=str, importance=float, frame=int),
                  "Something noteworthy changed on screen")
        dmz.capability("Eye.Describe", None, "Describe what is on screen now and what changed recently", Risk.LOW)
        dmz.capability("Eye.History",
                       Schema.struct(limit=Schema(int, minimum=1, maximum=100, optional=True),
                                     min_importance=Schema(float, minimum=0, maximum=1, optional=True)),
                       "Recent changes seen on screen, newest last", Risk.LOW)
        dmz.capability("Eye.Frames", Schema.struct(limit=Schema(int, minimum=1, maximum=20, optional=True)),
                       "The last raw frames", Risk.LOW)

    def on_data(self, handle: DataHandle):
        if handle.name == "Screen.Current.Frame":
            self.perceive(_frame(handle.value))

    def perceive(self, frame: Frame) -> list[Change]:
        if self.scene is not None and frame.number == self.scene.frame:
            return []
        self.buffer.add(frame)
        scene = self.analyzer.analyze(frame)
        changes = diff(self.scene, scene)
        self.scene = scene
        self.push("Eye.Current.Scene", scene.as_dict())
        for change in changes:
            self.timeline.append(change)
            if change.importance >= self.min_importance:
                self.push("Eye.Event", {"kind": change.kind, "summary": change.summary,
                                        "importance": change.importance, "frame": change.frame})
        return changes

    def describe(self) -> str:
        scene = self.scene
        if scene is None:
            return "Nothing seen yet."
        lines = [f"App: {scene.app or '?'}" + (f" — {scene.title}" if scene.title else "")]
        if scene.status:
            lines.append(f"Status: {scene.status}")
        if scene.app == "Files":
            lines.append("Files: " + (", ".join(scene.files()) or "(none)"))
        elif scene.body:
            lines.append("Content:\n" + "\n".join(f"  {row}" for row in scene.body))
        tabs = [e.text + (" (open)" if e.selected else "") for e in scene.elements if e.kind == "tab"]
        if tabs:
            lines.append("Tabs: " + ", ".join(tabs))
        notable = [c for c in self.timeline if c.importance >= self.min_importance][-5:]
        if notable:
            now = time.time()
            lines.append("Recently: " + "; ".join(f"{c.summary} ({now - c.timestamp:.0f}s ago)" for c in notable))
        return "\n".join(lines)

    def on_request(self, name, params):
        if name == "Eye.Describe":
            return Result.completed(source=self.name, value=self.describe())
        if name == "Eye.History":
            floor = params.get("min_importance", 0.0)
            changes = [c.as_dict() for c in self.timeline if c.importance >= floor]
            return Result.completed(source=self.name, value=changes[-params.get("limit", 20):])
        if name == "Eye.Frames":
            frames = self.buffer.recent(params.get("limit", 3))
            return Result.completed(source=self.name, value=[f.as_dict() for f in frames])
        return super().on_request(name, params)
