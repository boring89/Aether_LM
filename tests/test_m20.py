"""M20 Persistent digital entity: no single model is required."""

import unittest

from aether.components.lm import FallbackModel, ModelError, ModelReply


class Backend:
    def __init__(self, name, up=True):
        self.name, self.up, self.calls = name, up, 0

    def chat(self, messages, tools=None):
        self.calls += 1
        if not self.up:
            raise ModelError(f"{self.name} is down")
        return ModelReply(f"from {self.name}")


class FallbackTest(unittest.TestCase):

    def test_falls_back_rests_the_failed_and_returns(self):
        now = [0.0]
        big, small = Backend("big", up=False), Backend("small")
        model = FallbackModel([big, small], names=["big", "small"], cooldown=10, clock=lambda: now[0])
        self.assertEqual(model.chat([]).content, "from small")
        self.assertEqual(model.current, "small")
        model.chat([])
        self.assertEqual(big.calls, 1)  # resting: not asked again at once
        big.up = True
        now[0] = 11
        self.assertEqual(model.chat([]).content, "from big")  # back after the cool-off
        self.assertEqual(model.switches, 1)

    def test_all_down_raises_for_deferral(self):
        model = FallbackModel([Backend("a", False), Backend("b", False)], names=["a", "b"])
        with self.assertRaises(ModelError) as caught:
            model.chat([])
        self.assertIn("a is down", str(caught.exception))
        self.assertEqual([s["up"] for s in model.status()], [False, False])


if __name__ == "__main__":
    unittest.main()
