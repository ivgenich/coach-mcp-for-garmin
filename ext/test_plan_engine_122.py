"""Plan rules v5 (1.2.2): the plan-engine items the 1.2.0 review left open, each with a check that fails on the
rules v4 engine. Standard library only; every athlete here is fictional (the goldens' and plan_multi's sample
numbers)."""

from __future__ import annotations

import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
import test_plan_multi as tm

D = dt.date
TODAY = D(2027, 11, 24)


def build(inputs, snap):
    return pe.build_plan(inputs, snap, what_if_runs=False)


def warnings_of(plan, wid):
    return [x for x in plan["warnings"] if x["id"] == wid]


def weeks_of(plan, kind=None):
    return [w for w in plan["weeks"] if w["kind"] != "week0" and (kind is None or w["kind"] == kind)]


def long_of(week, sport):
    """The week's long session of `sport` in the answer's unit (km, min or m), or None."""
    unit = {"run": "km", "bike": "minutes", "swim": "m"}[sport]
    return next((s[unit] for s in week["sessions"] if (s.get("sport") or "run") == sport and s["role"] == "long"
                 and not str(s.get("key", "")).endswith("-brick")), None)


class LongShortOfRaceNamesTheCap(unittest.TestCase):
    """C4: a full triathlon's long_short_of_race named long_share (0.5) "or your longest recent run" for the long
    run, a cap that does not hold it: a triathlon's long run is at most max(long_share, 0.55) x its week."""

    def test_g15_names_the_share_that_holds_the_long_run(self):
        plan = tm.build("G15", what_if_runs=False)
        said = [x["detail"] for x in warnings_of(plan, "long_short_of_race") if "longest run session" in x["detail"]]
        self.assertEqual(len(said), 1, said)
        self.assertIn("a long run is at most 0.55 of its week,", said[0])
        self.assertNotIn("longest recent run", said[0])
        # and the plan's long runs sit at that share: none is over 0.55 of its week's target
        for w in weeks_of(plan, "normal"):
            lg = long_of(w, "run")
            if lg is not None:
                self.assertLessEqual(lg, 0.55 * w["target_km"] + 0.1, w["start"])

    def test_a_run_race_keeps_the_runs_own_text(self):
        # no triathlon, no long_short_of_race at all (the warning is the triathlon legs')
        snap = pm.sample_snapshot(TODAY, [30] * 8, [3.0] * 8, [0] * 8)
        plan = build(pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", plan_sports=("run", "bike")), snap)
        self.assertEqual(warnings_of(plan, "long_short_of_race"), [])


class LongRideStepsFromBeforeTheBRace(unittest.TestCase):
    """C5: the long ride rule 7 held before a B race was the next step's reference, so the long rides after the B
    race rebuilt from it 20 minutes a week, under the long rides before it, and no warning said why (G16: 175
    min, the hold's 120, then 140, 160, 180). The run's step never counted a rule-7 long run."""

    def test_g16_returns_to_the_long_ride_before_the_hold(self):
        plan = tm.build("G16", what_if_runs=False)
        b_day = D(2028, 4, 23)
        normal = [(D.fromisoformat(w["start"]), long_of(w, "bike")) for w in weeks_of(plan, "normal")]
        held = [x for x in warnings_of(plan, "b_race_capped") if "the long ride is held at" in x["detail"]]
        self.assertEqual(len(held), 1, held)
        hold_day = D.fromisoformat(held[0]["dates"][0])
        before = [v for start, v in normal if v is not None and start + dt.timedelta(days=6) < hold_day]
        after = [v for start, v in normal if v is not None and start > b_day]
        self.assertTrue(before and after)
        self.assertGreaterEqual(after[0], before[-1])
        self.assertLessEqual(after[0], before[-1] + 20)   # one 20-minute step at most
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


if __name__ == "__main__":
    unittest.main()
