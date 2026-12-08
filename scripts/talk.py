"""Say something to the running Aether and wait for its reply (through the daemon's socket).

    .venv/bin/python scripts/talk.py "你好"
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from aether.daemon import call  # noqa: E402

call({"op": "inbox"})  # older messages are not the answer to this one
call({"op": "say", "text": " ".join(sys.argv[1:])})
deadline = time.time() + 600
while time.time() < deadline:
    time.sleep(2)
    messages = call({"op": "inbox"}).get("messages", [])
    if messages:
        for m in messages:
            print(m["text"])
        break
else:
    print("(no reply within 10 minutes)")
waiting = call({"op": "approvals"}).get("pending")
if waiting:
    print(f"[waiting for approval: {waiting}]")
