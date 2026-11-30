"""The owner's Claude-app test of the 1.2.0 release candidate, round 5: edits, refusals and answer fields
(fictional athletes). Standard library only.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
import plan_tools as pt

D = dt.date
TODAY = D(2027, 11, 24)
A = D(2028, 6, 4)
B = D(2028, 4, 23)


def snapshot():
    return pm.sample_snapshot(TODAY, [30, 32, 30, 34, 31, 33, 32, 34], [4] * 8, [3000] * 8)


# one plan of each type with a B race the A race's sport shapes
PLANS = {
    "run": pe.PlanInputs(race_date=A, race_distance="half", b_races=(pe.BRace(B, "run"),)),
    "bike": pe.PlanInputs(race_date=A, sport="bike", race_distance="custom", distance_m=120000.0,
                          b_races=(pe.BRace(B, "bike"),)),
    "swim": pe.PlanInputs(race_date=A, sport="swim", race_distance="custom", distance_m=3800.0,
                          b_races=(pe.BRace(B, "swim"),)),
    "tri": pe.PlanInputs(race_date=A, sport="tri", race_distance="70.3", tri_preset="70.3",
                         b_races=(pe.BRace(B, "tri_olympic"),)),
    "run_bike": pe.PlanInputs(race_date=A, race_distance="half", plan_sports=("run", "bike"),
                              b_races=(pe.BRace(B, "run"),)),
}


def refused(inputs, *overrides):
    plan = pe.build_plan(dataclasses.replace(inputs, overrides=tuple(overrides)), snapshot(), what_if_runs=False)
    return plan["overrides"]["refused"]


class RaceDayEdits(unittest.TestCase):
    """App test 6h and 8i: a rest on a triathlon's race day was refused as no_session_that_day with "run, bike,
    swim" as the limit, beside the race. Every edit kind on the A race's and the B race's day, in every plan type:
    a plan of several sports refuses each as race_session; a plan of one sport as race_session or race_day (a
    rest or swap there), or by the sport's own unit or day rules -- never no_session_that_day or unknown_session."""

    def test_each_edit_kind_on_each_race_day_of_each_plan_type(self):
        for name, inputs in PLANS.items():
            for day in (A, B):
                for o in (pe.Override("rest", date=day), pe.Override("easy", date=day),
                          pe.Override("cap_km", date=day, km=5.0), pe.Override("cap_long", date=day, km=5.0),
                          pe.Override("swap", date=day, date_b=day - dt.timedelta(days=1))):
                    with self.subTest(plan=name, day=day.isoformat(), kind=o.kind):
                        out = refused(inputs, o)
                        self.assertEqual(len(out), 1, out)
                        rule = out[0]["rule"]
                        self.assertNotIn(rule, ("no_session_that_day", "unknown_session"), out)
                        if pm.combined(inputs):
                            self.assertEqual((rule, out[0]["value"], out[0]["limit"]),
                                             (pe.RACE_SESSION_RULE, day.isoformat(), pe.RACE_SESSION_LIMIT))
                        elif o.kind in ("easy",) or (name == "run" and o.kind in ("cap_km", "cap_long")):
                            self.assertEqual(rule, pe.RACE_SESSION_RULE)


class QualityNotKeptReason(unittest.TestCase):
    """App test 6i: quality_not_kept said "the week is too small for the session" for every week, beside a week
    whose swim_quality_dropped said "no open swim day" (calendar swims took the days). It gives the reasons the
    weeks' own warnings give."""

    def plan(self, fixed):
        snap = pm.sample_snapshot(TODAY, [40, 42, 38, 44, 40, 43, 41, 42], [4.0] * 8, [3000] * 8, swim_pace_s=150.0,
                                  fixed=tuple(pe.FixedSession(d, "swim", minutes=40.0) for d in fixed))
        inputs = pt.plan_inputs(TODAY, "2028-03-12", sport="tri", tri_preset="sprint", swim_quality="1",
                                bike_quality="1", swim_days="tue,thu,sat")
        return pe.build_plan(inputs, snap, what_if_runs=False)

    def test_a_week_with_no_open_swim_day_says_so(self):
        # week 1 starts Mon 29 Nov 2027; calendar swims on its Tuesday and Thursday leave the Saturday
        plan = self.plan((D(2027, 11, 30), D(2027, 12, 2)))
        open_day = [x for x in plan["warnings"] if x["id"] == "swim_quality_dropped"
                    and "no open swim day" in x["detail"]]
        self.assertTrue(open_day)
        kept = next(x for x in plan["warnings"] if x["id"] == "quality_not_kept"
                    and x["detail"].startswith("swim_quality"))
        self.assertIn("has no open day for it", kept["detail"])
        self.assertTrue({d for x in open_day for d in x["dates"]} <= set(kept["dates"]))

    def test_weeks_only_too_small_say_only_that(self):
        plan = self.plan(())
        kept = next(x for x in plan["warnings"] if x["id"] == "quality_not_kept"
                    and x["detail"].startswith("swim_quality"))
        self.assertIn(": the week is too small for the session (the swim warnings", kept["detail"])
        self.assertNotIn("open day", kept["detail"])


if __name__ == "__main__":
    unittest.main()
