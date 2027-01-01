"""01-02: every key the drives write into their state is kept across a restart, unless it is named here as
meant to be forgotten. The loader keeps only keys with a default, so a new key without one was silently lost
(laws on 12-30; world, exams, growth and more on 01-02)."""

from __future__ import annotations

import inspect
import re
import unittest
from pathlib import Path

from aether.drives.component import Drives

FORGOTTEN = {
    "walk_pushed",  # her walking numbers go to the world again after a restart: the world may have restarted too
}
WRITES = (re.compile(r'self\.inner\.setdefault\("([a-z_]+)"'), re.compile(r'self\.inner\["([a-z_]+)"\]\s*=[^=]'))


class StateKeysTest(unittest.TestCase):
    def test_every_key_the_drives_write_has_a_default(self):
        drives_dir = Path(__import__("aether.drives", fromlist=["x"]).__file__).parent
        written = set()
        for source in drives_dir.glob("*.py"):
            text = source.read_text()
            for pattern in WRITES:
                written |= set(pattern.findall(text))
        self.assertGreater(len(written), 20)
        init = inspect.getsource(Drives.__init__)
        missing = sorted(k for k in written - FORGOTTEN if f'"{k}":' not in init)
        self.assertEqual(missing, [], "these would be lost at a restart: give each a default in Drives.__init__")
