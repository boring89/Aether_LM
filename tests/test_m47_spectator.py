"""M47: the spectator's gate (watching only, in front of a faked world) and the models the window draws."""

from __future__ import annotations

import json
import socket
import unittest
from pathlib import Path

from aether.world.bridge import TcpTransport, WorldBridge, WorldRefused
from aether.world.fake import FakeWorld, serve
from aether.world.rules import load_definition
from aether.world.spectate import Gate, screen, upstream_for

ROOT = Path(__file__).resolve().parents[1]
SPECTATOR = ROOT / "godot" / "spectator"


class ScreenTest(unittest.TestCase):
    def test_watching_goes_up(self):
        for op in ("state", "subscribe", "bye"):
            up, here = screen(json.dumps({"id": 1, "op": op}).encode())
            self.assertIsNone(here)
            self.assertEqual(json.loads(up), {"id": 1, "op": op})

    def test_hello_is_always_a_spectator(self):
        up, here = screen(b'{"id": 1, "op": "hello", "role": "agent", "name": "x"}')
        self.assertIsNone(here)
        self.assertEqual(json.loads(up)["role"], "spectator")

    def test_everything_else_stops_here(self):
        for op in ("act", "observe", "wait", "shutdown", None, 7):
            up, here = screen(json.dumps({"id": 4, "op": op, "action": "go_to", "target": "pond"}).encode())
            self.assertIsNone(up)
            reply = json.loads(here)
            self.assertEqual((reply["id"], reply["ok"], reply["error"]), (4, False, "NOT_ALLOWED"))

    def test_what_is_not_an_object_is_refused(self):
        for line in (b"not json\n", b"[1, 2]\n", b'"act"\n'):
            up, here = screen(line)
            self.assertIsNone(up)
            self.assertEqual(json.loads(here)["error"], "BAD_REQUEST")


class GateTest(unittest.TestCase):
    def setUp(self):
        self.world = FakeWorld()
        self.server, self.port = serve(self.world)
        self.gate = Gate(upstream_for(f"tcp:127.0.0.1:{self.port}"), retry_after=0.0).start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.gate.close)

    def through(self):
        bridge = WorldBridge(TcpTransport("127.0.0.1", self.gate.port))
        self.addCleanup(bridge.close)
        return bridge

    def test_a_watcher_sees_the_state(self):
        b = self.through()
        b.hello("spectator")
        state = b.state()
        self.assertIsNone(state["agent"])  # nobody is in her body
        her = WorldBridge(TcpTransport("127.0.0.1", self.port), name="aether")
        self.addCleanup(her.close)
        her.hello("agent")
        self.assertEqual(b.state()["agent"], "aether")
        self.assertIn("basket", state["state"]["objects"])
        self.assertIn("season", state["time"])

    def test_nobody_becomes_the_agent_through_the_gate(self):
        b = self.through()
        b.hello("agent")  # asked for her seat; the gate made it a spectator's
        self.assertIsNone(b.state()["agent"])
        before = len(self.world.events)
        for call in (b.observe, lambda: b.act("go_to", "pond"), lambda: b.wait(1)):
            with self.assertRaises(WorldRefused) as raised:
                call()
            self.assertEqual(raised.exception.code, "NOT_ALLOWED")
        self.assertEqual(self.gate.refused, 3)
        self.assertEqual(len(self.world.events), before)  # nothing reached the world
        self.assertIsNone(self.world.rules.body["walk"])
        # and her seat is still free for her
        real = WorldBridge(TcpTransport("127.0.0.1", self.port))
        self.addCleanup(real.close)
        real.hello("agent")
        self.assertEqual(b.state()["agent"], real.name)

    def test_events_are_pushed_to_a_subscribed_watcher(self):
        sock = socket.create_connection(("127.0.0.1", self.gate.port), timeout=5)
        self.addCleanup(sock.close)
        reader = sock.makefile("rb")
        sock.sendall(b'{"id":1,"op":"hello","role":"spectator","name":"w"}\n{"id":2,"op":"subscribe"}\n')
        self.assertTrue(json.loads(reader.readline())["ok"])
        self.assertTrue(json.loads(reader.readline())["ok"])
        her = WorldBridge(TcpTransport("127.0.0.1", self.port))
        self.addCleanup(her.close)
        her.hello("agent")
        her.act("go_to", "pond")
        seen = []
        while "move" not in seen:
            seen.append(json.loads(reader.readline())["event"]["kind"])
        self.assertIn("move", seen)

    def test_an_absent_world_ends_the_connection_and_is_not_retried_in_a_burst(self):
        calls = []

        def opener():
            calls.append(1)
            raise OSError("no world")

        now = [100.0]
        gate = Gate(opener, clock=lambda: now[0], retry_after=10.0).start()
        self.addCleanup(gate.close)

        def knock():
            with socket.create_connection(("127.0.0.1", gate.port), timeout=5) as sock:
                sock.sendall(b'{"id":1,"op":"hello","role":"spectator","name":"w"}\n')
                try:
                    return sock.makefile("rb").readline()
                except ConnectionResetError:
                    return b""

        for _ in range(5):  # the window retries every few seconds
            self.assertEqual(knock(), b"")
        self.assertEqual(len(calls), 1)  # but only one login was tried
        now[0] += 11.0
        knock()
        self.assertEqual(len(calls), 2)

    def test_a_bad_address_is_refused_at_once(self):
        for addr in ("ssh:root@host; rm -rf /", "tcp:host", "udp:1.2.3.4:5", "ssh:-oProxyCommand=x@h"):
            with self.assertRaises(ValueError):
                upstream_for(addr)


class ModelsTest(unittest.TestCase):
    def setUp(self):
        self.models = json.loads((SPECTATOR / "models.json").read_text())
        self.definition = load_definition()

    def files(self, node):
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str) and value.endswith(".glb"):
                    yield value
                else:
                    yield from self.files(value)
        elif isinstance(node, list):
            for value in node:
                if isinstance(value, str) and value.endswith(".glb"):
                    yield value
                else:
                    yield from self.files(value)

    def test_every_model_named_is_in_the_repo(self):
        names = set(self.files(self.models))
        self.assertGreater(len(names), 30)
        for name in names:
            self.assertTrue((SPECTATOR / "assets" / name).is_file(), name)

    def test_every_pack_carries_its_cc0_licence(self):
        for pack in ("nature", "survival", "characters"):
            text = (SPECTATOR / "assets" / pack / "License.txt").read_text(errors="replace")
            self.assertIn("Creative Commons Zero", text)
            self.assertIn("Kenney", text)
        self.assertTrue((SPECTATOR / "assets" / ".gdignore").exists())

    def test_every_kind_of_thing_can_be_drawn(self):
        kinds = {o["kind"] for o in self.definition["objects"]} | set(self.definition["kinds"])
        drawn = set(self.models["kinds"]) | set(self.models["colours"]) | {"plant"}
        self.assertEqual(kinds - drawn, set())

    def test_a_plant_has_a_model_for_each_stage_and_the_ground_a_colour_for_each_season(self):
        for species in self.definition["plants"].values():
            self.assertLessEqual(len(species["stages"]), len(self.models["plant_stages"]))
        self.assertEqual(set(self.models["ground"]), {s["name"] for s in self.definition["seasons"]})

    def test_the_window_has_no_way_to_act(self):
        source = (SPECTATOR / "main.gd").read_text()
        for word in ('"act"', '"observe"', '"wait"', '"role": "agent"'):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
