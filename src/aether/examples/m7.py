"""M7 demo: Aether operates a GUI on flaky hardware and still gets it right.

Needs llama-server on AETHER_MODEL_URL. The desktop is simulated with input
that misbehaves: 15% of keystrokes and clicks are dropped and the pointer
drifts. Aether only has Body.* actions, each of which acts, looks, and retries
until the screen shows the expected result.

    PYTHONPATH=src .venv/bin/python -m aether.examples.m7
"""

from __future__ import annotations

import base64
import logging
import sys
import tempfile
from pathlib import Path

from aether.app.application import Application
from aether.hal import SimulatedDriver
from aether.infrastructure.logging import configure

NOTE = "buy milk at 6pm"


def main() -> int:
    configure(logging.ERROR)
    driver = SimulatedDriver(drop_rate=0.15, pointer_noise=0.35, seed=7)

    with tempfile.TemporaryDirectory() as tmp:
        app = Application(workspace=Path(tmp) / "workspace", data_dir=":memory:", body=driver)
        with app:
            question = (f"On the desktop: type '{NOTE}' into Notes, save it with Ctrl+S, then open the Files app, "
                        "open the file you saved, and tell me what it contains.")
            print(f"User: {question}")
            print(f"Aether: {app.chat(question, timeout=300)}")
            print(f"  [actions: {', '.join(app.ui.last_actions) or '-'}]")

        saved = driver.files.stat("untitled.txt")["is_file"] and \
            base64.b64decode(driver.files.read("untitled.txt")["data"]).decode() == NOTE
        frame = driver.capture()
        print(f"\nworld: dropped {driver.dropped} inputs; file saved correctly: {saved}; focus: {frame.focus}")
        return 0 if saved and frame.focus == "Notes" else 1


if __name__ == "__main__":
    sys.exit(main())
