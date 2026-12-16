"""Two lanes for the drives (12-13): a background activity runs while the foreground one waits for the model."""

import threading
import unittest

from aether.drives import Drives
from aether.drives.lanes import BACKGROUND, BACKGROUND_THREAD, LaneLock, LockedModel, ReleasingTicket


class LaneLockTest(unittest.TestCase):
    def test_hold_is_reentrant_and_released_frees_it_for_others(self):
        lane = LaneLock()
        taken = threading.Event()

        def other():
            with lane.hold():
                taken.set()

        with lane.hold():
            with lane.hold():
                self.assertTrue(lane.held())
            self.assertTrue(lane.held())
            thread = threading.Thread(target=other)
            thread.start()
            self.assertFalse(taken.wait(0.2))  # held: the other thread waits
            with lane.released():
                self.assertFalse(lane.held())
                self.assertTrue(taken.wait(2))  # given up: the other thread gets in
            thread.join(2)
            self.assertTrue(lane.held())  # and it is ours again after
        self.assertFalse(lane.held())

    def test_hold_with_a_timeout_goes_on_without_the_lock(self):
        lane = LaneLock()
        lane._lock.acquire()  # another lane, stuck
        try:
            with lane.hold(timeout=0.1):
                self.assertFalse(lane.held())
        finally:
            lane._lock.release()
        with lane.hold(timeout=0.1):
            self.assertTrue(lane.held())

    def test_released_without_holding_is_a_no_op(self):
        lane = LaneLock()
        with lane.released():
            self.assertFalse(lane.held())
        with lane.hold():
            pass

    def test_released_restores_the_depth(self):
        lane = LaneLock()
        with lane.hold(), lane.hold():
            with lane.released():
                pass
            self.assertTrue(lane.held())
        self.assertFalse(lane.held())
        self.assertTrue(lane._lock.acquire(blocking=False))  # fully let go
        lane._lock.release()


class Wrappers(unittest.TestCase):
    def test_the_model_and_tickets_give_the_lane_up_while_they_wait(self):
        lane = LaneLock()
        seen = []

        class Model:
            url = "http://model"

            def chat(self, messages, tools=None):
                seen.append(("chat", lane.held()))
                return "reply"

            def describe(self, image):
                seen.append(("describe", lane.held()))
                return "a cat"

        class Ticket:
            ok = True

            def wait(self, timeout=None):
                seen.append(("wait", lane.held()))
                return "result"

        model, ticket = LockedModel(Model(), lane), ReleasingTicket(Ticket(), lane)
        with lane.hold():
            self.assertEqual(model.chat([]), "reply")
            self.assertEqual(model.describe("x"), "a cat")
            self.assertEqual(ticket.wait(5), "result")
            self.assertTrue(lane.held())
        self.assertEqual(model.url, "http://model")
        self.assertTrue(ticket.ok)
        self.assertEqual(seen, [("chat", False), ("describe", False), ("wait", False)])


class AliveThread:
    def is_alive(self):
        return True


def drives_with(activities, lanes=True):
    drives = Drives(clock=lambda: 1_000_000.0)
    if lanes:
        drives.enable_lanes()
        drives.__dict__["_lane_thread"] = AliveThread()  # as if on_start had started the lane
    drives.activities = lambda: activities
    drives.should_sleep = lambda away: False
    drives.pursue = lambda: []
    return drives


