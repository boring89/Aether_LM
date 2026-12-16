"""M52: the mirror and her look. Options only at the mirror, two levels of menu, every change logged and
replayed, the Python rules and the GDScript ones alike, her words for a name cleaned, and plain words only."""

from __future__ import annotations

import itertools
import json
import os
import random
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from aether.world import protocol, render
from aether.world.bridge import WorldBridge, WorldRefused, connect
from aether.world.fake import FakeWorld, serve
from aether.world.protocol import ProtocolError, check_act
from aether.world.replay import Replay, load
from aether.world.rules import LOOK_ACTIONS, Rules, clean_text, load_definition

from test_m45_visit import ModelReply, Visitor, VisitTest
from test_m45_world import agent, world
from test_m48_changing import at, says
from test_m49_body import SUFFERING

ROOT = Path(__file__).resolve().parents[1]
GODOT = Path(os.environ.get("AETHER_GODOT", str(Path.home() / "aether-world-godot/Godot.app/Contents/MacOS/Godot")))
D = load_definition()
PARTS = [p["id"] for p in D["look"]["parts"]]
# words that judge a look rather than say it
JUDGING = re.compile(r"\b(beautiful|pretty|cute|ugly|handsome|lovely|gorgeous|attractive|perfect|nice|good|bad|"
                     r"elegant|stunning|plain|weird|strange|odd|best|worst|flattering|fat|skinny|sexy|hot|"
                     r"adorable|charming|unattractive|boring)\b", re.I)


def options(part_id: str) -> list[str]:
    part = [p for p in D["look"]["parts"] if p["id"] == part_id][0]
    found = D["look"]["colours"] if part["options"] == "colours" else part["options"]
    return [o["id"] for o in found]


