"""The verifiers' review of the owner's live test of the 1.2.0 release candidate: the defects it found after the
live-test fixes. Standard library only; the athletes are fictional (sample_snapshot), shaped like the findings."""

from __future__ import annotations

import datetime as dt
import re
import unittest

import plan_engine as pe
import plan_multi as pm

D = dt.date
TODAY = D(2027, 11, 24)


def _tri(preset, race, snap, **kw):
    return pe.plan_answer(pe.build_plan(pe.PlanInputs(race_date=race, sport="tri", race_distance=preset,
                                                      tri_preset=preset, **kw), snap, what_if_runs=False))


class PeakCappedDatedWhereTheCeilingHolds(unittest.TestCase):
    """V2-3: with a triathlon's ramp, peak_capped was dated at the first week growth alone would pass the
    ceiling, months before the ramp let a week reach it, so it said "held at X" on weeks planned well under X."""

    SNAP = pm.sample_snapshot(TODAY, [30, 32, 29, 31, 30, 32, 31, 30], [3.0, 3.5, 3.0, 3.2, 3.0, 3.4, 3.1, 3.2],
                              [4000] * 8, swim_pace_s=120.0)

    def test_the_dated_week_targets_the_held_value(self):
        for preset, race in (("70.3", D(2028, 6, 4)), ("full", D(2028, 7, 2))):
            plan = _tri(preset, race, self.SNAP)
            weeks = {w["start"]: w for w in plan["weeks"]}
            capped = [x for x in plan["warnings"] if x["id"] == "peak_capped"]
            self.assertTrue(capped)
            for x in capped:
                with self.subTest(preset=preset, detail=x["detail"][:40]):
                    held = float(re.search(r"held at ([0-9.]+)", x["detail"]).group(1))
                    w = weeks[x["dates"][0]]
                    sport = "run" if "weekly km" in x["detail"] else "bike" if "ride" in x["detail"] else "swim"
                    target = w["target_km"] if sport == "run" else w["sports"][sport]["target"]
                    self.assertEqual(target, held, (w["week"], target))
                    earlier = [v for v in plan["weeks"] if v["kind"] == "normal" and v["start"] < w["start"]]
                    self.assertTrue(all((v["target_km"] if sport == "run" else v["sports"][sport]["target"]) < held
                                        for v in earlier))


if __name__ == "__main__":
    unittest.main()
