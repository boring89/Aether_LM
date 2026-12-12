import unittest

from aether.sight.component import tidy_drawing


class TidyDrawingTest(unittest.TestCase):
    def test_what_a_model_writes_is_mended(self):
        text = """TITLE: 暮色
```
@bg #1a1a2e
- @circle 300, 200, 50, #fff
1. @rect 0 300 600 100 white
@ellipse\t100 100 40 20 #FFD70080
@line (10, 10) (50, 50) 3 0x336699
@text 20 30 16 #ffffff 黃昏
```"""
        commands, drawn = tidy_drawing(text)
        self.assertEqual(commands.splitlines(), [
            "@bg #1a1a2e", "@circle 300 200 50 #ffffff", "@rect 0 300 600 100 #ffffff",
            "@ellipse 100 100 40 20 #ffd700", "@line 10 10 50 50 3 #336699", "@text 20 30 16 #ffffff 黃昏"])
        self.assertEqual(drawn, 5)

    def test_unreadable_lines_are_dropped_and_a_background_alone_draws_nothing(self):
        commands, drawn = tidy_drawing("@bg #000000\n@circle 300 200 #ff0000\n@rect a b c d #ffffff\n@star 1 2 3 #fff")
        self.assertEqual(commands, "@bg #000000")
        self.assertEqual(drawn, 0)


if __name__ == "__main__":
    unittest.main()
