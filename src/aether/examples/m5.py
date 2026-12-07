"""M5 demo: the model operates a desktop through the HAL (screen, keyboard, mouse).

Needs llama-server on AETHER_MODEL_URL. Runs on the sandboxed habitat when
available, otherwise on the simulated driver; the model cannot tell which.

    PYTHONPATH=src .venv/bin/python -m aether.examples.m5
"""

from __future__ import annotations

import logging
import sys
import tempfile
from pathlib import Path

from aether.app.application import Application
from aether.habitat import sandbox_available
from aether.hal import render
from aether.infrastructure.logging import configure


TASKS = [
    "看一下螢幕，在 Notes 裡輸入「Aether 可以操作桌面了」，然後按 Ctrl+S 存檔。",
    "切到 Files，打開 todo.txt，告訴我裡面寫什麼。",
]


def main() -> int:
    configure(logging.ERROR)
    habitat = sandbox_available()

    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp) / "workspace"
        app = Application(workspace=workspace, data_dir=Path(tmp) / "data", habitat=habitat,
                          body="habitat" if habitat else "simulated")
        with app:
            print(f"body: {app.driver.name} driver\n")
            app.filesystem.backend.write_bytes("todo.txt", "週五前交 M5 報告".encode())

            for task in TASKS:
                print(f"User: {task}")
                reply = app.chat(task, timeout=300)
                print(f"Aether: {reply}")
                print(f"  [actions: {', '.join(app.ui.last_actions) or '-'}]\n")

            print("Final screen:")
            print(render(app.driver.capture()))
            saved = app.filesystem.backend.read_bytes("untitled.txt").decode() \
                if app.filesystem.backend.stat("untitled.txt")["is_file"] else None
            print(f"\nuntitled.txt = {saved!r}")
            return 0 if saved and "Aether" in saved else 1


if __name__ == "__main__":
    sys.exit(main())