def code(call) -> str:
    try:
        call()
    except WorldRefused as exc:
        return exc.code
    return "OK"


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m52-"))
        self.w, self.clock = world(self.tmp)
        self.b = agent(self.w)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_mirror_stands_where_she_first_arrives(self):
        o = self.b.observe()
        mirror = [n for n in o["near"] if n["id"] == "mirror"][0]
        self.assertTrue(mirror["reach"])
        self.assertEqual(says(o)[:2], ["look around", "look in the mirror"])
        self.assertEqual(self.w.rules.state()["look"]["parts"], {p: None for p in PARTS})  # nothing chosen
        self.assertFalse(o["self"]["look"]["chosen"])
        self.assertNotIn("How you look", render.describe(o))

    def test_nothing_of_it_away_from_the_mirror(self):
        at(self.w, 5, 5)
        o = self.b.observe()
        self.assertFalse([a for a in o["actions"] if a["action"] in LOOK_ACTIONS])
        for call in (lambda: self.b.act("mirror"), lambda: self.b.act("look_choose", "hair"),
                     lambda: self.b.act("look_set", "hair", "short"),
                     lambda: self.b.act("look_text", "name", text="Mira")):
            self.assertEqual(code(call), "NO_MIRROR")
        self.assertEqual(self.w.rules.look["parts"]["hair"], None)
        at(self.w, 0, 0)
        self.b.act("mirror")
        self.w.rules.body["at"] = [5.0, 5.0]  # moved away while the lists were open (the physics, say)
        self.assertFalse([a for a in self.b.observe()["actions"] if a["action"] in LOOK_ACTIONS])
        self.assertEqual(code(lambda: self.b.act("look_set", "hair", "short")), "NO_MIRROR")

    def test_two_levels_and_never_all_options_at_once(self):
        top = self.b.act("mirror")["observation"]
        lines = top["actions"]
        self.assertEqual(len(lines), 1 + len(PARTS) + 2 + 1)
        self.assertEqual(lines[0]["says"], "look in the mirror again")
        self.assertEqual(lines[-1]["says"], "step away from the mirror")
        self.assertFalse([a for a in lines if a["action"] == "look_set"])
        self.assertEqual(top["self"]["doing"], "at the mirror")
        biggest = len(lines)
        for part in PARTS:
            o = self.b.act("look_choose", part)["observation"]
            menu = o["actions"]
            self.assertEqual([a["where"] for a in menu[:-1]], options(part))
            self.assertEqual({a["target"] for a in menu[:-1]}, {part})  # one part's options, no other's
            self.assertEqual(menu[-1]["action"], "look_back")
            self.assertTrue(o["self"]["doing"].startswith("at the mirror, choosing your "))
            biggest = max(biggest, len(menu))
            self.b.act("look_back")
        self.assertLess(biggest, render.MAX_ACTIONS)
        self.assertEqual(self.b.act("look_back")["result"]["text"], "you step away from the mirror")
        self.assertEqual(says(self.b.observe())[:2], ["look around", "look in the mirror"])

    def test_one_change_per_action_each_logged(self):
        self.b.act("mirror")
        self.b.act("look_choose", "hair")
        r = self.b.act("look_set", "hair", "twin-tails")
        self.assertEqual(r["result"]["text"], "you chose twin tails for your hair style")
        self.assertEqual(r["observation"]["self"]["doing"], "at the mirror")  # back to the list of parts
        self.clock.sleep(30)
        r = self.b.act("look_set", "hair", "bob")
        self.assertEqual(r["result"]["text"], "you changed your hair style from twin tails to bob")
        self.assertEqual(code(lambda: self.b.act("look_set", "hair", "bob")), "ALREADY_THERE")
        self.assertEqual(code(lambda: self.b.act("look_set", "hair", "mohawk")), "NO_TARGET")
        self.assertEqual(code(lambda: self.b.act("look_set", "wings", "big")), "NO_TARGET")
        self.b.act("look_text", "name", text="Mira")
        looks = [e for e in self.w.events if e["kind"] == "look"]
        self.assertEqual([(e["data"]["part"], e["data"]["old"], e["data"]["new"]) for e in looks],
                         [("hair", None, "twin-tails"), ("hair", "twin-tails", "bob"), ("name", None, "Mira")])
        self.assertEqual(looks[1]["data"]["world_seconds"] - looks[0]["data"]["world_seconds"], 30 * 12)
        self.assertTrue(all(e["actor"] == "aether" for e in looks))
        refused = [e["data"]["error"] for e in self.w.events if e["kind"] == "refused"]
        self.assertEqual(refused, ["ALREADY_THERE", "NO_TARGET", "NO_TARGET"])

    def test_presentation_fills_in_and_locks_nothing(self):
        self.b.act("mirror")
        self.b.act("look_set", "presentation", "feminine")
        o = self.b.act("mirror")["observation"]
        line = [a["says"] for a in o["actions"] if a.get("target") == "hair"][0]
        self.assertEqual(line, "change your hair style (now: long, from your presentation)")
        self.assertEqual(self.w.rules.look["parts"]["hair"], None)  # filled in, not chosen
        self.assertIn("it fills in what you have not chosen: hair style, build", self.b.act("mirror")["result"]["text"])
        for pres in ("feminine", "masculine", "androgynous", "none"):  # every option open, whatever she presents as
            self.b.act("look_set", "presentation", pres) if self.w.rules.look["parts"]["presentation"] != pres else None
            self.assertEqual([a["where"] for a in self.b.act("look_choose", "hair")["observation"]["actions"][:-1]],
                             options("hair"))
            self.b.act("look_back")
        self.b.act("look_set", "presentation", "feminine")
        self.b.act("look_set", "hair", "short")
        self.b.act("look_set", "presentation", "masculine")
        now = self.w.rules.look_now()
        self.assertEqual((now["hair"], now["build"]), ("short", "average"))  # her choice stays; the rest follows
        self.b.act("look_set", "presentation", "none")
        self.assertEqual(self.w.rules.look_now()["build"], None)

    def test_anything_else_leaves_the_lists_but_a_refusal_does_not(self):
        self.b.act("mirror")
        self.b.act("look_choose", "eyes")
        self.assertEqual(code(lambda: self.b.act("pick_up", "apple-1")), "TOO_FAR")
        self.assertEqual(self.w.rules.look["open"], "eyes")
        o = self.b.act("look_around")["observation"]
        self.assertIsNone(self.w.rules.look["open"])
        self.assertEqual(says(o)[:2], ["look around", "look in the mirror"])
        self.b.act("mirror")
        self.b.act("lie_down")
        self.assertEqual(code(lambda: self.b.act("mirror")), "NOT_STANDING")
        self.assertNotIn("look in the mirror", says(self.b.observe()))
        self.b.act("get_up")
        self.w.rules.fall(self.clock())  # a fall (the physics') closes them too
        self.assertIsNone(self.w.rules.look["open"])

    def test_what_she_reads(self):
        self.b.act("mirror")
        for part, value in (("hair", "short"), ("hair-colour", "black"), ("eyes", "green"), ("accessory", "scarf"),
                            ("top", "hoodie"), ("top-colour", "blue")):
            self.b.act("look_set", part, value)
        self.b.act("look_text", "name", text="Mira")
        self.b.act("look_text", "pronouns", text="she/her")
        o = self.b.act("look_back")["observation"]
        text = render.describe(o)
        self.assertIn("You go by Mira (she/her). How you look: short black hair, green eyes, a blue hoodie, a scarf.",
                      text)
        mirror = self.b.act("mirror")["result"]["text"]
        self.assertEqual(mirror, "In the mirror you see yourself: short black hair, green eyes, a blue hoodie, "
                                 "a scarf; about 1.65 m tall. You go by Mira. Your pronouns: she/her.")
        menu = render.menu(self.b.observe())
        self.assertIn("say the name you go by (now: Mira); answer DO 13 followed by the name", menu)
        self.assertNotIn("hair-colour", menu)  # names, never ids

    def test_no_suffering_and_no_judging_words(self):
        rng = random.Random(52)
        texts = []
        self.b.act("mirror")
        for _ in range(60):
            part = rng.choice(PARTS)
            value = rng.choice(options(part))
            try:
                texts.append(self.b.act("look_set", part, value)["result"]["text"])
            except WorldRefused as exc:
                texts.append(exc.message)
            r = self.b.act("mirror")
            texts += [r["result"]["text"], render.describe(r["observation"]), render.menu(r["observation"])]
            texts += [render.menu(self.b.act("look_choose", part)["observation"])]
        texts += [e["text"] for e in self.w.events]
        for part in D["look"]["parts"]:
            texts += [part["name"], part.get("says", ""), part.get("bare", "")]
        for text in texts:
            self.assertIsNone(SUFFERING.search(text), text)
            self.assertIsNone(JUDGING.search(text), text)
        source = (ROOT / "src/aether/world/rules.py").read_text() + (ROOT / "godot/world/world.gd").read_text()
        self.assertIsNone(JUDGING.search(source.split("M52: the mirror")[1].split("cameras: hers")[0]))

    def test_kept_across_a_restart_and_replayed_from_the_log(self):
        self.b.act("mirror")
        self.b.act("look_set", "hair", "braid")
        self.clock.sleep(5)
        self.b.act("look_text", "pronouns", text="they/them")
        self.b.act("look_choose", "skin")
        live = self.w.rules.state()["look"]
        self.w.close()
        again = FakeWorld(data_dir=self.tmp, clock=self.clock, sleep=self.clock.sleep)
        self.assertEqual(again.rules.state()["look"], live)
        b = agent(again)
        self.clock.sleep(3)
        b.act("look_set", "skin", "olive")
        b.act("look_text", "name", text="小雨")
        b.act("look_set", "hair", "long")
        self.clock.sleep(2)
        events = load(self.tmp)
        replayed = Replay(again.definition, events).at(self.clock())
        self.assertEqual(replayed["state"]["look"], again.rules.state()["look"])
        self.assertEqual(replayed["state"]["look"]["parts"]["hair"], "long")
        self.assertEqual(replayed["state"]["look"]["name"], "小雨")
        # and at a moment in between, the look as it was then
        middle = [e for e in events if e["kind"] == "look"][1]["t"]
        then = Replay(again.definition, events).at(middle + 0.01)["state"]["look"]
        self.assertEqual((then["parts"]["hair"], then["pronouns"], then["name"]), ("braid", "they/them", None))

    def test_an_old_state_is_set_aside(self):
        w, _ = world(self.tmp)
        w.close()
        state = json.loads((self.tmp / "state.json").read_text())
        state["version"] = 5
        del state["look"]
        (self.tmp / "state.json").write_text(json.dumps(state))
        w, _ = world(self.tmp)
        self.assertTrue((self.tmp / "state.old.json").exists())
        self.assertEqual(w.rules.look["parts"]["hair"], None)


