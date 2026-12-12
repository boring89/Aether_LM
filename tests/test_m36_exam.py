import unittest

from aether.drives.exam import paper
from test_m30 import Base


class PaperTest(unittest.TestCase):
    def test_the_paper_is_the_same_every_time(self):
        first, again = paper(), paper()
        self.assertEqual(len(first), 15)
        self.assertEqual([p.question for p in first], [p.question for p in again])
        self.assertEqual({p.kind for p in first}, {"cipher", "logic", "number", "sequence", "sudoku"})


class ExamTest(Base):
    def test_it_sits_the_paper_a_few_questions_at_a_time_once_a_day(self):
        drives = self.drives
        drives.inner["last_action"]["exam"] = self.clock.t - 25 * 3600
        level = drives._play()["puzzle"]["level"]
        self.clock.t += 20 * 60
        self.assertTrue(drives.should_exam(20 * 60))
        self.assertIsNone(drives.sit_exam())
        self.assertIsNone(drives.sit_exam())
        mark = drives.sit_exam()
        self.assertEqual(mark["of"], 15)
        self.assertEqual(sum(mark["how"].values()), 15)
        self.assertEqual(set(mark["by_kind"]), {"cipher", "logic", "number", "sequence", "sudoku"})
        self.assertEqual(drives._play()["puzzle"]["level"], level)  # the exam does not move play's level
        self.assertEqual(drives._play()["puzzle"].get("solvers", {}), {})
        self.assertFalse(drives.should_exam(20 * 60))
        self.clock.t += 24 * 3600
        self.assertTrue(drives.should_exam(20 * 60))
        self.assertTrue(any(m.startswith("我做了每天同一份的考卷") for m in self.memories("我做了")))


if __name__ == "__main__":
    unittest.main()
