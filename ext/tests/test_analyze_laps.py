"""Tests for the laps analyze_activity reads from Garmin's splits: the split into work and easy laps, and the caps.
Stdlib only:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_analyze_laps.py -v
"""

import math
import random
import time
import unittest

import analyze_activity as aa
import analyze_fit

import test_analyze_activity as analyze
import test_analyze_support as support


def by_the_definition(values):
    """The split before 1.4.5: both groups summed again at every cut (quadratic)."""
    xs = sorted(values)
    best, cut = -1.0, None
    for i in range(1, len(xs)):
        lo, hi = xs[:i], xs[i:]
        score = len(lo) * len(hi) * (math.fsum(hi) / len(hi) - math.fsum(lo) / len(lo)) ** 2
        if score > best and xs[i] > xs[i - 1]:
            best, cut = score, (xs[i - 1] + xs[i]) / 2.0
    return cut


class Split(unittest.TestCase):
    def test_the_cut_is_the_one_the_definition_gives(self):
        rng = random.Random(145)
        kinds = (
            lambda: rng.uniform(0.5, 9.0),
            lambda: rng.randint(80, 400),
            lambda: rng.choice([3.1, 3.1, 4.4, 0.1]),
            lambda: rng.uniform(0, 1) * 10 ** rng.randint(-6, 9),
        )
        for _ in range(600):
            kind = rng.choice(kinds)
            values = [kind() for _ in range(rng.randint(0, 40))]
            self.assertEqual(aa.reps._otsu_split(values), by_the_definition(values), values)

    def test_many_laps_take_linear_time(self):
        # the old split took 9 s for these; the bound is loose on purpose (a busy runner)
        laps = [{"n": i, "seconds": 60.0, "speed": 2.0 + (i % 977) / 500.0} for i in range(20_000)]
        started = time.perf_counter()
        aa.work_laps(laps, "speed")
        self.assertLess(time.perf_counter() - started, 3.0)


class Steady(unittest.TestCase):
    """Review 1.4.5 (A2): a steady run's auto-laps are one set of nearly every lap, and the served texts say how to read it."""

    def test_a_steady_run_is_one_set_and_the_description_says_so(self):
        out, _ = analyze.run("run_steady")
        self.assertFalse(out["workout"]["linked"])
        self.assertEqual(len(out["sets"]), 1)
        tools = []

        class App:
            def tool(self):
                return lambda fn: tools.append(fn) or fn

        aa.register_tools(App(), lambda: None)
        words = "call them laps, most likely a steady session, and not intervals unless the athlete says they were"
        self.assertIn(words, " ".join(tools[0].__doc__.split()))


class Caps(unittest.TestCase):
    def test_the_caps_are_the_file_readers(self):
        self.assertEqual((aa.rules.LAPS_MAX, aa.rules.LENGTHS_MAX), (analyze_fit.MAX_LAPS, analyze_fit.MAX_LENGTHS))

    def test_laps_past_the_cap_are_left_out_and_the_answer_says_so(self):
        data = support.fixture("run_intervals")
        laps = data["responses"]["get_activity_splits"]["lapDTOs"]
        data["responses"]["get_activity_splits"]["lapDTOs"] = (laps * 1001)[:1200]
        with self.assertLogs("garmin_ext.analyze", "WARNING"):
            out, _ = analyze.run("run_intervals", client=support.FakeClient(data))
        self.assertEqual(out["activity"]["laps"], 1000)
        self.assertIn({"field": "laps", "reason": "only the first 1000 of 1200 laps were read"}, out["missing"])

    def test_lengths_past_the_cap_are_left_out_over_all_laps(self):
        lap = {"distance": 50.0, "duration": 60.0, "lengthDTOs": [{"distance": 25.0, "duration": 30.0}] * 3000}
        laps = aa.laps_from_splits({"lapDTOs": [lap, lap, lap]})
        self.assertEqual([len(x["lengths"]) for x in laps], [3000, 2000, 0])
        self.assertEqual(
            aa.lap_gaps({"lapDTOs": [lap, lap, lap]}),
            [{"field": "swim.lengths", "reason": "only the first 5000 of 9000 lengths were read"}],
        )

    def test_a_normal_activity_has_no_gap(self):
        for name in support.NAMES:
            self.assertEqual(aa.lap_gaps(support.fixture(name)["responses"]["get_activity_splits"]), [])


if __name__ == "__main__":
    unittest.main()