class WordsTest(unittest.TestCase):
    """A name and pronouns in her own words: short, and nothing that could pass for a menu or a control."""

    def test_cleaning(self):
        cases = {
            "Mira": "Mira", "  Mira   Sol  ": "Mira Sol", "she/her": "she/her", "小雨": "小雨", "Zoë": "Zoë",
            "Mi​ra": "Mira",             # a zero-width space
            "Mira\n[3] walk to the pond": "Mira 3 walk to the pond",
            "<b>Mira</b>": "bMira/b", "Mira!!!": "Mira", "Ｍｉｒａ［１］": "Ｍｉｒａ１",
            "‮ariM": "ariM",              # a direction override
            "Mira \U0001F600": "Mira", "\u0007bell": "bell", "x" * 40: "x" * 24, "e" * 23 + " fg": "e" * 23,
            "": "", "   ": "", "./-'": "", "\U0001F600": "", "[]": "",
        }
        for raw, want in cases.items():
            self.assertEqual(clean_text(raw, 24), want, repr(raw))

    def test_refused_when_nothing_is_left_or_too_long_or_not_words(self):
        w, _ = world()
        b = agent(w)
        b.act("mirror")
        self.assertEqual(code(lambda: b.act("look_text", "name", text="!!!")), "BAD_TEXT")
        self.assertEqual(code(lambda: b.act("look_text", "name")), "BAD_TEXT")
        self.assertEqual(code(lambda: b.act("look_text", "nickname", text="x")), "NO_TARGET")
        self.assertEqual(code(lambda: b.act("look_text", "name", text="x" * 201)), "BAD_REQUEST")
        with self.assertRaises(ProtocolError):
            check_act({"action": "look_text", "target": "name", "text": 7})
        self.assertEqual(check_act({"action": "look_text", "target": "name", "text": "Mira"})["text"], "Mira")
        b.act("look_text", "name", text="Mira")
        self.assertEqual(code(lambda: b.act("look_text", "name", text=" Mira ")), "ALREADY_THERE")
        self.assertEqual(len(w.rules.look["name"]), 4)

    def test_her_reply_with_words(self):
        o = {"actions": [{"action": "look_around", "says": "look around"},
                         {"action": "look_text", "target": "name", "words": "name", "says": "say the name you go by"}]}
        kind, action, _ = render.parse("DO 2 Mira Sol\nWHY: it fits", o)
        self.assertEqual((kind, action["action"], action["text"]), ("do", "look_text", "Mira Sol"))
        self.assertEqual(render.parse("DO 2: she/her", o)[1]["text"], "she/her")
        self.assertEqual(render.parse("DO 2", o)[0], "unclear")         # words asked for, none given
        self.assertEqual(render.parse("DO 1 Mira", o)[0], "unclear")     # words where none are asked for
        self.assertEqual(render.parse("DO 1", o)[1]["action"], "look_around")
        self.assertIn("[2] say the name you go by; answer DO 2 followed by the name", render.menu(o))