class DrivesLanesTest(unittest.TestCase):
    def test_the_foreground_leaves_the_background_activities_to_the_other_lane(self):
        done = []
        acts = [("play", lambda a: True, lambda: done.append("play") or True),
                ("reading", lambda a: True, lambda: done.append("reading") or True)]
        drives = drives_with(acts)
        drives.update()
        self.assertEqual(drives.regulate(), ["reading"])
        self.assertEqual(drives.background_step(), "play")
        self.assertEqual(done, ["reading", "play"])

    def test_the_foreground_does_them_itself_when_the_lane_is_paused_or_gone(self):
        done = []
        acts = [("play", lambda a: True, lambda: done.append("play") or True),
                ("reading", lambda a: True, lambda: done.append("reading") or True)]
        drives = drives_with(acts)
        drives.update()
        drives.background_paused = "the model is on this computer"
        self.assertEqual(drives.regulate(), ["play"])
        drives.background_paused = None
        drives.__dict__["_lane_thread"] = None  # the thread died
        self.assertEqual(drives.regulate(), ["play"])
        self.assertEqual(done, ["play", "play"])

    def test_a_failed_activity_or_save_does_not_end_the_lane(self):
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("broken")
        drives = drives_with([("play", lambda a: True, boom)])
        drives.tick_interval = 0.02
        stop = threading.Event()
        thread = threading.Thread(target=drives._background, args=(stop,))
        thread.start()
        try:
            for _ in range(100):
                if len(calls) >= 3:
                    break
                threading.Event().wait(0.02)
        finally:
            stop.set()
            thread.join(2)
        self.assertGreaterEqual(len(calls), 3)

    def test_a_restart_keeps_one_lane(self):
        drives = drives_with([("play", lambda a: False, lambda: True)])
        drives.__dict__.pop("_lane_thread")
        drives.tick_interval = 0.05
        drives.on_start()
        first = drives.__dict__["_lane_thread"]
        with drives._lane.hold():  # 12-16: the restart happens before the old lane looks again (it looks only
            drives.on_stop()       # with this lock held), as when the supervisor restarts the component at once
            drives.on_start()  # it carries on, no second one
        self.assertIs(drives.__dict__["_lane_thread"], first)
        self.assertEqual(sum(t.name == BACKGROUND_THREAD for t in threading.enumerate()), 1)
        drives.on_stop()
        first.join(2)
        self.assertFalse(first.is_alive())
        drives.on_start()  # after it ended: a new one
        self.assertIsNot(drives.__dict__["_lane_thread"], first)
        drives.on_stop()
        drives.__dict__["_lane_thread"].join(2)

    def test_without_lanes_the_first_due_activity_wins_as_before(self):
        done = []
        acts = [("play", lambda a: True, lambda: done.append("play") or True),
                ("reading", lambda a: True, lambda: done.append("reading") or True)]
        drives = drives_with(acts, lanes=False)
        drives.update()
        self.assertEqual(drives.regulate(), ["play"])
        self.assertEqual(done, ["play"])
        self.assertIs(drives.model, None)

    def test_the_first_due_activity_is_chosen_even_if_it_does_nothing(self):
        acts = [("reading", lambda a: True, lambda: False), ("quiz", lambda a: True, lambda: True)]
        drives = drives_with(acts)
        drives.update()
        self.assertEqual(drives.regulate(), [])

    def test_the_background_lane_waits_when_held_asleep_or_paused(self):
        acts = [("play", lambda a: True, lambda: True)]
        drives = drives_with(acts)
        drives.held = "the user's GPU"
        self.assertIsNone(drives.background_step())
        drives.held = None
        drives.background_paused = "the model is on this computer"
        self.assertIsNone(drives.background_step())
        drives.background_paused = None
        drives.inner["asleep"] = {"since": 0}
        self.assertIsNone(drives.background_step())
        drives.inner["asleep"] = False
        self.assertEqual(drives.background_step(), "play")

    def test_every_activity_is_in_one_lane_and_the_background_ones_exist(self):
        names = [what for what, _, _ in Drives(clock=lambda: 0.0).activities()]
        for what in BACKGROUND:
            self.assertIn(what, names)
        self.assertIn("reading", names)
        self.assertIn("desktop", BACKGROUND)  # M39: it uses the VM, as play does
        self.assertNotIn("reading", BACKGROUND)
        self.assertNotIn("quiz", BACKGROUND)

    def test_both_lanes_run_at_once_while_the_model_thinks(self):
        """The foreground waits in a model call; meanwhile the background lane plays and finishes."""
        drives = Drives(clock=lambda: 1_000_000.0)
        drives.enable_lanes()
        in_call, release = threading.Event(), threading.Event()

        class Model:
            def chat(self, messages, tools=None):
                in_call.set()
                assert release.wait(5)
                return "done"

        drives.model = Model()
        played = threading.Event()
        acts = [("reading", lambda a: True, lambda: drives.model.chat([]) == "done"),
                ("play", lambda a: True, lambda: played.set() or True)]
        drives.activities = lambda: acts
        drives.should_sleep = lambda away: False
        drives.pursue = lambda: []
        drives.tick_interval = 0.05

        foreground = threading.Thread(target=drives.tick)
        foreground.start()
        self.assertTrue(in_call.wait(2))
        stop = threading.Event()
        background = threading.Thread(target=drives._background, args=(stop,))
        background.start()
        try:
            self.assertTrue(played.wait(2), "the background lane should play while the foreground reads")
        finally:
            release.set()
            stop.set()
            foreground.join(5)
            background.join(5)
        self.assertFalse(foreground.is_alive())
        self.assertFalse(background.is_alive())

    def test_start_runs_the_background_lane_and_stop_ends_it(self):
        drives = drives_with([("play", lambda a: False, lambda: True)])
        drives.__dict__.pop("_lane_thread")
        drives.tick_interval = 0.05
        drives.on_start()
        names = [t.name for t in threading.enumerate()]
        self.assertIn(BACKGROUND_THREAD, names)
        thread = next(t for t in threading.enumerate() if t.name == BACKGROUND_THREAD)
        drives.on_stop()
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_the_component_thread_holds_the_lane_in_its_handlers(self):
        drives = drives_with([])
        seen = []
        original = drives._on_request
        drives._on_request = lambda name, params: seen.append(drives._lane.held()) or original(name, params)
        drives.on_request("Drives.Status", None)
        self.assertEqual(seen, [True])
        self.assertFalse(drives._lane.held())



class MapQueueTest(unittest.TestCase):
    def test_what_the_other_lane_adds_while_the_map_step_waits_is_kept(self):
        """12-13 review: the sleep's map step took a batch, waited for the model, then cut as many from the front:
        with the queue at its cap, a new entry pushed one of the batch out and the cut dropped an unmapped one."""
        drives = Drives(clock=lambda: 1_000_000.0)
        drives.map_queue, drives.map_batch = 3, 2
        drives._can = lambda name: True

        class Done:
            ok, value = False, {}

            def wait(self, timeout=None):
                return self

        drives.request = lambda name, params=None: Done()
        for title in ("a", "b", "c"):
            drives.inner["to_map"].append({"time": 0, "kind": "read", "title": title, "text": title})

        class Model:
            def chat(self, messages, tools=None):  # meanwhile the other lane meets something new
                drives.inner["to_map"] = (drives.inner["to_map"] + [
                    {"time": 1, "kind": "look", "title": "d", "text": "d"}])[-drives.map_queue:]
                return type("Reply", (), {"content": ""})()

        drives.model = Model()
        drives.map_step()
        self.assertEqual([e["title"] for e in drives.inner["to_map"]], ["c", "d"])


if __name__ == "__main__":
    unittest.main()
