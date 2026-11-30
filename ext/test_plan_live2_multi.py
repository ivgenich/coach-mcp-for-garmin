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


class ThresholdAnchorWarningNeedsAThresholdSession(unittest.TestCase):
    """F6: threshold_anchor_conflict warned that the threshold band was narrowed in a 5K plan with
    quality_per_week 0, which has no session in that band."""

    SNAP = _snap(TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 14.0, lt=4.5,
                 predictions=(("5k", 20 * 60 + 30), ("10k", 43 * 60 + 20)))

    def _plan(self, quality):
        inputs = pe.PlanInputs(race_date=D(2028, 2, 13), race_distance="5k", run_days=(0, 1, 3, 5, 6),
                               rest_days=(2, 4), long_run_day=5, quality_per_week=quality)
        return pe.build_plan(inputs, self.SNAP, what_if_runs=False)

    def test_no_threshold_session_no_warning(self):
        plan = self._plan(0)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        bands = {st.band for w in plan["_check"]["weeks"] for s in w.sessions for st in pe._leaves(s.steps)}
        self.assertNotIn("threshold", bands)
        self.assertNotIn("threshold_anchor_conflict", [w["id"] for w in plan["warnings"]])

    def test_a_plan_with_threshold_sessions_still_warns(self):
        plan = self._plan(2)
        bands = {st.band for w in plan["_check"]["weeks"] for s in w.sessions for st in pe._leaves(s.steps)}
        self.assertIn("threshold", bands)
        self.assertIn("threshold_anchor_conflict", [w["id"] for w in plan["warnings"]])


if __name__ == "__main__":
    unittest.main()
