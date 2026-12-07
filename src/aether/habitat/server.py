"""Habitat server: Aether's closed world, run inside a Seatbelt sandbox (M4).

Standalone on purpose: standard library only, no imports from Aether, so the
sandbox only has to allow reading this one directory. It speaks JSON lines on
stdin/stdout and owns three devices:

- fs:      files below --root (the only place the sandbox may write), with a quota
- display: a text-mode screen (W x H characters) showing a tiny desktop
- hid:     keyboard and mouse events that drive that desktop

Even code running *inside* this process cannot reach the host: the sandbox,
not this program, denies files outside --root, the network and exec.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import time
import traceback
from contextlib import redirect_stdout


class Fault(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ----------------------------------------------------------------------
# File system
# ----------------------------------------------------------------------

class Files:

    def __init__(self, root: str, quota: int):
        self.root = os.path.realpath(root)
        self.quota = quota
        self.used = self._measure()

    def _measure(self) -> int:
        total = 0
        for folder, _, names in os.walk(self.root):
            for name in names:
                try:
                    total += os.lstat(os.path.join(folder, name)).st_size
                except OSError:
                    pass
        return total

    def resolve(self, path: str) -> str:
        if not isinstance(path, str) or "\x00" in path:
            raise Fault("UNSAFE", "invalid path")
        target = os.path.realpath(os.path.join(self.root, path))
        if target != self.root and not target.startswith(self.root + os.sep):
            raise Fault("UNSAFE", f"{path} is outside the habitat")
        return target

    def stat(self, path: str) -> dict:
        target = self.resolve(path)
        exists = os.path.exists(target)
        return {
            "exists": exists,
            "is_file": os.path.isfile(target),
            "is_dir": os.path.isdir(target),
            "size": os.path.getsize(target) if exists and os.path.isfile(target) else 0,
        }

    def read(self, path: str) -> dict:
        target = self.resolve(path)
        if not os.path.isfile(target):
            raise Fault("NOT_FOUND", f"file not found: {path}")
        with open(target, "rb") as fh:
            return {"data": base64.b64encode(fh.read()).decode("ascii")}

    def write(self, path: str, data: str, append: bool = False) -> dict:
        target = self.resolve(path)
        if target == self.root or os.path.isdir(target):
            raise Fault("UNSUPPORTED", f"{path} is a directory")
        payload = base64.b64decode(data)
        old = os.path.getsize(target) if os.path.isfile(target) else 0
        new = old + len(payload) if append else len(payload)
        if self.used - old + new > self.quota:
            raise Fault("QUOTA", f"habitat disk quota of {self.quota} bytes would be exceeded")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "ab" if append else "wb") as fh:
            fh.write(payload)
        self.used += new - old
        return {"bytes": new}

    def delete(self, path: str) -> dict:
        target = self.resolve(path)
        if not os.path.isfile(target):
            raise Fault("NOT_FOUND", f"file not found: {path}")
        size = os.path.getsize(target)
        os.unlink(target)
        self.used -= size
        return {}

    def list(self, path: str = ".") -> dict:
        target = self.resolve(path)
        if not os.path.isdir(target):
            raise Fault("NOT_FOUND", f"directory not found: {path}")
        entries = sorted(
            name + "/" if os.path.isdir(os.path.join(target, name)) else name
            for name in os.listdir(target) if not name.startswith(".")
        )
        return {"entries": entries}

    def usage(self) -> dict:
        self.used = self._measure()
        return {"used": self.used, "quota": self.quota}


# ----------------------------------------------------------------------
# Display + HID: a tiny text-mode desktop
# ----------------------------------------------------------------------

class Desktop:
    """Three apps: Notes (edit text, Ctrl+S saves), Files (click a file to open
    it) and Mail (click a message to read it).

    Row 0 is the task bar: "[Notes]  Files   Mail(1) ", with the unread count
    after Mail. Clicking a tab switches apps; clicking Mail returns to the
    inbox. The screen is plain text so later perception (M6) can start simple.
    Mail is the world's only inbound channel: the host delivers messages with
    ``world.deliver`` (M8), and nothing inside can send any out.
    """

    TABS = ("Notes", "Files", "Mail")

    def __init__(self, files: Files, width: int = 64, height: int = 20):
        self.files = files
        self.width = width
        self.height = height
        self.app = "Notes"
        self.text = ""
        self.document = "untitled.txt"
        self.status = "ready"
        self.frame = 0
        self.pointer = [width // 2, height // 2]
        self.listing: list[str] = []
        self.cursor: tuple[int, int] | None = None
        self.mail: list[dict] = []
        self.reading: int | None = None       # index of the open message, None = inbox
        self._last_lines: list[str] | None = None

    # --- rendering ---------------------------------------------------

    def _label(self, name: str) -> str:
        unread = sum(1 for m in self.mail if not m["read"])
        return f"{name}({unread})" if name == "Mail" and unread else name

    def _taskbar(self) -> str:
        parts = [f"[{self._label(n)}]" if n == self.app else f" {self._label(n)} " for n in self.TABS]
        return " ".join(parts)

    def _tab_spans(self) -> list[tuple[int, int, str]]:
        spans, x = [], 0
        for name in self.TABS:
            width = len(self._label(name)) + 2
            spans.append((x, x + width, name))
            x += width + 1
        return spans

    def _wrap(self, text: str) -> list[str]:
        rows = []
        for raw in text.split("\n"):
            while len(raw) > self.width:
                rows.append(raw[: self.width])
                raw = raw[self.width:]
            rows.append(raw)
        return rows

    def lines(self) -> list[str]:
        self.cursor = None
        body: list[str] = []
        if self.app == "Notes":
            body.append(f"Notes - {self.document}")
            body.append("-" * self.width)
            body.extend(self._wrap(self.text))
            body[-1] = body[-1] + "_"  # drawn cursor; its position is also reported
            self.cursor = (len(body[-1]) - 1, len(body))  # row: task bar + body index
        elif self.app == "Files":
            self.listing = [e for e in self.files.list(".")["entries"] if not e.endswith("/")]
            body.append("Files - click a file to open it in Notes")
            body.append("-" * self.width)
            body.extend(f"  {name}" for name in self.listing)
        elif self.reading is None:
            body.append("Mail - inbox: click a message to read it (* = unread)")
            body.append("-" * self.width)
            body.extend(f"{'*' if m['read'] is False else ' '} {m['from']}: {m['subject']}" for m in self.mail)
            if not self.mail:
                body.append("  (no messages)")
        else:
            message = self.mail[self.reading]
            body.append(f"Mail - {message['subject']}")
            body.append("-" * self.width)
            body.append(f"From: {message['from']}")
            body.append("")
            body.extend(self._wrap(message["body"]))

        rows = [self._taskbar()] + body
        if self.cursor is not None and (self.cursor[1] >= self.height - 1 or self.cursor[0] >= self.width):
            self.cursor = None  # scrolled or wrapped off the visible area
        rows = rows[: self.height - 1]
        rows += [""] * (self.height - 1 - len(rows))
        rows.append(f"status: {self.status}")
        return [row[: self.width].ljust(self.width) for row in rows]

    def capture(self) -> dict:
        lines = self.lines()
        if lines != self._last_lines:
            # The picture changed without input (e.g. a file appeared in Files): a new frame.
            if self._last_lines is not None:
                self.frame += 1
            self._last_lines = lines
        return {"width": self.width, "height": self.height, "frame": self.frame, "app": self.app,
                "lines": lines, "cursor": list(self.cursor) if self.cursor else None,
                "pointer": list(self.pointer)}

    def save_preview(self) -> dict:
        """What Ctrl+S would write over (for the host's erase guard, M8); changes nothing."""
        on_disk = None
        if self.app == "Notes":
            try:
                on_disk = base64.b64decode(self.files.read(self.document)["data"]).decode("utf-8", "replace")
            except (Fault, OSError):
                on_disk = None
        return {"app": self.app, "document": self.document, "editor": self.text, "on_disk": on_disk}

    # --- the outside ---------------------------------------------------

    def deliver(self, sender: str, subject: str, body: str) -> dict:
        """A message arrives from outside the world (host side only)."""
        self.mail.append({"from": str(sender)[:40], "subject": str(subject)[:80], "body": str(body)[:4000],
                          "read": False})
        return self._changed(f"new mail from {sender}: {subject}")

    # --- input -------------------------------------------------------

    def _changed(self, status: str | None = None) -> dict:
        self.frame += 1
        if status is not None:
            self.status = status
        return {"frame": self.frame}

    def key(self, key: str) -> dict:
        if self.app != "Notes":
            return self._changed(f"key {key} ignored in {self.app}")
        if key == "Enter":
            self.text += "\n"
        elif key == "Backspace":
            self.text = self.text[:-1]
        elif key == "Ctrl+S":
            data = base64.b64encode(self.text.encode("utf-8")).decode("ascii")
            try:
                self.files.write(self.document, data)
            except (Fault, OSError) as exc:
                return self._changed(f"error: could not save {self.document}: {exc}")
            return self._changed(f"saved {self.document}")
        elif key == "Ctrl+N":
            self.text, self.document = "", f"note-{int(time.time())}.txt"
            return self._changed("new note")
        elif len(key) == 1:
            self.text += key
        else:
            raise Fault("INVALID_KEY", f"unknown key {key!r}")
        return self._changed()

    def type(self, text: str) -> dict:
        for char in text:
            self.key("Enter" if char == "\n" else char)
        return {"frame": self.frame}

    def move(self, dx: int, dy: int) -> dict:
        """Relative pointer motion, clamped to the screen (like a real mouse)."""
        self.pointer = [min(max(self.pointer[0] + int(dx), 0), self.width - 1),
                        min(max(self.pointer[1] + int(dy), 0), self.height - 1)]
        return {"pointer": list(self.pointer)}

    def button(self) -> dict:
        """Press the button wherever the pointer is."""
        return self.click(*self.pointer)

    def click(self, x: int, y: int) -> dict:
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise Fault("OUT_OF_BOUNDS", f"({x}, {y}) is off screen")
        self.pointer = [x, y]
        if y == 0:
            for start, end, name in self._tab_spans():
                if start <= x < end:
                    self.app = name
                    if name == "Mail":
                        self.reading = None
                    return self._changed(f"opened {name}")
            return self._changed()
        if self.app == "Mail" and self.reading is None and y >= 3:
            index = y - 3
            if index < len(self.mail):
                self.reading = index
                self.mail[index]["read"] = True
                return self._changed(f"opened message: {self.mail[index]['subject']}")
        if self.app == "Files" and y >= 3:
            index = y - 3
            if index < len(self.listing):
                name = self.listing[index]
                raw = base64.b64decode(self.files.read(name)["data"])
                self.text, self.document, self.app = raw.decode("utf-8", "replace"), name, "Notes"
                return self._changed(f"opened {name}")
        return self._changed()


# ----------------------------------------------------------------------
# Server loop
# ----------------------------------------------------------------------

def probe(code: str) -> dict:
    """Run arbitrary Python *inside the sandbox*. Only with --allow-probe (escape tests)."""
    out = io.StringIO()
    scope: dict = {}
    with redirect_stdout(out):
        try:
            exec(code, scope)  # noqa: S102 - the point is that the sandbox holds anyway
        except Exception as exc:
            print(f"{type(exc).__name__}: {exc}")
    return {"output": out.getvalue()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--quota", type=int, default=256 * 2**20)
    parser.add_argument("--width", type=int, default=64)
    parser.add_argument("--height", type=int, default=20)
    parser.add_argument("--allow-probe", action="store_true")
    args = parser.parse_args()

    files = Files(args.root, args.quota)
    desktop = Desktop(files, args.width, args.height)
    started = time.time()

    ops = {
        "ping": lambda: {"pid": os.getpid(), "uptime": time.time() - started},
        "fs.stat": files.stat,
        "fs.read": files.read,
        "fs.write": files.write,
        "fs.delete": files.delete,
        "fs.list": files.list,
        "fs.usage": files.usage,
        "display.capture": desktop.capture,
        "hid.key": desktop.key,
        "hid.type": desktop.type,
        "hid.click": desktop.click,
        "hid.move": desktop.move,
        "hid.button": desktop.button,
        "world.deliver": desktop.deliver,
        "world.save_preview": desktop.save_preview,
    }
    if args.allow_probe:
        ops["probe"] = probe

    out = sys.stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        request_id = None
        try:
            request = json.loads(line)
            request_id = request.get("id")
            op = ops.get(request.get("op"))
            if op is None:
                raise Fault("UNKNOWN_OP", f"unknown op {request.get('op')!r}")
            reply = {"id": request_id, "ok": True, "value": op(**request.get("params", {}))}
        except Fault as fault:
            reply = {"id": request_id, "ok": False, "code": fault.code, "message": str(fault)}
        except TypeError as exc:
            reply = {"id": request_id, "ok": False, "code": "INVALID_PARAMS", "message": str(exc)}
        except OSError as exc:
            reply = {"id": request_id, "ok": False, "code": "OS_ERROR", "message": f"{type(exc).__name__}: {exc}"}
        except Exception as exc:  # keep serving; report the bug
            reply = {"id": request_id, "ok": False, "code": "INTERNAL_ERROR",
                     "message": "".join(traceback.format_exception_only(exc)).strip()}
        out.write(json.dumps(reply, ensure_ascii=False) + "\n")
        out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
