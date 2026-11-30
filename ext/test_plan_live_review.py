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


class LegPeakCheckHeldByThePresetShare(unittest.TestCase):
    """V1: a 70.3 whose swim the preset's share holds at the start (4000 m) was "ambitious" only because its swim
    peak check asked 2.5 x the 1.9 km leg (4750 m), which its own cap never lets a week reach."""

    RUN_KM = [40, 42, 38, 44, 40, 43, 41, 42]
    BIKE_H = [4, 4.5, 4, 5, 4, 4.5, 4, 4.5]

    def _peak_m(self, plan):
        return next(c for c in plan["feasibility"]["checks"] if c["id"] == "peak_m" and c.get("sport") == "swim")

    def test_a_share_held_swim_is_checked_against_its_ceiling(self):
        snap = pm.sample_snapshot(TODAY, self.RUN_KM, self.BIKE_H, [4030] * 8, swim_pace_s=200.0)
        plan = _tri("70.3", D(2028, 6, 4), snap)
        c = self._peak_m(plan)
        self.assertEqual((c["ok"], c["value"], c["limit"]), (True, 4000, 4000), c)
        self.assertIn("by the 70.3 preset's swim share of its peak week", c["detail"])
        self.assertIn("under the leg's 4750 m", c["detail"])
        self.assertTrue(any(x["id"] == "peak_capped" and "swim" in x["detail"] for x in plan["warnings"]))

    def test_a_history_held_swim_keeps_the_legs_limit(self):
        snap = pm.sample_snapshot(TODAY, self.RUN_KM, self.BIKE_H, [3000] * 8, swim_pace_s=100.0)
        c = self._peak_m(_tri("70.3", D(2028, 6, 4), snap))
        self.assertEqual((c["ok"], c["limit"]), (False, 4750), c)
        self.assertNotIn("detail", c)


class AcwrUnplannedNamesEverySource(unittest.TestCase):
    """V2-1: acwr_unplanned put the ratio down to "the recorded load alone", while on future days it can come
    from the Garmin calendar's sessions or a B race's modelled load."""

    def test_the_text_names_the_calendar_and_b_races(self):
        w = pe.acwr_unplanned_warning([(D(2027, 1, 18), 2.34)], [], 1.3, "run")
        self.assertIsNotNone(w)
        self.assertNotIn("alone", w["detail"])
        self.assertIn("the recorded load, the Garmin calendar's sessions or a B race's modelled load take it there",
                      w["detail"])
        self.assertTrue(w["detail"].endswith(": 2027-01-18 (2.34)"), w["detail"])


if __name__ == "__main__":
    unittest.main()
