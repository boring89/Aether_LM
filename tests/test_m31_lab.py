"""M31: a small physics lab. Experiments chosen in plain text, run in a deterministic world, compared."""

from __future__ import annotations

import math
import re
import time
import unittest

from aether.lab import KINDS, compare, drawing, menu, parse, run

COMMAND = re.compile(r"^@(bg|rect|circle|ellipse|ring|line|poly|text) ")


class ParseTest(unittest.TestCase):
    def test_experiment_line(self):
        kind, params, problems = parse("EXPERIMENT: bounce height=2 e=0.7")
        self.assertEqual((kind, params, problems), ("bounce", {"height": 2.0, "e": 0.7}, []))

    def test_units_and_separators_are_forgiven(self):
        kind, params, problems = parse("kind: throw; speed 10 m/s; angle 45°; height: 1.5 m")
        self.assertEqual(kind, "throw")
        self.assertEqual(params, {"speed": 10.0, "angle": 45.0, "height": 1.5})
        self.assertEqual(problems, [])

    def test_aliases_and_one_per_line(self):
        kind, params, _ = parse("EXPERIMENT: slope\nangle: 20 deg\nstatic friction: 0.5\nkinetic friction 0.3\n"
                                "length = 3 m\nPREDICTION: it will not slide, angle 99")
        self.assertEqual(kind, "slope")
        self.assertEqual(params, {"angle": 20.0, "mu_s": 0.5, "mu_k": 0.3, "length": 3.0})
        kind, params, _ = parse("spring k=50 N/m m=2 kg damping 0.5 stretch 0.2 m")
        self.assertEqual(params, {"k": 50.0, "mass": 2.0, "damping": 0.5, "stretch": 0.2})
        kind, params, _ = parse("A pendulum: L=2 m, start angle is 60 degrees, g = 3.71")
        self.assertEqual((kind, params), ("pendulum", {"length": 2.0, "angle": 60.0, "gravity": 3.71}))
        kind, params, _ = parse("collide m1=1 kg m2=3 kg v1=4 m/s v2=-1 restitution 0.5")
        self.assertEqual(params, {"m1": 1.0, "m2": 3.0, "v1": 4.0, "v2": -1.0, "e": 0.5})

    def test_unknown_parameters_are_reported_not_fatal(self):
        kind, params, problems = parse("EXPERIMENT: spring k=20 colour=3")
        self.assertEqual((kind, params), ("spring", {"k": 20.0}))
        self.assertEqual(len(problems), 1)
        self.assertIn("colour", problems[0])

    def test_no_kind(self):
        kind, params, problems = parse("let us see what happens with x=3")
        self.assertIsNone(kind)
        self.assertTrue(problems)


