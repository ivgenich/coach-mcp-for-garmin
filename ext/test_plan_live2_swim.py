"""The owner's second live test of the 1.2.0 release candidate: swim findings (F3, F5, F7, F9, N6). Standard library
only; the athletes are fictional (synthetic snapshots shaped like the findings, never the owner's numbers)."""

from __future__ import annotations

import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
from test_plan_swim import swim_snapshot

D = dt.date
TODAY = D(2027, 11, 24)
RUN_KM = [40, 42, 38, 44, 40, 43, 41, 42]
SWIM_M = [5000, 5200, 4800, 5400, 5000, 5200, 5100, 5300]


def _plan(inputs, snap):
    return pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))


def _swim(race, distance_m, **kw):
    return pe.PlanInputs(race_date=race, race_distance="custom", distance_m=distance_m, sport="swim", **kw)


def _race_step(plan):
    race = next(s for w in plan["weeks"] for s in w["sessions"] if s["role"] == "race")
    return race["steps"][0]


class SwimGoalOutOfReachRacesAtTheCorrectedGoal(unittest.TestCase):
    """F7: a swim goal the threshold check rejects (a fictional 1500 m in 0:24:00 on a 2:00/100 m threshold: 1.25
    x the threshold speed, the check's limit 1.03) was `unrealistic` with corrected_goal 0:30:00, yet its race
    step was paced at the goal (1:35-1:37/100 m) and no warning said so. The race step now uses the corrected
    goal, and goal_beyond_feasible names both paces, alone and in a plan of several sports."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, [0] * 8, SWIM_M)

    def _check(self, plan):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(plan["feasibility"]["corrected_goal"], "0:30:00")
        step = _race_step(plan)
        self.assertEqual(step["pace_100m"], "1:58-2:02")   # 1500 m in 0:30:00 is 2:00/100 m, +-1.5%
        text = next(w["detail"] for w in plan["warnings"] if w["id"] == "goal_beyond_feasible")
        self.assertIn("goal pace 1:36/100 m is out of reach", text)
        self.assertIn("the corrected goal 0:30:00 (2:00/100 m)", text)

    def test_a_swim_race(self):
        self._check(_plan(_swim(D(2028, 3, 5), 1500.0, goal_time_s=24 * 60, swim_threshold_s=120.0), self.SNAP))

    def test_a_swim_race_with_runs(self):
        inputs = _swim(D(2028, 3, 5), 1500.0, goal_time_s=24 * 60, swim_threshold_s=120.0,
                       plan_sports=("swim", "run"), run_days=(1, 3, 6), swim_quality=1)
        self._check(_plan(inputs, self.SNAP))

    def test_a_goal_within_reach_keeps_its_pace(self):
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, goal_time_s=30 * 60, swim_threshold_s=120.0), self.SNAP)
        self.assertNotIn("goal_beyond_feasible", [w["id"] for w in plan["warnings"]])
        self.assertEqual(_race_step(plan)["pace_100m"], "1:58-2:02")
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, goal_time_s=29 * 60 + 30, swim_threshold_s=120.0), self.SNAP)
        self.assertNotIn("goal_beyond_feasible", [w["id"] for w in plan["warnings"]])   # 1.017 x: within 1.03
        self.assertIsNone(plan["feasibility"]["corrected_goal"])


class CappedWeekSaysTheMetresItSwims(unittest.TestCase):
    """F3: a swim week held at the longest swim (volume_capped) with a blocked date printed the metres placed
    plus the blocked date's share as what "the week ends at" (5433 of 5800 m of a week that swims 3500 m). It now
    prints the metres placed (sports.swim.planned) and names the blocked share on its own."""

    def test_the_blocked_share_is_said_apart(self):
        blocked = D(2028, 1, 11)   # week 7's Tuesday
        snap = swim_snapshot(TODAY, [(1900, 1900, 1900)] * 8)
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, swim_days=(1, 3, 5), long_swim_day=5, blocked_dates=(blocked,)),
                     snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = next(w for w in plan["weeks"] if w["start"] <= blocked.isoformat() <= w["end"])
        text = next(x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped"
                    and x["dates"] == [week["start"]])
        planned, target = week["sports"]["swim"]["planned"], week["sports"]["swim"]["target"]
        self.assertLess(planned, target - 1900)
        self.assertIn(f"so the week ends at {planned} of {target} m (2 swims); the blocked date(s) "
                      f"{blocked.isoformat()} take their share (1933 m)", text)


if __name__ == "__main__":
    unittest.main()
