"""Scenes: what a frame shows, and what changed between two of them (M6).

An Analyzer turns a Frame into a Scene. TextScreenAnalyzer reads the text
desktop without any model, which is M10's "perception without the LLM"
applied early. A vision-model analyzer for pixel frames can implement the
same protocol.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Protocol

from ..hal import Frame


@dataclass(frozen=True)
class Element:
    kind: str          # tab | file | message | status | text
    text: str
    x: int
    y: int
    selected: bool = False


@dataclass(frozen=True)
class Scene:
    frame: int
    timestamp: float
    app: str = ""
    title: str = ""
    status: str = ""
    cursor: tuple[int, int] | None = None
    body: tuple[str, ...] = ()           # visible content, cursor removed, trailing blanks dropped
    elements: tuple[Element, ...] = ()
    unread: int = 0                      # unread mail, from the task bar

    def files(self) -> list[str]:
        return [e.text for e in self.elements if e.kind == "file"]

    def as_dict(self) -> dict:
        data = asdict(self)
        data["body"] = list(self.body)
        data["cursor"] = list(self.cursor) if self.cursor else None
        data["elements"] = [asdict(e) for e in self.elements]
        return data


@dataclass(frozen=True)
class Change:
    kind: str           # app | document | status | content | files | mail
    summary: str
    importance: float   # 0..1
    frame: int
    timestamp: float
    detail: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


class Analyzer(Protocol):
    def analyze(self, frame: Frame) -> Scene: ...


_TAB = re.compile(r"(\[)?\b([A-Z][A-Za-z]+)(?:\((\d+)\))?\]?(?=\s|$)")
_TITLE = re.compile(r"^(\w+) - (.+)$")


class TextScreenAnalyzer:
    """Reads the habitat desktop: task bar, title line, body, status line."""

    def analyze(self, frame: Frame) -> Scene:
        if frame.kind != "text":
            raise ValueError("TextScreenAnalyzer needs a text frame")
        lines = list(frame.lines)
        elements: list[Element] = []

        unread = 0
        if lines:
            for match in _TAB.finditer(lines[0]):
                name = match.group(2)
                elements.append(Element("tab", name, match.start(2), 0, selected=bool(match.group(1))))
                if name == "Mail" and match.group(3):
                    unread = int(match.group(3))

        title_line = lines[1].rstrip() if len(lines) > 1 else ""
        app, title = frame.focus, ""
        match = _TITLE.match(title_line)
        if match:
            app = app or match.group(1)
            title = match.group(2)

        status = ""
        if lines and lines[-1].startswith("status:"):
            status = lines[-1][len("status:"):].strip()
            elements.append(Element("status", status, 0, len(lines) - 1))

        body_rows = lines[3:-1] if len(lines) > 3 else []
        body = []
        for offset, row in enumerate(body_rows):
            y = offset + 3
            if frame.cursor and frame.cursor[1] == y:
                x = frame.cursor[0]
                row = row[:x] + row[x + 1:]  # drop the drawn cursor
            body.append(row.rstrip())
            if app == "Files" and row.startswith("  ") and row.strip():
                elements.append(Element("file", row.strip(), 2, y))
            if app == "Mail" and title.startswith("inbox") and row[:2] in ("* ", "  ") and ": " in row:
                elements.append(Element("message", row[2:].rstrip(), 2, y, selected=row.startswith("*")))
        while body and not body[-1]:
            body.pop()

        return Scene(frame.number, frame.timestamp, app, title, status, frame.cursor, tuple(body), tuple(elements),
                     unread)


# ----------------------------------------------------------------------
# Temporal context and importance
# ----------------------------------------------------------------------

_ALARM = re.compile(r"\b(error|fail(ed|ure)?|denied|quota|crash(ed)?|unsafe)\b", re.IGNORECASE)
_DONE = re.compile(r"\b(saved|opened|created|deleted)\b", re.IGNORECASE)


def status_importance(status: str) -> float:
    if _ALARM.search(status):
        return 0.9
    if _DONE.search(status):
        return 0.5
    return 0.2


def diff(previous: Scene | None, current: Scene) -> list[Change]:
    """What changed from ``previous`` to ``current``, each tagged with an importance."""

    def change(kind, summary, importance, **detail):
        return Change(kind, summary, importance, current.frame, current.timestamp, detail)

    if previous is None:
        return [change("app", f"looking at {current.app or 'the screen'}", 0.3, app=current.app)]

    changes: list[Change] = []
    if current.app != previous.app:
        shows = f" ({current.title})" if current.app != "Files" and current.title else ""
        changes.append(change("app", f"switched to {current.app}{shows}", 0.4,
                              app=current.app, previous=previous.app, title=current.title))
    elif current.title != previous.title and current.title:
        changes.append(change("document", f"{current.app} shows {current.title}", 0.4, title=current.title))
    if current.status != previous.status and current.status:
        changes.append(change("status", f"status: {current.status}", status_importance(current.status),
                              status=current.status))

    if current.unread > previous.unread:
        news = current.status if current.status.startswith("new mail") else "new mail"
        changes.append(change("mail", f"{news} ({current.unread} unread)", 0.7, unread=current.unread))

    if current.app == previous.app == "Files":
        added = sorted(set(current.files()) - set(previous.files()))
        removed = sorted(set(previous.files()) - set(current.files()))
        if added or removed:
            parts = ([f"new: {', '.join(added)}"] if added else []) + ([f"gone: {', '.join(removed)}"] if removed else [])
            changes.append(change("files", "files " + "; ".join(parts), 0.6, added=added, removed=removed))
    elif current.app == previous.app and current.title == previous.title and current.body != previous.body:
        before, after = "\n".join(previous.body), "\n".join(current.body)
        delta = len(after) - len(before)
        summary = f"text {'grew' if delta > 0 else 'shrank' if delta < 0 else 'changed'} by {abs(delta)} characters"
        changes.append(change("content", summary, 0.1, chars=len(after)))

    return changes
