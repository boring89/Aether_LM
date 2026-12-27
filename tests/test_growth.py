"""12-27: a weekly growth summary, from the exam, kept programs, spaced review and goals."""

import unittest

from aether.drives import growth
from test_m30 import Base

DAY = 86400.0


class SummaryTest(unittest.TestCase):
    def test_it_compares_this_week_with_the_week_before(self):
        now = 100 * DAY
        exams = [{"time": now - d * DAY, "right": r, "of": 15, "how": {"kept": k}}
                 for d, r, k in ((1, 9, 2), (2, 7, 0), (9, 5, 0), (10, 6, 0))]
        inner = {"play": {"puzzle": {"solvers": {"number": [{"won": 4, "lost": 1}], "sudoku": {"won": 1, "lost": 2}}}},
                 "quiz": {"review_stats": {"asked": 5, "right": 3, "by_step": {"0": [1, 2], "1": [2, 3]}},
                          "learned": 1, "reviews": [{}, {}]},
                 "goals": [{"created": now - DAY, "builds_on": 3, "status": "reached"}, {"created": now - 2 * DAY}]}
        s = growth.summary(inner, now, exams)
        self.assertEqual((s["exam_week"], s["exam_week_before"], s["exam_kept_uses"]), (8.0, 5.5, 1.0))
        self.assertEqual(s["solvers"], {"number": ["4-1"], "sudoku": ["1-2"]})
        self.assertEqual(s["still_known"], "2/3")  # step 0 is a retry of a wrong one: not counted
        self.assertEqual((s["goals_4w"], s["goals_built_on"], s["goals_reached_4w"]), (2, 1, 1))
        self.assertIn("exam mean this week 8/15 (week before 5.5)", growth.line(s))
        self.assertIn("上週 5.5", growth.words(s))

    def test_an_empty_mind_still_has_a_line(self):
        s = growth.summary({}, 0.0)
        self.assertIn("solvers none", growth.line(s))


class WeeklyTest(Base):
    def test_once_a_week_after_the_exam_she_is_told_how_she_grew(self):
        drives = self.drives
        drives.inner["last_action"]["exam"] = self.clock.t - 25 * 3600
        drives.inner["growth_at"] = self.clock.t - 8 * DAY
        while drives.sit_exam() is None:
            pass
        self.assertIsNotNone(self.app.identity.log.last("grew"))
        self.assertTrue(any(m.startswith("我回頭看這一週有沒有進步") for m in self.memories("我回頭看")))
        drives.inner["last_action"]["exam"] = self.clock.t - 25 * 3600
        self.clock.t += DAY
        while drives.sit_exam() is None:
            pass
        self.assertEqual(len(drives.inner["growth"]), 1)  # a day later: not again


if __name__ == "__main__":
    unittest.main()
