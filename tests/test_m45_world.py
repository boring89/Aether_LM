"""M45: the world's rules, its protocol over a real socket, the bridge and the text the model reads.
The world is the Python fake (the same rules and protocol as the Godot server)."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aether.world import protocol, render
from aether.world.bridge import (SshTransport, TcpTransport, WorldAway, WorldBridge, WorldRefused, connect,
                                 ssh_argv)
from aether.world.fake import FakeWorld, free_port, serve
from aether.world.protocol import ProtocolError
from aether.world.rules import (Rules, clock_text, direction, light, load_definition, phase, weather_kind)


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def world(tmp=None, clock=None):
    clock = clock or Clock()
    return FakeWorld(data_dir=tmp, clock=clock, sleep=clock.sleep), clock


def agent(w):
    bridge = WorldBridge(w.session())
    bridge.hello()
    return bridge


class DefinitionTest(unittest.TestCase):
    def test_the_definition_is_sound(self):
        d = load_definition()
        ids = [o["id"] for o in d["objects"]] + [p["id"] for p in d["places"]]
        self.assertEqual(len(ids), len(set(ids)))
        for i in ids:
            self.assertRegex(i, protocol.ID)
        self.assertNotIn("here", ids)
        by = {o["id"]: o for o in d["objects"]}
        for o in d["objects"]:
            self.assertTrue(("at" in o) != ("in" in o), o["id"])
            if "in" in o:
                self.assertTrue(by[o["in"]].get("surface") or by[o["in"]].get("container"))
            else:
                self.assertTrue(all(abs(c) <= d["size"] / 2 for c in o["at"]), o["id"])
        self.assertGreaterEqual(len(d["objects"]), 10)


class RulesTest(unittest.TestCase):
    def test_small_things(self):
        self.assertEqual([phase(h) for h in (0, 5, 6.9, 7, 17.9, 18, 19.9, 20)],
                         ["night", "dawn", "dawn", "day", "day", "dusk", "dusk", "night"])
        self.assertEqual(clock_text(6 * 3600 + 61), "06:01")
        self.assertEqual([direction(0, -3), direction(3, 0), direction(0, 3), direction(-3, 0), direction(2, -2),
                          direction(0.1, 0.1)], ["north", "east", "south", "west", "north-east", "here"])
        self.assertGreater(light(12, "clear"), light(12, "rain"))
        self.assertEqual(light(0, "clear"), 0.05)
        kinds = load_definition()["seasons"][0]["weather"]
        seen = {weather_kind(s, 4517, kinds) for s in range(60)}
        self.assertEqual(seen, set(kinds))  # every kind comes up
        self.assertEqual(weather_kind(3, 4517, kinds), weather_kind(3, 4517, kinds))

    def test_time_runs_whether_or_not_anyone_is_there(self):
        w, clock = world()
        o = agent(w).observe()
        self.assertEqual((o["time"]["day"], o["time"]["clock"], o["time"]["phase"]), (1, "08:00", "day"))
        clock.now += 3600  # one real hour = 12 world hours
        w.tick()
        t = w.rules.time(clock.now)
        self.assertEqual((t["day"], t["clock"], t["phase"]), (1, "20:00", "night"))
        kinds = [e["kind"] for e in w.events]
        self.assertEqual(kinds.count("hour"), 1)  # one tick: one hour mark, however long the gap
        self.assertIn("phase", kinds)
        self.assertIn("weather", kinds)
        clock.now += 3600
        self.assertEqual(w.rules.time(clock.now)["day"], 2)

    def test_the_clock_survives_a_restart(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            w, clock = world(tmp)
            b = agent(w)
            b.act("go_to", "basket")
            b.wait(10)
            b.act("pick_up", "basket")
            w.close()
            clock.now += 7200  # down for two real hours = one world day
            w2, _ = world(tmp, clock)
            o = agent(w2).observe()
            self.assertEqual((o["time"]["day"], o["self"]["holding"]["id"]), (2, "basket"))
            start = [e for e in w2.events if e["kind"] == "start"][0]
            self.assertAlmostEqual(start["data"]["away"], 7200, delta=1)
            self.assertGreater(start["seq"], w.events[-1]["seq"])  # the numbering goes on
            lines = [json.loads(l) for f in sorted(tmp.glob("events-*.jsonl")) for l in f.read_text().splitlines()]
            self.assertEqual([e["seq"] for e in lines], list(range(1, len(lines) + 1)))
            self.assertEqual({"start", "enter", "move", "arrive", "pick_up", "shutdown"} - {e["kind"] for e in lines},
                             set())
            for e in lines:
                self.assertEqual(set(e), {"seq", "t", "day", "clock", "kind", "actor", "text", "data"})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_walking_takes_time_and_the_world_does_it(self):
        w, clock = world()
        b = agent(w)
        r = b.act("go_to", "oak")
        self.assertFalse(r["result"]["done"])
        self.assertAlmostEqual(r["result"]["seconds"], (6 ** 2 + 10 ** 2) ** 0.5 / 1.4, delta=0.1)
        o = r["observation"]
        self.assertEqual(o["self"]["doing"], "walking to the old oak")
        self.assertEqual([a["action"] for a in o["actions"]], ["look_around", "stop", "see"])  # M52: "see" always last
        with self.assertRaises(WorldRefused) as cm:
            b.act("go_to", "pond")
        self.assertEqual(cm.exception.code, "WALKING")
        t0 = clock.now
        waited = b.wait(60)
        self.assertLess(clock.now - t0, 10)  # it came back on arrival, not after 60 s
        self.assertIsNone(waited["observation"]["self"]["doing"])
        self.assertEqual(waited["observation"]["self"]["at"], [6.0, 10.0])
        self.assertEqual(waited["observation"]["self"]["place_id"], "oak")
        self.assertEqual([e["kind"] for e in w.events if e["actor"] == "aether"], ["enter", "move", "refused", "arrive"])

    def test_stop_half_way(self):
        w, clock = world()
        b = agent(w)
        b.act("go_to", "stones")
        clock.now += 5
        o = b.act("stop")["observation"]
        self.assertIsNone(o["self"]["doing"])
        self.assertAlmostEqual((o["self"]["at"][0] ** 2 + o["self"]["at"][1] ** 2) ** 0.5, 7.0, delta=0.1)

    def test_pick_up_and_place(self):
        w, clock = world()
        b = agent(w)
        with self.assertRaises(WorldRefused) as cm:
            b.act("pick_up", "apple-1")
        self.assertEqual(cm.exception.code, "TOO_FAR")
        b.act("go_to", "apple-1")
        o = b.wait(30)["observation"]
        self.assertIn({"action": "pick_up", "target": "apple-1", "says": "pick up a red apple"}, o["actions"])
        o = b.act("pick_up", "apple-1")["observation"]
        self.assertEqual(o["self"]["holding"]["id"], "apple-1")
        self.assertNotIn("apple-1", [n["id"] for n in o["near"]])
        self.assertFalse([a for a in o["actions"] if a["action"] == "pick_up"])  # one thing at a time
        for target, code in (("apple-2", "HANDS_FULL"), ("oak-tree", "NOT_PORTABLE"), ("nothing", "NO_TARGET")):
            with self.assertRaises(WorldRefused) as cm:
                b.act("pick_up", target)
            self.assertEqual(cm.exception.code, code, target)
        with self.assertRaises(WorldRefused) as cm:
            b.act("place", "apple-1", "oak-tree")
        self.assertEqual(cm.exception.code, "NOT_A_CONTAINER")
        # carry it to the basket and put it in
        b.act("go_to", "basket")
        o = b.wait(60)["observation"]
        self.assertLessEqual(len(o["actions"]), render.MAX_ACTIONS)
        put = [a for a in o["actions"] if a["action"] == "place" and a.get("where") == "basket"]
        self.assertEqual(put[0]["says"], "put a red apple in a wicker basket")
        o = b.act("place", "apple-1", "basket")["observation"]
        basket = [n for n in o["near"] if n["id"] == "basket"][0]
        self.assertEqual(basket["holds"], ["apple-1"])
        self.assertIsNone(o["self"]["holding"])
        # the basket carries what is in it
        b.act("pick_up", "basket")
        b.act("go_to", "pond")
        b.wait(60)
        o = b.act("place", "basket", "here")["observation"]
        apple = [n for n in o["near"] if n["id"] == "apple-1"][0]
        self.assertEqual((apple["in"], apple["reach"]), ("basket", True))
        with self.assertRaises(WorldRefused) as cm:
            b.act("place", "basket")
        self.assertEqual(cm.exception.code, "NOT_HOLDING")

    def test_a_surface_fills_up(self):
        w, _ = world()
        r = w.rules
        r.body["at"] = [-12.0, -11.0]
        b = agent(w)
        self.assertEqual(sorted(r.contents("table")), ["cup", "lantern"])
        r.objects["table"]["capacity"] = 2
        b.act("pick_up", "cup")
        b.act("place", "cup", "table")
        b.act("pick_up", "cup")
        r.objects["stick"].update(at=None, **{"in": "table"})
        with self.assertRaises(WorldRefused) as cm:
            b.act("place", "cup", "table")
        self.assertEqual(cm.exception.code, "FULL")

    def test_night_and_fog_shorten_sight(self):
        w, clock = world()
        b = agent(w)
        r = w.rules
        day = night = None
        for step in range(48 * 10):
            now = clock.now + step * 150  # every half world hour
            t, kind = r.time(now), r.weather(now)["kind"]
            if t["clock"] == "12:00" and kind == "clear" and day is None:
                day = r.sight(now)
                self.assertEqual(r.sight(now), 25.0)
            if t["clock"] == "12:00" and kind == "fog":
                self.assertAlmostEqual(r.sight(now), 9.95, delta=0.06)
            if t["phase"] == "night" and night is None:
                night, at_night = r.sight(now), now
        clock.now = at_night
        self.assertGreater(day, 20)
        self.assertLess(night, 10)
        o = b.observe()
        self.assertTrue(all(n["distance"] <= o["sight"] for n in o["near"]))
        with self.assertRaises(WorldRefused) as cm:
            b.act("look_at", "feather")  # 22 m away in the dark
        self.assertEqual(cm.exception.code, "NOT_VISIBLE")
        self.assertIn("go_to", [a["action"] for a in o["actions"]])  # known places can still be walked to

    def test_look_at(self):
        w, _ = world()
        b = agent(w)
        r = b.act("look_at", "basket")
        self.assertIn("wicker", r["result"]["text"])
        self.assertEqual(r["result"]["detail"]["holds"], [])
        self.assertEqual(r["observation"]["self"]["facing"], "south-west")

    def test_one_body(self):
        w, _ = world()
        first = agent(w)
        with self.assertRaises(WorldRefused) as cm:
            agent(w)
        self.assertEqual(cm.exception.code, "BUSY")
        watcher = WorldBridge(w.session())
        watcher.hello("spectator")
        self.assertIn("apple-1", watcher.state()["state"]["objects"])
        with self.assertRaises(WorldRefused) as cm:
            watcher.act("look_around")
        self.assertEqual(cm.exception.code, "NOT_ALLOWED")
        first.close()
        agent(w)
        self.assertEqual([e["kind"] for e in w.events if e["actor"] == "aether"], ["enter", "leave", "enter"])

    def test_bad_requests(self):
        w, _ = world()
        s = w.session()
        self.assertEqual(s.request({"id": 1, "op": "observe"})["error"], "NO_HELLO")
        self.assertEqual(s.request({"id": 2, "op": "fly"})["error"], "UNKNOWN_OP")
        s.request({"id": 3, "op": "hello", "role": "agent"})
        self.assertEqual(s.request({"id": 4, "op": "act", "action": "teleport"})["error"], "UNKNOWN_ACTION")
        self.assertEqual(s.request({"id": 5, "op": "act", "action": "go_to", "target": "../x"})["error"], "NO_TARGET")
        self.assertEqual(s.request({"id": 6, "op": "act", "action": "go_to", "target": 5})["error"], "NO_TARGET")
        self.assertEqual(s.request({"id": 7, "op": "wait", "seconds": 10 ** 6})["error"], "BAD_REQUEST")
        self.assertEqual(s.request({"id": 8, "op": "wait", "seconds": True})["error"], "BAD_REQUEST")
        with self.assertRaises(ProtocolError):
            protocol.decode(b"x" * (protocol.MAX_LINE + 1))
        with self.assertRaises(ProtocolError):
            protocol.decode(b"[1]\n")


class SocketTest(unittest.TestCase):
    def setUp(self):
        self.world = FakeWorld()
        self.server, self.port = serve(self.world)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_a_visit_over_tcp(self):
        b = WorldBridge(connect(f"tcp:127.0.0.1:{self.port}"))
        self.assertEqual(b.hello()["protocol"], protocol.PROTOCOL)
        self.world.rules.d = dict(self.world.rules.d, walk_speed=40.0)  # do not make the test walk for 2 s
        r = b.act("go_to", "basket")
        self.assertFalse(r["result"]["done"])
        o = b.wait(5)["observation"]
        self.assertIsNone(o["self"]["doing"])
        self.assertEqual(b.act("pick_up", "basket")["observation"]["self"]["holding"]["id"], "basket")
        b.close()
        for _ in range(100):
            if self.world.agent is None:
                break
            import time
            time.sleep(0.01)
        self.assertIsNone(self.world.agent)

    def test_a_spectator_gets_events_pushed(self):
        watcher = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        f = watcher.makefile("rwb")
        for i, op in enumerate(("hello", "subscribe"), 1):
            f.write(protocol.encode({"id": i, "op": op, "role": "spectator"}))
            f.flush()
            self.assertTrue(protocol.decode(f.readline())["ok"])
        b = WorldBridge(TcpTransport("127.0.0.1", self.port))
        b.hello()
        b.act("look_at", "basket")
        pushed = [protocol.decode(f.readline())["event"]["kind"] for _ in range(2)]
        self.assertEqual(pushed, ["enter", "look_at"])
        b.close()
        watcher.close()

    def test_garbage_and_a_dropped_world(self):
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        raw.sendall(b"not json\n")
        self.assertEqual(protocol.decode(raw.makefile("rb").readline())["error"], "BAD_REQUEST")
        raw.close()
        with self.assertRaises(WorldAway):
            TcpTransport("127.0.0.1", free_port(), connect_timeout=1)
        b = WorldBridge(TcpTransport("127.0.0.1", self.port))
        b.hello()
        b.transport.sock.shutdown(socket.SHUT_RDWR)
        with self.assertRaises(WorldAway):
            b.observe()


class SshTest(unittest.TestCase):
    def test_the_command_line_cannot_be_widened(self):
        argv = ssh_argv("ych@192.168.0.249", "aether-world-relay", "/k", "/kh")
        self.assertEqual(argv[-2:], ["ych@192.168.0.249", "aether-world-relay"])
        for must in ("ClearAllForwardings=yes", "ForwardAgent=no", "StrictHostKeyChecking=yes", "BatchMode=yes",
                     "IdentitiesOnly=yes", "UserKnownHostsFile=/kh"):
            self.assertIn(must, argv)
        self.assertEqual(argv[1:3], ["-F", "/dev/null"])
        for bad in ("ych@host -oProxyCommand=x", "-oProxyCommand=x", "ych@host;id", "host", "ych@-host"):
            with self.assertRaises(ValueError):
                ssh_argv(bad, "relay")
        for bad in ("relay; id", "relay $(id)", "a b", ""):
            with self.assertRaises(ValueError):
                ssh_argv("ych@host", bad)
        with self.assertRaises(ValueError):
            connect("udp:1.2.3.4:5")

    def test_a_reply_longer_than_a_request_line_comes_through(self):
        """01-02: the world's state grew to 17.9 KB, past the 16 KiB line; every look with her eyes then broke the
        connection and put her out of the world. Requests stay at 16 KiB; replies may be longer."""
        answer = ("import json,sys\n"
                  "for line in sys.stdin:\n"
                  "    m = json.loads(line)\n"
                  "    print(json.dumps({'id': m['id'], 'ok': True, 'objects': ['x' * 90] * 250}), flush=True)\n")
        t = SshTransport("ych@g16", popen=lambda argv, **kw: subprocess.Popen([sys.executable, "-I", "-c", answer], **kw))
        try:
            reply = t.request({"id": 1, "op": "state"}, 10)
            self.assertGreater(len(json.dumps(reply)), protocol.MAX_LINE)
            self.assertEqual(len(reply["objects"]), 250)
            self.assertEqual(t.request({"id": 2, "op": "state"}, 10)["id"], 2)  # and the stream is still in step
        finally:
            t.close()
        with self.assertRaises(ProtocolError):  # what she sends is still held to the line
            protocol.encode({"id": 1, "op": "say", "text": "x" * protocol.MAX_LINE})
        with self.assertRaises(ProtocolError):
            protocol.decode(b"{}" + b" " * protocol.MAX_REPLY, protocol.MAX_REPLY)

    def test_the_relay_pumps_bytes_to_the_world(self):
        """The ssh transport against the real relay, with ssh itself replaced by running the relay here."""
        w = FakeWorld()
        server, port = serve(w)
        relay = Path(protocol.__file__).with_name("relay.py")
        seen = []

        def popen(argv, **kw):
            seen.append(argv)
            return subprocess.Popen([sys.executable, "-I", str(relay)], env={"AETHER_WORLD_PORT": str(port)}, **kw)

        try:
            b = WorldBridge(SshTransport("ych@g16", popen=popen))
            self.assertEqual(b.hello()["world"], "the meadow")
            self.assertEqual(b.observe()["self"]["place_id"], "meadow")
            b.close()
            self.assertEqual(seen[0][0], "ssh")
            # no world behind the relay: the connection just ends
            server.shutdown()
            server.server_close()
            away = WorldBridge(SshTransport("ych@g16", popen=lambda argv, **kw: subprocess.Popen(
                [sys.executable, "-I", str(relay)], env={"AETHER_WORLD_PORT": str(free_port())}, **kw)))
            with self.assertRaises(WorldAway):
                away.hello()
        finally:
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001
                pass


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.w, self.clock = world()
        self.b = agent(self.w)

    def test_what_the_model_reads(self):
        o = self.b.observe()
        text = render.describe(o)
        for part in ("Day 1, 08:00 (day)", "You are at the meadow, facing north.", "Your hands are empty.",
                     "- a wicker basket: 2 m to the south-west", "Places you know:", "the pond (13 m south-west)"):
            self.assertIn(part, text)
        self.assertNotIn("basket\"", text)  # names, not ids or JSON
        menu = render.menu(o).splitlines()
        self.assertEqual(menu[0], "[1] look around")
        self.assertLessEqual(len(menu), render.MAX_ACTIONS)
        self.assertTrue(any("walk to the pond" in line for line in menu))

    def test_the_reply_is_a_number_from_the_list(self):
        o = self.b.observe()
        n = [i for i, a in enumerate(render.offered(o), 1) if a.get("target") == "pond"][0]
        for reply in (f"DO {n}\nWHY: the water", f"do {n}", f"{n}", f"[{n}]", f"DO: {n}.", f"ACTION {n}"):
            kind, action, _ = render.parse(reply, o)
            self.assertEqual((kind, action["target"]), ("do", "pond"), reply)
        self.assertEqual(render.parse(f"DO {n}\nWHY: the water", o)[2], "the water")
        self.assertEqual(render.parse("LEAVE\nWHY: enough", o)[:1] + render.parse("LEAVE\nWHY: enough", o)[2:],
                         ("leave", "enough"))
        for reply in ("DO 99", "DO 0", "go to the pond", "", "DO pond", "I will DO 3 things"):
            self.assertEqual(render.parse(reply, o)[0], "unclear", reply)

    def test_things_on_things(self):
        self.w.rules.body["at"] = [-12.0, -11.0]
        text = render.describe(self.b.observe())
        self.assertIn("- a wooden table: 1 m to the north, holding a clay cup, a brass lantern (within reach)", text)
        self.assertIn("- a clay cup: 1 m to the north, on or in a wooden table (within reach)", text)


if __name__ == "__main__":
    unittest.main()
