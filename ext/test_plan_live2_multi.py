"""Regressions from the owner's second live test of the 1.2.0 release candidate (multisport plans, overrides and
texts). Every athlete here is fictional: synthetic numbers only."""
from __future__ import annotations

import datetime as dt
import unittest

import plan_engine as pe
from test_plan_engine import TODAY, _snap

D = dt.date


class AmbitiousGoalNamesOnePace(unittest.TestCase):
    """F4: goal_beyond_feasible's ambitious branch printed the prediction check's limit pace beside the corrected
    goal (Garmin's prediction rounded up), two different numbers in one unlabelled clause."""

    def test_one_pace_with_its_time_and_label(self):
        snap = _snap(TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 14.0, lt=3.5,
                     predictions=(("10k", 50 * 60), ("5k", 23 * 60 + 50)))
        plan = pe.build_plan(pe.PlanInputs(race_date=D(2028, 2, 13), race_distance="10k", goal_time_s=48 * 60),
                             snap, what_if_runs=False)
        self.assertEqual(plan["feasibility"]["verdict"], "ambitious")
        text = next(w["detail"] for w in plan["warnings"] if w["id"] == "goal_beyond_feasible")
        # the prediction check passes a goal up to 3% faster than 0:50:00: 0:48:30 (4:51/km)
        self.assertEqual(text, "goal pace 4:48/km is faster than 4:51/km (0:48:30), the fastest goal feasibility "
                               "passes without calling it ambitious; 10K race-pace steps keep the goal pace")
        self.assertNotIn("corrected goal", text)


if __name__ == "__main__":
    unittest.main()
