"""Aether's 3D world (M45): a Godot world server, and how Aether visits it.

The world runs on its own (headless Godot on the G16, ``godot/world``); its clock keeps going whether Aether is
there or not. Aether does not see pixels there: she gets the world as structured state (where she is, what is
near, the time, the weather) and a list of the actions open to her now, and acts at a high level (go to, pick
up, place, look at). The walking itself is the world's.

- ``protocol``: the wire format (newline JSON) and the names both sides share.
- ``rules``: the world's rules in Python, the reference the Godot server follows, used by ``fake``.
- ``fake``: a world server in Python, for tests (in-process or over a real socket).
- ``bridge``: the client Aether uses, over TCP or SSH (``relay`` is the G16 end of SSH).
- ``render``: an observation as text for the model, and its reply back to an action.
- ``component``: the ``World.*`` capabilities.

Off by default: the component exists only with ``AETHER_WORLD=1``. The flags live here, not in
``config/settings.py``, so this milestone does not touch a file other work is changing.
"""

from __future__ import annotations

import os

WORLD = os.environ.get("AETHER_WORLD", "0").strip().lower() in ("1", "true", "yes")
# tcp:HOST:PORT (a world on this machine, or a test), or ssh:USER@HOST (the G16, through relay.py)
WORLD_ADDR = os.environ.get("AETHER_WORLD_ADDR", "tcp:127.0.0.1:7471").strip()
WORLD_SSH_KEY = os.environ.get("AETHER_WORLD_SSH_KEY", "").strip()
WORLD_SSH_KNOWN_HOSTS = os.environ.get("AETHER_WORLD_SSH_KNOWN_HOSTS", "").strip()
# What ssh asks the far end to run; with a forced-command key the far end ignores it.
WORLD_SSH_COMMAND = os.environ.get("AETHER_WORLD_SSH_COMMAND", "aether-world-relay").strip()
# M52: when she looks in the mirror, draw what it shows (Godot on this Mac, ~2 s, a window) and give the picture
# to her eyes (Sight.See). Off by default; needs AETHER_WORLD=1 and Sight (AETHER_SIGHT=1) as well.
WORLD_MIRROR_SIGHT = os.environ.get("AETHER_WORLD_MIRROR_SIGHT", "0").strip().lower() in ("1", "true", "yes")