class PhysicsTest(unittest.TestCase):
    def test_throw_matches_closed_form_without_drag(self):
        for v, deg, g in ((10, 45, 9.81), (20, 30, 9.81), (7, 60, 1.62)):
            m = run("throw", {"speed": v, "angle": deg, "gravity": g})["measured"]
            a = math.radians(deg)
            self.assertAlmostEqual(m["range"], v * v * math.sin(2 * a) / g, delta=0.01 * m["range"])
            self.assertAlmostEqual(m["flight_time"], 2 * v * math.sin(a) / g, delta=0.01 * m["flight_time"])
            self.assertAlmostEqual(m["max_height"], (v * math.sin(a)) ** 2 / (2 * g), delta=0.01 * m["max_height"])
            self.assertAlmostEqual(m["landing_speed"], v, delta=0.01 * v)

    def test_throw_from_a_height_and_drag_shortens(self):
        m = run("throw", {"height": 5, "speed": 10, "angle": 0})["measured"]
        t = math.sqrt(2 * 5 / 9.81)
        self.assertAlmostEqual(m["flight_time"], t, delta=0.01 * t)
        self.assertAlmostEqual(m["range"], 10 * t, delta=0.01 * 10 * t)
        free = run("throw", {"speed": 20, "angle": 45})["measured"]["range"]
        dragged = run("throw", {"speed": 20, "angle": 45, "drag": 0.05})["measured"]["range"]
        self.assertLess(dragged, 0.8 * free)

    def test_bounce_heights(self):
        h, e = 2.0, 0.7
        m = run("bounce", {"height": h, "e": e})["measured"]
        for n, got in enumerate(m["bounce_heights"][:5], start=1):
            self.assertAlmostEqual(got, h * e ** (2 * n), delta=0.001 * h)
        self.assertEqual(m["bounces"], sum(1 for n in range(1, 50) if h * e ** (2 * n) > 0.01))
        t0 = math.sqrt(2 * h / 9.81)
        self.assertAlmostEqual(m["rest_time"], t0 * (1 + 2 * e / (1 - e)), delta=0.01 * m["rest_time"])
        dead = run("bounce", {"height": 1, "e": 0})["measured"]
        self.assertEqual((dead["bounces"], dead["first_bounce"]), (0, 0.0))
        forever = run("bounce", {"height": 1, "e": 1})
        self.assertIsNone(forever["measured"]["rest_time"])
        self.assertTrue(forever["notes"])

    def test_pendulum_period(self):
        for length in (0.5, 1.0, 4.0):
            m = run("pendulum", {"length": length, "angle": 5})["measured"]
            t0 = 2 * math.pi * math.sqrt(length / 9.81)
            self.assertAlmostEqual(m["period"], t0, delta=0.01 * t0)
            self.assertAlmostEqual(m["decay"], 1.0, delta=0.001)
        big = run("pendulum", {"length": 1, "angle": 90})["measured"]["period"]
        t0 = 2 * math.pi * math.sqrt(1 / 9.81)
        self.assertGreater(big, 1.1 * t0)  # exact: 1.180 × t0
        self.assertAlmostEqual(big / t0, 1.18034, delta=0.005)

    def test_pendulum_damping_decays(self):
        m = run("pendulum", {"length": 1, "angle": 20, "damping": 0.2})["measured"]
        self.assertLess(m["decay"], 0.9)
        self.assertLess(m["amplitude_after_5"], 20 * m["decay"] ** 4)
        self.assertEqual(m["amplitudes"], sorted(m["amplitudes"], reverse=True))

    def test_spring_period_and_decay(self):
        for k, mass in ((10, 1), (400, 0.5), (5000, 0.02)):
            m = run("spring", {"k": k, "mass": mass, "stretch": 0.1})["measured"]
            t0 = 2 * math.pi * math.sqrt(mass / k)
            self.assertAlmostEqual(m["period"], t0, delta=0.01 * t0)
        c, k, mass = 0.4, 10, 1
        m = run("spring", {"k": k, "mass": mass, "damping": c, "stretch": 0.2})["measured"]
        wd = math.sqrt(k / mass - (c / (2 * mass)) ** 2)
        self.assertAlmostEqual(m["period"], 2 * math.pi / wd, delta=0.01 * m["period"])
        self.assertAlmostEqual(m["decay"], math.exp(-c / (2 * mass) * 2 * math.pi / wd), delta=0.01)
        over = run("spring", {"k": 1, "mass": 1, "damping": 50, "stretch": 0.2})
        self.assertIsNone(over["measured"]["period"])

    def test_slope(self):
        held = run("slope", {"angle": 20, "mu_s": 0.5, "mu_k": 0.3})["measured"]  # tan 20° = 0.36 < 0.5
        self.assertFalse(held["slides"])
        self.assertEqual(held["speed"], 0.0)
        p = {"angle": 40, "mu_s": 0.5, "mu_k": 0.3, "length": 3}
        m = run("slope", p)["measured"]
        th = math.radians(40)
        a = 9.81 * (math.sin(th) - 0.3 * math.cos(th))
        self.assertTrue(m["slides"])
        self.assertAlmostEqual(m["acceleration"], a, delta=0.001 * a)
        self.assertAlmostEqual(m["time"], math.sqrt(2 * 3 / a), delta=0.01 * m["time"])
        self.assertAlmostEqual(m["speed"], math.sqrt(2 * a * 3), delta=0.01 * m["speed"])

    def test_collide(self):
        m = run("collide", {"m1": 2, "m2": 3, "v1": 5, "v2": -1, "e": 1})["measured"]
        self.assertAlmostEqual(m["momentum_after"], m["momentum_before"], places=3)
        self.assertAlmostEqual(m["energy_after"], m["energy_before"], places=2)
        self.assertAlmostEqual(m["energy_lost"], 0.0, places=3)
        same = run("collide", {"m1": 1, "m2": 1, "v1": 3, "v2": 0, "e": 1})["measured"]
        self.assertEqual((same["v1_after"], same["v2_after"]), (0.0, 3.0))
        stuck = run("collide", {"m1": 1, "m2": 1, "v1": 4, "v2": 0, "e": 0})["measured"]
        self.assertEqual((stuck["v1_after"], stuck["v2_after"], stuck["energy_lost"]), (2.0, 2.0, 4.0))
        apart = run("collide", {"v1": -1, "v2": 1})
        self.assertFalse(apart["measured"]["collided"])
        self.assertTrue(apart["notes"])


