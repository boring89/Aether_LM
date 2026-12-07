"""The first milestone loop from spec §91, end to end."""

import unittest

from aether.core import ComponentError, CoreError, LifecycleState, Status
from aether.examples.m1 import POSITION, RESET, TARGET, build

from helpers import wait_until


class MilestoneOneTest(unittest.TestCase):

    def test_full_loop(self):
        core, arm, planner = build(goal=90.0)

        with core:
            self.assertTrue(planner.reached.wait(3.0))
            self.assertEqual(planner.set_ticket.wait(1.0).status, Status.ACCEPTED)
            self.assertEqual(arm.position, 90.0)
            self.assertEqual(planner.get(POSITION).value.value, 90.0)
            self.assertEqual(planner.observed[0], 0.0)

            self.assertEqual(planner.request(RESET).result.code, CoreError.NO_PERMISSION)

            arm.temperature = 99.0
            refused = planner.set(TARGET, 10.0).wait(1.0)
            self.assertEqual((refused.code, refused.source), (ComponentError.OVERHEAT, "Arm"))

            core.pause("Arm")
            self.assertEqual(arm.state, LifecycleState.PAUSED)
            core.resume("Arm")

            health = core.check_health()
            self.assertTrue(health["Arm"].healthy and health["Planner"].healthy)

        self.assertTrue(wait_until(lambda: all(c.state is LifecycleState.STOPPED for c in core.components.all())))


if __name__ == "__main__":
    unittest.main()
