"""A plan of runs: no easy or strides run of a week is longer than its long run, and a week whose easy runs are
merged into fewer runs (each would be under the easy minimum) says so (plan rules v7, 1.2.4).

Since the threshold-deload fix (rules v7) golden G2's base deload (week 4, 15.2 km on three run days) was a
7.6 km strides run and a 7.5 km long run: the strides run longer than the long run, and nothing said that the
third run day had no run (two easy runs of 3.8 km would be under easy_min_km 4.0). A plan of several sports
already had both (plan_engine._cap_at_long_run and plan_multi.fewer_run_days). Now the long run takes the excess
within its own caps (else the excess stays and easy_longer_than_long says so), and fewer_run_days names such
weeks in a plan of runs too.

Run: `cd ext && python3 -m unittest discover -s tests -t tests -p test_plan_g2_deload.py`
"""

from __future__ import annotations

import unittest

import plan_engine as pe
import test_plan_engine as tpe


def answer(name):
    case = tpe.GOLDEN[name]
    return pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"]))


def runs(week):
    return [s for s in week["sessions"] if s.get("sport", "run") == "run" and s["role"] not in ("race", "b_race")]


class G2BaseDeload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = answer("G2")
        cls.week4 = next(w for w in cls.plan["weeks"] if w["week"] == 4)

    def test_no_easy_or_strides_run_is_longer_than_the_long_run(self):
        week = runs(self.week4)
        long_km = max(s["km"] for s in week if s["role"] == "long")
        for s in week:
            if s["role"] in ("easy", "strides"):
                self.assertLessEqual(s["km"], long_km, (s, long_km))

    def test_the_week_keeps_its_km(self):
        # the long run takes what the strides run had over it: the week's km do not drop
        self.assertEqual(self.week4["planned_km"], 15.1)
        self.assertEqual(sorted((s["role"], s["km"]) for s in runs(self.week4)),
                         [("long", 7.6), ("strides", 7.5)])

    def test_fewer_run_days_names_week_4(self):
        said = [x for x in self.plan["warnings"] if x["id"] == "fewer_run_days"]
        self.assertEqual(len(said), 1, said)
        self.assertIn(self.week4["start"], said[0]["dates"])
        self.assertIn("week 4", said[0]["detail"].replace("weeks ", "week "))
        self.assertIn("4 km easy minimum", said[0]["detail"])


class EveryRunGolden(unittest.TestCase):
    """No run golden plans an easy or strides run longer than its week's long run without saying so."""

    def test_easy_runs_over_the_long_run_are_said(self):
        for name in tpe.GOLDEN:
            plan = answer(name)
            said = {d for x in plan["warnings"] if x["id"] == "easy_longer_than_long" for d in x["dates"]}
            for w in plan["weeks"]:
                week = runs(w)
                longs = [s["km"] for s in week if s["role"] == "long"]
                over = [s for s in week if s["role"] in ("easy", "strides") and longs and s["km"] > max(longs)]
                if over:
                    self.assertIn(w["start"], said, (name, w["week"], over))


if __name__ == "__main__":
    unittest.main()