class RunTest(unittest.TestCase):
    def test_every_kind_runs_fast_with_defaults_and_extremes(self):
        for kind, spec in KINDS.items():
            for pick in ("default", "low", "high"):
                params = {n: getattr(p, pick) for n, p in spec["params"].items()}
                start = time.perf_counter()
                result = run(kind, params)
                took = time.perf_counter() - start
                self.assertLess(took, 0.5, f"{kind} {pick} took {took:.2f}s")
                self.assertEqual(set(result["measured"]) >= set(spec["measures"]), True, kind)
                self.assertLessEqual(len(result["trace"]), 41)
                self.assertTrue(result["trace"])
                for row in result["trace"]:
                    self.assertEqual(len(row), len(result["trace_axes"]))
                self.assertLessEqual(result["sim_time"], 60.0 + 1e-6)

    def test_deterministic(self):
        self.assertEqual(run("pendulum", {"angle": 70, "damping": 0.1}), run("pendulum", {"angle": 70, "damping": 0.1}))

    def test_clamping_is_reported(self):
        result = run("throw", {"angle": 120, "speed": -3, "gravity": 0})
        self.assertEqual(result["params"]["angle"], 89.0)
        self.assertEqual(result["params"]["speed"], 0.0)
        self.assertEqual(result["params"]["gravity"], 0.1)
        self.assertTrue(any("clamped angle" in n and "89" in n for n in result["notes"]))
        self.assertEqual(sum("clamped" in n for n in result["notes"]), 3)
        slope = run("slope", {"mu_s": 0.2, "mu_k": 0.6})
        self.assertEqual(slope["params"]["mu_k"], 0.2)
        self.assertTrue(any("mu_k" in n for n in slope["notes"]))
        odd = run("spring", {"k": "stiff", "bogus": 1})
        self.assertEqual(odd["params"]["k"], 10.0)
        self.assertEqual(len(odd["notes"]), 2)

    def test_unknown_kind(self):
        result = run("teleport", {})
        self.assertTrue(result.get("error"))
        self.assertIn("throw", result["notes"][0])

    def test_menu_lists_everything(self):
        text = menu()
        self.assertEqual(len(text.splitlines()), len(KINDS))
        for kind, spec in KINDS.items():
            self.assertIn(kind, text)
            for name in list(spec["params"]) + list(spec["measures"]):
                self.assertIn(name, text)
        self.assertIn("[-89..89]", text)


