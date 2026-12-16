"""12-16: the user's world monitor on the dashboard, drawn on the G16 (the world and the renderer faked)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_m45_world import agent, world

ROOT = Path(__file__).resolve().parents[1]


def dashboard():
    spec = importlib.util.spec_from_file_location("aether_dashboard", ROOT / "scripts" / "dashboard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MonitorFrameTest(unittest.TestCase):
    def test_the_monitor_is_a_film_frame_through_the_fixed_camera(self):
        from aether.world import mirror
        w, _ = world()
        reply = agent(w).state()
        definition = json.loads(mirror.WORLD_JSON.read_text())
        f = mirror.monitor_frame(reply)
        self.assertEqual(f["camera"]["at"], definition["monitor"]["at"])
        self.assertEqual(f["pose"], [])
        self.assertEqual(f["state"], reply["state"])
        argv = mirror.mac_argv("monitor", Path("/f.json"), Path("/dir"), (960, 600))
        self.assertEqual(argv[-5:], ["--", "--film", "/f.json", "--out", "/dir"])

    def test_the_g16_path_sends_the_camera(self):
        from aether.world import mirror
        w, _ = world()
        reply = agent(w).state()
        seen = {}

        def fake_run(argv, input=None, **kw):
            seen["argv"], seen["input"] = argv, input
            return subprocess.CompletedProcess(argv, 0, stdout=mirror.PNG + b"m", stderr=b"")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(mirror.subprocess, "run", fake_run):
            mirror.render("monitor", reply, Path(tmp) / "m.png", at="g16", size=(960, 600))
        self.assertEqual(seen["argv"][-1], "/srv/aether-world/world-render.sh monitor 960x600")
        self.assertIn("camera", json.loads(seen["input"]))

    def test_never_hers(self):
        from aether.world import mirror
        self.assertNotIn("monitor", mirror.KINDS)  # her pictures are mirror and eyes only
        source = (ROOT / "src/aether/world/component.py").read_text()
        self.assertIn('kind = "mirror" if name == "World.Mirror" else "eyes"', source)

    def test_the_g16_scripts_refuse_anything_else(self):
        for words in ("x;id 1x1", "monitor 1x1;id", "monitor x1"):
            out = subprocess.run(["sh", str(ROOT / "scripts/g16/world-render.sh"), *words.split()], input=b"",
                                 capture_output=True)
            self.assertEqual(out.returncode, 2, words)
        forced = ROOT / "scripts/g16/render-forced.sh"
        for words in ("id", "/srv/aether-world/world-render.sh monitor 1x1; id",
                      "/srv/aether-world/world-render.sh shell 1x1", "/srv/aether-world/world-render.sh eyes 1x1x1",
                      "/bin/sh monitor 1x1"):
            out = subprocess.run(["sh", str(forced)], env={"SSH_ORIGINAL_COMMAND": words}, capture_output=True)
            self.assertEqual(out.returncode, 2, words)


class DashboardMonitorTest(unittest.TestCase):
    def setUp(self):
        self.d = dashboard()
        w, _ = world()
        self.reply = agent(w).state()
        self.now = [1000.0]
        self.fetched, self.painted = [], []

        def fetch():
            self.fetched.append(self.now[0])
            return self.reply

        def paint(reply):
            self.painted.append(self.now[0])
            return b"\x89PNG one"

        self.m = self.d.Monitor(fetch=fetch, paint=paint, clock=lambda: self.now[0])

    def test_drawn_at_most_every_so_often(self):
        self.assertEqual(self.m.picture(), b"\x89PNG one")
        self.m.picture()
        self.now[0] += 5
        self.m.picture()
        self.assertEqual(len(self.painted), 1)
        self.now[0] += self.d.MONITOR_EVERY
        self.m.picture()
        self.assertEqual(len(self.painted), 2)

    def test_the_summary(self):
        s = self.m.summary()
        self.assertTrue(s["in"])
        self.assertEqual(s["time"], self.reply["time"])
        self.assertIsNone(s["name"])
        self.assertEqual(s["error"], "")

    def test_the_world_away_is_a_state(self):
        def away():
            raise OSError("no route")

        self.m.fetch = away
        s = self.m.summary()
        self.assertIn("no route", s["error"])
        self.assertEqual(self.m.picture(), b"")


if __name__ == "__main__":
    unittest.main()