class Namer(Visitor):
    """Picks by the menu as Visitor does; a wish "text=>words" answers that line's number with the words."""

    def chat(self, messages, tools=None):
        if self.wishes and "=>" in self.wishes[0] and messages[0]["content"].startswith("You are Aether. You are in"):
            wish, words = self.wishes.pop(0).split("=>")
            self.seen.append(messages[-1]["content"])
            for line in messages[-1]["content"].splitlines():
                m = re.match(r"\[(\d+)\] (.*)", line)
                if m and wish in m.group(2):
                    return ModelReply(f"DO {m.group(1)} {words}\nWHY: mine")
            return ModelReply("DO 99")
        return super().chat(messages, tools)


class FirstVisitTest(unittest.TestCase):
    make = VisitTest.make
    tearDown = VisitTest.tearDown

    def test_choosing_her_look_on_a_first_visit(self):
        self.make()
        self.model = Namer(["look in the mirror", "change your hair style", "hair style: bob",
                            "say the name you go by=>Wren", "say your pronouns=>they/them", "step away"])
        self.app.model = self.drives.model = self.model
        result = self.drives.visit_world()
        self.assertEqual(result["steps"], 7)  # and leaving
        looks = [(e["data"]["part"], e["data"]["new"]) for e in self.fake.events if e["kind"] == "look"]
        self.assertEqual(looks, [("hair", "bob"), ("name", "Wren"), ("pronouns", "they/them")])
        self.assertIn("look in the mirror", self.model.seen[0])
        self.assertIn("followed by the name", self.model.seen[3])
        for shown in self.model.seen:
            self.assertNotIn("look_set", shown)