class CompareTest(unittest.TestCase):
    def test_named_quantities(self):
        result = run("throw", {"speed": 10, "angle": 45})
        c = compare("PREDICTION: range 10.2 m, max height: about 2.5 m, it lands after 1.4 s", result)
        got = {i["quantity"]: i for i in c["items"]}
        self.assertAlmostEqual(got["range"]["predicted"], 10.2)
        self.assertLess(got["range"]["error"], 0.01)
        self.assertAlmostEqual(got["max_height"]["predicted"], 2.5)
        self.assertAlmostEqual(got["flight_time"]["predicted"], 1.4)  # by its unit: the only time
        self.assertEqual(c["unmatched"], ["landing_speed"])
        self.assertIn("range", c["summary"])

    def test_booleans_and_negatives(self):
        held = run("slope", {"angle": 20, "mu_s": 0.5})
        c = compare("It will not slide.", held)
        self.assertEqual(c["items"][0]["quantity"], "slides")
        self.assertTrue(c["items"][0]["right"])
        c = compare("it will slide down", held)
        self.assertFalse(c["items"][0]["right"])
        hit = run("collide", {"m1": 1, "m2": 1, "v1": 3, "v2": 0})
        c = compare("v1 after = 0 m/s, v2_after = 3 m/s, momentum after 3, energy lost 0 J", hit)
        got = {i["quantity"]: i for i in c["items"]}
        self.assertEqual(got["v1_after"]["error"], 0.0)
        self.assertEqual(got["v2_after"]["error"], 0.0)
        self.assertEqual(got["momentum_after"]["predicted"], 3.0)
        c = compare("v1' -1.5", run("collide", {"m1": 1, "m2": 3, "v1": 3}))
        self.assertEqual(c["items"][0]["predicted"], -1.5)
        self.assertAlmostEqual(c["items"][0]["error"], 0.0)

    def test_period_and_nothing_recognised(self):
        result = run("pendulum", {"length": 1, "angle": 5})
        c = compare("period: 2.0 s", result)
        self.assertEqual(c["items"][0]["quantity"], "period")
        self.assertAlmostEqual(c["items"][0]["error"], abs(2.0 - result["measured"]["period"]) / result["measured"]["period"],
                               places=3)
        empty = compare("something interesting will happen", result)
        self.assertEqual(empty["items"], [])
        self.assertEqual(empty["unmatched"], list(KINDS["pendulum"]["measures"]))
        self.assertIsNone(empty["mean_error"])

    def test_chinese_prediction(self):
        result = run("bounce", {"height": 2, "e": 0.7})
        c = compare("預測：第一次反彈 1.0 公尺，彈跳次數 7", result)
        got = {i["quantity"]: i for i in c["items"]}
        self.assertAlmostEqual(got["first_bounce"]["predicted"], 1.0)
        self.assertEqual(got["bounces"]["error"], 0.0)


class DrawingTest(unittest.TestCase):
    def test_every_kind_draws_valid_commands(self):
        cases = {"throw": {"height": 3, "speed": 12, "angle": 35}, "bounce": {"height": 2, "e": 0.6},
                 "pendulum": {"length": 1.5, "angle": 120, "damping": 0.1}, "slope": {"angle": 40, "mu_s": 0.3},
                 "collide": {"m1": 1, "m2": 4, "v1": 3, "v2": -1, "e": 0.8},
                 "spring": {"k": 20, "mass": 1, "damping": 0.3, "stretch": 0.3}}
        for kind, params in cases.items():
            for p in (params, {}):
                result = run(kind, p)
                text = drawing(kind, p, result)
                lines = text.splitlines()
                self.assertTrue(lines[0].startswith("@bg #"), kind)
                self.assertLessEqual(sum(line.startswith("@text") for line in lines), 1)
                self.assertGreaterEqual(len(lines), 6, kind)
                self.assertLess(len(lines), 200, kind)
                for line in lines:
                    self.assertRegex(line, COMMAND)
                    parts = line.split()
                    if parts[0] != "@text":
                        self.assertRegex(parts[-1], r"^#[0-9a-f]{6}$", line)
                        for n in parts[1:-1]:
                            self.assertTrue(-50 <= int(n) <= 650, line)

    def test_throw_path_spans_the_canvas(self):
        result = run("throw", {"speed": 10, "angle": 45})
        circles = [tuple(map(int, l.split()[1:3])) for l in drawing("throw", {}, result).splitlines()
                   if l.startswith("@circle")]
        xs = [c[0] for c in circles]
        self.assertGreater(max(xs) - min(xs), 400)
        self.assertTrue(all(0 <= y <= 340 for _, y in circles))


class ExampleTest(unittest.TestCase):
    def test_parse_run_compare(self):
        text = "EXPERIMENT: bounce height=2 m e=0.5\nPREDICTION: first bounce 0.5 m, second bounce 0.12 m, bounces 3"
        kind, params, problems = parse(text)
        result = run(kind, params)
        c = compare(text, result)  # the whole answer: the experiment line's numbers are not predictions
        got = {i["quantity"]: i["error"] for i in c["items"]}
        self.assertEqual(got["first_bounce"], 0.0)
        self.assertLess(got["second_bounce"], 0.05)
        self.assertEqual(c["unmatched"], ["rest_time"])


if __name__ == "__main__":
    unittest.main()
