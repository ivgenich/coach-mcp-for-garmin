"""Plan-engine findings the 1.2.2 review left open (1.2.3), each with a check that fails on the 1.2.2 engine.
Standard library only; every athlete here is fictional (plan_multi's sample numbers)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm

D = dt.date
TODAY = D(2027, 11, 24)


def build(inputs, snap):
    return pe.build_plan(inputs, snap, what_if_runs=False)


def warnings_of(plan, wid):
    return [x for x in plan["warnings"] if x["id"] == wid]


def run_sessions(plan, week):
    w = next(w for w in pe.plan_answer(plan)["weeks"] if w["week"] == week)
    return [(s["weekday"], s["role"], s["km"]) for s in w["sessions"] if (s.get("sport") or "run") == "run"]


# a half marathon on six run days with the long run on Thursday: from week 5 the quality run is Tuesday's
HALF_THU = pe.PlanInputs(race_date=D(2028, 4, 30), race_distance="half", run_days=(1, 2, 3, 4, 5, 6),
                         rest_days=(0,), long_run_day=3, quality_per_week=1)


def half_thu_snapshot():
    return pm.sample_snapshot(TODAY, [30.0] * 8, [], [], lt_pace_s=300.0)


class BlockedQualityDayKeepsTheEasyRuns(unittest.TestCase):
    """Finding a: a blocked date on the quality day moved the quality run onto an easy run's day, and the
    week's other easy runs went too (their km were split over days the week without the block leaves free,
    where rule 11 plans nothing), with no warning."""

    def test_the_quality_run_moves_and_one_easy_run_is_named(self):
        snap = half_thu_snapshot()
        free = build(HALF_THU, snap)
        self.assertEqual(run_sessions(free, 5), [("tue", "threshold", 8.4), ("wed", "easy", 4.1),
                                                 ("thu", "long", 20.0), ("sat", "easy", 4.1), ("sun", "easy", 4.1)])
        blocked = build(dataclasses.replace(HALF_THU, blocked_dates=(D(2027, 12, 28),)), snap)   # the Tuesday
        self.assertEqual(run_sessions(blocked, 5), [("wed", "easy", 4.1), ("thu", "long", 20.0),
                                                    ("sat", "threshold", 8.4), ("sun", "easy", 4.1)])
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual([x["dates"] for x in said], [["2028-01-01"]])
        self.assertEqual(said[0]["detail"], (
            "1 week(s) lose a run to a blocked date (week 5: the 4.1 km run on 2028-01-01, whose day a session "
            "moved off a blocked date takes): a blocked date drops the run of its day and no other day makes up "
            "its km"))
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])

    def test_a_deload_week_keeps_its_other_easy_run(self):
        snap = half_thu_snapshot()
        blocked = build(dataclasses.replace(HALF_THU, blocked_dates=(D(2028, 1, 18),)), snap)
        self.assertEqual(run_sessions(blocked, 8), [("thu", "long", 18.5), ("sat", "threshold", 7.7),
                                                    ("sun", "easy", 5.4)])
        self.assertEqual(warnings_of(blocked, "blocked_run_dropped")[0]["dates"], ["2028-01-22"])


if __name__ == "__main__":
    unittest.main()