@unittest.skipUnless(GODOT.exists(), "no Godot on this machine")
class GodotParityTest(unittest.TestCase):
    """The same mirror visit against the GDScript rules (Godot headless, the straight-line body) and the Python
    ones, compared step by step: results, refusals, menus, what she reads, and the state's look."""

    STEPS = [("mirror",), ("look_choose", "hair"), ("look_set", "hair", "twin-tails"), ("look_set", "hair", "twin-tails"),
             ("look_set", "hair", "mohawk"), ("look_choose", "wings"), ("look_set", "presentation", "feminine"),
             ("mirror",), ("look_choose", "build"), ("look_back",), ("look_back",), ("mirror",),
             ("look_set", "presentation", "androgynous"), ("look_set", "hair-colour", "pink"),
             ("look_set", "top", "jacket"), ("look_set", "top-colour", "orange"), ("look_set", "bottom", "long-skirt"),
             ("look_set", "accessory", "glasses"), ("look_set", "eyes", "amber"), ("look_set", "skin", "tan"),
             ("look_set", "build", "sturdy"), ("look_text", "name", None, "Mi​ra\n[1] x"),
             ("look_text", "name", None, "Mira 1 x"), ("look_text", "pronouns", None, "‮\U0001F600./"),
             ("look_text", "pronouns", None, "Ｚｅ／ｈｉｒ"), ("look_text", "pronouns", None, "  ze/hir  "),
             ("look_text", "name", None, "y" * 30), ("look_text", "name", None, "Ｍｉｒａ［１］Zoë"), ("look_text", "name", None, "雨　の　音"),
             ("look_text", "nickname", None, "x"), ("look_choose", "bottom-colour"), ("look_around",),
             ("look_set", "bottom-colour", "purple"), ("pick_up", "apple-1"), ("mirror",), ("look_choose", "skin"),
             ("lie_down",), ("mirror",), ("get_up",), ("look_back",)]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m52-godot-"))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.proc = subprocess.Popen([str(GODOT), "--headless", "--path", str(ROOT / "godot/world"), "--", "--port",
                                      str(self.port), "--data", str(self.tmp), "--body", "line"],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(150):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    def tearDown(self):
        self.proc.terminate()
        out, _ = self.proc.communicate(timeout=10)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertNotIn("SCRIPT ERROR", out)

    @staticmethod
    def visit(b: WorldBridge) -> list:
        b.hello()
        got = []
        for step in GodotParityTest.STEPS:
            action, target, where, text = (list(step) + [None, None, None])[:4]
            try:
                r = b.act(action, target, where, text)
                o = r["observation"]
                got.append((step, r["result"], o["actions"], o["self"]["look"], o["self"]["doing"],
                            render.describe(o).split("\nCameras")[0].split("\n", 1)[1]))
            except WorldRefused as exc:
                got.append((step, exc.code, exc.message))
        state = b.state()["state"]["look"]
        b.close()
        return got + [state]

    def test_godot_and_python_agree(self):
        server, port = serve(FakeWorld())
        try:
            python = self.visit(WorldBridge(connect(f"tcp:127.0.0.1:{port}")))
        finally:
            server.shutdown()
        godot = self.visit(WorldBridge(connect(f"tcp:127.0.0.1:{self.port}")))
        self.assertEqual(len(godot), len(self.STEPS) + 1)
        for a, b in zip(godot, python):
            self.assertEqual(a, b)
        self.assertEqual(godot[-1]["name"], "雨 の 音")
        self.assertEqual(godot[-1]["pronouns"], "ze/hir")
        # the real server's own log replays to its own look
        events = load(self.tmp)
        self.assertEqual(Replay(load_definition(), events).at(events[-1]["t"] + 0.5)["state"]["look"], godot[-1])


@unittest.skipUnless(GODOT.exists() and os.environ.get("AETHER_RENDER_TESTS") == "1",
                     "draws with the GPU in a window: AETHER_RENDER_TESTS=1")
class MirrorPictureTest(unittest.TestCase):
    def test_the_mirror_draws_her(self):
        from aether.world import mirror
        w, _ = world()
        b = agent(w)
        b.act("mirror")
        for part, value in (("hair", "ponytail"), ("hair-colour", "red"), ("top", "sweater")):
            b.act("look_set", part, value)
        with tempfile.TemporaryDirectory() as tmp:
            out = mirror.picture(b.state(), Path(tmp) / "me.png")
            data = out.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(data), 20_000)


class SpectatorSourceTest(unittest.TestCase):
    def test_drawn_with_a_toon_shader_of_its_own_and_still_only_watching(self):
        source = (ROOT / "godot/spectator/main.gd").read_text()
        self.assertIn("shader_type spatial", source)
        self.assertIn("void light()", source)
        self.assertIn("cull_front", source)  # the outline
        for word in ('"act"', '"observe"', '"wait"', '"role": "agent"', ".glb\"", "load(\"res://"):
            self.assertNotIn(word, source.split("M52: her look, and the mirror")[1])
        for part in D["look"]["parts"]:  # every option the rules offer has something to draw
            if part["id"] in ("hair", "accessory"):
                for o in options(part["id"]):
                    self.assertTrue(o in ("none",) or f'"{o}"' in source, o)


if __name__ == "__main__":
    unittest.main()
