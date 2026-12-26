"""Claude's visits (aether.visitor): when, how long, what it costs, and that nothing reaches the network."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from aether import visitor
from aether.visitor import ClaudeAPI, Visitor, cost, load_key, recent_life


class FakeAPI:
    def __init__(self, replies, usage=None):
        self.replies, self.calls = list(replies), []
        self.usage = usage or {"input_tokens": 1000, "output_tokens": 200}

    def chat(self, system, messages):
        self.calls.append((system, [dict(m) for m in messages]))
        text = self.replies.pop(0) if self.replies else "再見！[END]"
        if isinstance(text, Exception):
            raise text
        return text, "claude-opus-5-5", dict(self.usage), "end_turn"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 10, 15, 0).timestamp()

    def __call__(self):
        return self.t


class Response:
    def __init__(self, status, data):
        self.status_code, self._data = status, data
        self.text = json.dumps(data)

    def json(self):
        return self._data


class VisitorTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.clock = Clock()
        self.said, self.ready = [], None
        self.answers = ["我今天讀了三國演義。", "張角的書我還沒讀到。", "好啊。", "嗯。", "謝謝你。", "再見。"]

    def make(self, api, **kw):
        def visit(text):
            self.said.append(text)
            return self.answers.pop(0) if self.answers else None
        return Visitor(api, visit=visit, ready=lambda: self.ready, recent=lambda: "- 12-10 17:39 read «三國志演義»",
                       state=self.dir / "visitor.json", transcripts=self.dir / "visits", clock=self.clock, **kw)

    def test_a_visit_is_a_conversation_written_down_and_paid_for(self):
        api = FakeAPI(["你好 Aether！最近在讀什麼？", "三國很長呢。張角那段讀到了嗎？", "慢慢讀。我先走了，下次見。[END]",
                       "它在讀三國，對太平要術好奇。"])
        v = self.make(api)
        summary = v.step()
        self.assertEqual(summary["turns"], 2)
        self.assertEqual(self.said, ["你好 Aether！最近在讀什麼？", "三國很長呢。張角那段讀到了嗎？"])  # [END]: not sent
        self.assertIn("read «三國志演義»", api.calls[0][0])  # it knows what Aether did
        self.assertIn("do not\nsuggest the answer", api.calls[0][0])  # 12-11: it cannot see code; it asks
        self.assertEqual(api.calls[1][1][-1]["content"], "Aether：我今天讀了三國演義。")
        text = (self.dir / "visits" / summary["file"]).read_text()
        self.assertIn("**Aether**: 張角的書我還沒讀到。", text)
        self.assertNotIn("[END]", text)
        self.assertEqual(v.state["notes"], ["它在讀三國，對太平要術好奇。"])
        self.assertAlmostEqual(v.state["total_usd"], 4 * cost("claude-opus-5-5", api.usage))
        self.assertIn("它在讀三國", self.make(FakeAPI([])).state["notes"][0])  # kept across restarts

    def test_the_last_turn_asks_for_goodbye_and_turns_are_capped(self):
        api = FakeAPI(["嗨"] * 10)
        v = self.make(api)
        v.turns = 3
        v.step()
        self.assertEqual(len(self.said), 3)
        self.assertIn("最後一輪", api.calls[2][1][-1]["content"])

    def test_when_not_to_visit(self):
        v = self.make(FakeAPI([]))
        self.ready = "the user was here lately"
        self.assertEqual(v.why_not(), "the user was here lately")
        self.assertIsNone(v.step())
        self.ready = None
        self.clock.t = datetime(2026, 12, 10, 3, 0).timestamp()
        self.assertEqual(v.why_not(), "outside the visiting hours")
        self.clock.t = datetime(2026, 12, 10, 12, 0).timestamp()
        self.assertIsNone(v.why_not())
        v.step()
        self.assertEqual(v.why_not(), "visited not long ago")
        self.clock.t += v.min_gap
        self.answers = ["好"] * 6
        v.step()
        self.clock.t += v.min_gap
        self.assertEqual(v.why_not(), "enough visits today")
        self.clock.t += 24 * 3600 - 2 * v.min_gap  # the next day
        self.assertIsNone(v.why_not())

    def test_the_budget_stops_a_visit_and_later_ones(self):
        api = FakeAPI(["嗨"] * 10, usage={"input_tokens": 100_000, "output_tokens": 10_000})  # $0.60 a call
        v = self.make(api, daily_usd=1.0, total_usd=1.5)
        v.step()
        self.assertEqual(len(api.calls), 2)  # over $1 after the second call: no third, and no note
        self.assertEqual(v.why_not(), "today's budget is spent")
        self.clock.t += 24 * 3600
        v.step()
        self.assertEqual(v.why_not(), "the whole budget is spent")

    def test_no_cap_in_all_by_default(self):
        """12-26 the user: no cap in all; only the daily one stops visits."""
        api = FakeAPI(["嗨"] * 10, usage={"input_tokens": 100_000, "output_tokens": 10_000})
        v = self.make(api, daily_usd=1.0)
        v.state["total_usd"] = 10_000.0
        self.assertIsNone(v.total_usd)
        self.assertNotEqual(v.why_not(), "the whole budget is spent")
        v.step()
        self.assertEqual(v.why_not(), "today's budget is spent")
        self.clock.t += 24 * 3600
        self.assertNotIn(v.why_not() or "", ("the whole budget is spent", "today's budget is spent"))

    def test_a_refused_key_stops_visits_and_a_failure_waits(self):
        v = self.make(FakeAPI([PermissionError("the API key was refused (401)")]))
        self.assertIsNone(v.step())
        self.assertIn("401", v.why_not())
        v2 = self.make(FakeAPI([RuntimeError("Claude API HTTP 529 overloaded_error")]))
        v2.stopped = None
        v2.state["last_visit"], v2.state["days"] = 0.0, {}
        self.assertIsNone(v2.step())
        self.assertEqual(v2.why_not(), "visited not long ago")
        self.clock.t += 1800
        self.assertIsNone(v2.why_not())  # tried again in half an hour

    def test_aether_not_answering_ends_the_visit(self):
        self.answers = []
        v = self.make(FakeAPI(["你好？", "筆記"]))
        summary = v.step()
        self.assertEqual(summary["turns"], 1)
        self.assertIn("did not answer", (self.dir / "visits" / summary["file"]).read_text())


class APITest(unittest.TestCase):
    def test_the_request_and_the_reply(self):
        sent = []

        def post(url, headers, json, timeout):
            sent.append((url, headers, json))
            return Response(200, {"model": "claude-opus-5-5", "stop_reason": "end_turn",
                                  "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "你好"}],
                                  "usage": {"input_tokens": 10, "output_tokens": 5}})
        api = ClaudeAPI(key=lambda: "sk-test", model="claude-opus-5-5", post=post)
        self.assertEqual(api.chat("sys", [{"role": "user", "content": "hi"}]),
                         ("你好", "claude-opus-5-5", {"input_tokens": 10, "output_tokens": 5}, "end_turn"))
        url, headers, body = sent[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual((headers["x-api-key"], headers["anthropic-version"]), ("sk-test", "2026-10-21"))
        self.assertNotIn("temperature", body)  # rejected on this API version
        self.assertEqual(body["fallbacks"], "default")

    def test_without_fallbacks_where_not_offered_and_a_refused_key(self):
        calls = []

        def post(url, headers, json, timeout):
            calls.append(json)
            if "fallbacks" in json:
                return Response(400, {"error": {"type": "invalid_request_error", "message": "fallbacks: unknown"}})
            return Response(200, {"content": [{"type": "text", "text": "ok"}], "usage": {}})
        api = ClaudeAPI(key=lambda: "k", model="claude-opus-5-5", post=post)
        self.assertEqual(api.chat("s", [])[0], "ok")
        self.assertEqual(len(calls), 2)
        refused = ClaudeAPI(key=lambda: "k", model="m", post=lambda *a, **k: Response(401, {}))
        with self.assertRaises(PermissionError):
            refused.chat("s", [])
        with self.assertRaises(PermissionError):
            ClaudeAPI(key=lambda: None, model="m", post=post).chat("s", [])


class HelpersTest(unittest.TestCase):
    def test_the_key_from_the_environment_or_the_file(self):
        path = Path(tempfile.mkdtemp()) / "key"
        self.assertIsNone(load_key({}, path))
        path.write_text("sk-file\n")
        self.assertEqual(load_key({}, path), "sk-file")
        self.assertEqual(load_key({"ANTHROPIC_API_KEY": "sk-env"}, path), "sk-env")

    def test_cost(self):
        self.assertAlmostEqual(cost("claude-opus-5-5", {"input_tokens": 1_000_000, "output_tokens": 100_000}), 6.0)
        self.assertAlmostEqual(cost("claude-haiku-5-5", {"input_tokens": 1_000_000}), 0.10)
        self.assertAlmostEqual(cost("something-new", {"output_tokens": 1_000_000}), 50.0)  # priced high

    def test_recent_life(self):
        log = Path(tempfile.mkdtemp()) / "lifelog.jsonl"
        rows = [{"time": 1796893986, "kind": "read", "data": {"title": "三國志演義"}},
                {"time": 1796893987, "kind": "mood", "data": {}},
                {"time": 1796893988, "kind": "made", "data": {"what": "Parallel", "ok": True}}]
        log.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\nnot json\n")
        text = recent_life(log)
        self.assertIn("read «三國志演義»", text)
        self.assertIn("wrote a program «Parallel» (ran)", text)
        self.assertNotIn("mood", text)


class PaceTest(unittest.TestCase):
    def test_pace_halves_the_gaps_but_not_letters(self):
        from aether.drives.component import apply_pace
        drives = mock.Mock(reading_every=3600.0, play_cooldown=7200.0, making_cooldown=14400.0,
                           quiz_every=10800.0, muse_every=10800.0, letter_every=86400.0)
        apply_pace(drives, 2)
        self.assertEqual((drives.reading_every, drives.play_cooldown, drives.making_cooldown, drives.quiz_every,
                          drives.muse_every), (1800.0, 3600.0, 7200.0, 5400.0, 5400.0))
        self.assertEqual(drives.letter_every, 86400.0)
        apply_pace(drives, 1)
        self.assertEqual(drives.reading_every, 1800.0)

    def test_paces_by_group_and_back_to_one_while_the_model_is_on_this_computer(self):
        """12-13: reading and quizzes 3, the senses 2, the VM users and musing 2; every group 1 on the Mac."""
        from types import SimpleNamespace
        from aether.config import settings
        from aether.drives.component import apply_paces
        gaps = dict(reading_every=3600.0, quiz_every=10800.0, look_every=10800.0, watch_every=21600.0,
                    experiment_every=36000.0, play_cooldown=7200.0, making_cooldown=14400.0, muse_every=10800.0,
                    desktop_every=14400.0, exam_every=86400.0, letter_every=86400.0, goal_cooldown=21600.0, incubate_every=600.0)
        drives = SimpleNamespace(**gaps)
        apply_paces(drives, {"light": 3, "senses": 2, "steady": 2})
        self.assertEqual((drives.reading_every, drives.quiz_every), (1200.0, 3600.0))
        self.assertEqual((drives.look_every, drives.watch_every, drives.experiment_every), (5400.0, 10800.0, 18000.0))
        self.assertEqual((drives.play_cooldown, drives.making_cooldown, drives.muse_every), (3600.0, 7200.0, 5400.0))
        self.assertEqual(drives.desktop_every, 7200.0)  # M39: with the VM users
        for fixed in ("exam_every", "letter_every", "goal_cooldown", "incubate_every"):
            self.assertEqual(getattr(drives, fixed), gaps[fixed])
        apply_paces(drives, settings.LOCAL_PACES)  # the G16 is away: from the same base, not from the paced gaps
        self.assertEqual((drives.reading_every, drives.look_every, drives.play_cooldown), (3600.0, 10800.0, 7200.0))
        self.assertEqual(drives.desktop_every, 14400.0)
        apply_paces(drives, settings.PACES)  # and back
        self.assertEqual(drives.reading_every, 3600.0 / settings.PACES["light"])
        self.assertFalse(hasattr(drives, "listen_every"))  # a gap the drives do not have is not made up

    def test_the_daemon_slows_down_when_the_model_moves_here(self):
        from types import SimpleNamespace
        from aether import daemon
        drives = SimpleNamespace(reading_every=3600.0, play_cooldown=7200.0)
        app = SimpleNamespace(drives=drives)
        with mock.patch.object(daemon.settings, "PACES", {"light": 3.0, "senses": 2.0, "steady": 2.0}):
            daemon._pace(app, "remote")
            self.assertEqual((drives.reading_every, drives.play_cooldown), (1200.0, 3600.0))
            daemon._pace(app, "local")
            self.assertEqual((drives.reading_every, drives.play_cooldown), (3600.0, 7200.0))
        daemon._pace(SimpleNamespace(drives=None), "local")  # no drives: nothing to do


class DaemonTest(unittest.TestCase):
    def daemon(self, asleep=False, held=None):
        from aether.daemon import Daemon
        drives = mock.Mock(asleep=lambda: asleep, held=held)
        d = Daemon(mock.Mock(drives=drives), path=Path(tempfile.mkdtemp()) / "a.sock")
        d.visitor = mock.Mock(quiet_after=1800)
        return d

    def test_never_while_the_user_may_be_waiting_or_aether_is_busy(self):
        with mock.patch("aether.components.lm.meter.METER.active", return_value=False), \
                mock.patch("aether.daemon.hosting_vm_running", return_value=False):
            d = self.daemon()
            self.assertIsNone(d.visitor_ready())
            d.last_user = __import__("time").time()
            self.assertEqual(d.visitor_ready(), "the user was here lately")
            self.assertEqual(self.daemon(asleep=True).visitor_ready(), "asleep")
            self.assertEqual(self.daemon(held="busy GPU").visitor_ready(), "stepped aside")
        with mock.patch("aether.components.lm.meter.METER.active", return_value=True):
            self.assertEqual(self.daemon().visitor_ready(), "busy")

    def test_the_user_coming_in_ends_a_visit(self):
        d = self.daemon()
        d.last_user = __import__("time").time()
        with mock.patch.object(d, "handle") as handle:
            self.assertIsNone(d.visit_as("Claude", "你好"))
            handle.assert_not_called()

    def test_a_late_answer_to_a_visitor_stays_out_of_the_inbox(self):
        import threading, time as t
        d = self.daemon()
        replies = []
        d.app.ui.say.return_value = mock.Mock(ok=True)
        d.app.ui.wait_reply.side_effect = lambda timeout: replies.pop(0) if replies else t.sleep(0.01)
        d.app.drives.notes = []
        threading.Thread(target=d._collect, daemon=True).start()
        self.assertIsNone(d.handle({"op": "visit", "visitor": "Claude", "text": "嗨", "timeout": 0.05})["reply"])
        replies.extend(["遲來給 Claude 的回答", "給使用者的回答"])
        for _ in range(100):
            if d.inbox:
                break
            t.sleep(0.02)
        d._stop.set()
        self.assertEqual([m["text"] for m in d.inbox], ["給使用者的回答"])

    def test_off_without_a_key(self):
        from aether.daemon import _visitor
        with mock.patch.object(visitor, "load_key", return_value=None):
            self.assertIsNone(_visitor(self.daemon()))


if __name__ == "__main__":
    unittest.main()
