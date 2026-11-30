"""The owner's live test of the 1.2.0 release candidate: triathlon plans that carried no quality in a sport or did
not build up. Standard library only; the athletes are fictional (sample_snapshot), shaped like the findings."""

from __future__ import annotations

import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
import plan_swim

D = dt.date
TODAY = D(2027, 11, 24)
RUN_KM = [40, 42, 38, 44, 40, 43, 41, 42]
BIKE_H = [4, 4.5, 4, 5, 4, 4.5, 4, 4.5]


def _tri(preset, race, snap, **kw):
    return pe.plan_answer(pe.build_plan(pe.PlanInputs(race_date=race, sport="tri", race_distance=preset,
                                                      tri_preset=preset, **kw), snap, what_if_runs=False))


def _sessions(plan, sport, roles):
    return [s for w in plan["weeks"] for s in w["sessions"] if (s.get("sport") or "run") == sport
            and s["role"] in roles]


class SwimThresholdAtTheHeldStart(unittest.TestCase):
    """B1: a triathlete swimming 4420 m a week, slowly (3:20/100 m), so every preset's swim share is under the
    start and the swim targets 4400 m (the start in whole 100 m): 18% of 4400 m is 792 m, under the 8 x 100 m
    threshold set, so no tri plan had a threshold swim and the run never gave the swim a turn."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, [4420] * 8, swim_pace_s=200.0)

    def test_every_preset_swims_threshold_sets(self):
        for preset, race in (("sprint", D(2028, 3, 12)), ("olympic", D(2028, 5, 14)), ("70.3", D(2028, 6, 4))):
            with self.subTest(preset=preset):
                plan = _tri(preset, race, self.SNAP)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                hard = _sessions(plan, "swim", plan_swim.QUALITY_SWIMS)
                self.assertTrue(hard, "no threshold or interval swim in the whole plan")
                # the quality run and swim still take turns: the run keeps quality in the other build weeks
                self.assertTrue(_sessions(plan, "run", pe.QUALITY_ROLES))

    def test_the_set_takes_fewer_reps_when_the_dose_cap_holds_under_eight(self):
        setup = plan_swim.SwimSetup(25.0, 1.0, "input", None)
        steps = plan_swim.quality_steps("threshold", 2400.0, 792.0, setup, pe.RULES)
        self.assertIsNotNone(steps)
        rep = next(st for st in steps if st.kind == "repeat")
        self.assertEqual((rep.times, rep.children[0].value), (7, 100.0))
        self.assertIsNone(plan_swim.quality_steps("threshold", 2400.0, 590.0, setup, pe.RULES))   # under 6 x 100
        full = next(st for st in plan_swim.quality_steps("threshold", 3000.0, 1200.0, setup, pe.RULES)
                    if st.kind == "repeat")
        self.assertEqual(full.times, 12)   # a cap that holds 8 or more keeps the most reps it holds


if __name__ == "__main__":
    unittest.main()
