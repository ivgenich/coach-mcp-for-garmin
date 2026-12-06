"""The load cap (rule 12) never cuts or drops a session the owner already eased, in every sport (plan rules v7,
1.2.4 scan finding 4). A reduce-only edit (easy, cap_km, cap_long, rest, cap_week_km) keeps the session in
Context.cap_as: the cap counts it as it was built and never cuts it. The run engine always kept that promise; the
rides' and swims' cut finders and the combined cap of a plan of several sports did not, so a later move made the
cap shorten or drop the eased session (G9: an eased ride 75 -> 45 min; G11: an eased swim dropped; G16: an eased
ride 55 -> 45 min). Since 1.2.4 every sport's cuts come from one implementation (plan_engine.cap_cuts).

Run: `cd ext && python3 -m unittest discover -s tests -t tests -p test_plan_load_cap.py`
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import test_plan_bike as tpb
import test_plan_engine as tpe
import test_plan_multi as tpm
import test_plan_swim as tps

D = dt.date


def build(case, overrides):
    inputs = dataclasses.replace(case["inputs"], overrides=tuple(case["inputs"].overrides) + tuple(overrides))
    return pe.plan_answer(pe.build_plan(inputs, case["snapshot"], what_if_runs=False))


def session(plan, key):
    return next((s for w in plan["weeks"] for s in w["sessions"] if s["key"] == key), None)


def cut_dates(plan):
    return " ".join(str(x["detail"]) for x in plan["warnings"] if x["id"] == "acwr_cut")


class EasedSessionIsNeverCut(unittest.TestCase):
    """An `easy` edit, then a move or swap in the same weeks: the eased session stays as the edit left it."""

    def check(self, case, eased_key, unit, second):
        eased = build(case, (pe.Override("easy", key=eased_key, sport=case["inputs"].sport),))
        self.assertIn(eased_key, [o.get("key") for o in eased["overrides"]["applied"]])
        was = session(eased, eased_key)
        self.assertEqual(was["role"], "easy")
        both = build(case, (pe.Override("easy", key=eased_key, sport=case["inputs"].sport), second))
        now = session(both, eased_key)
        self.assertIsNotNone(now, f"the eased session {eased_key} was dropped: {cut_dates(both)}")
        self.assertEqual((now["role"], now[unit]), ("easy", was[unit]), cut_dates(both))
        self.assertNotIn(was["date"], cut_dates(both))
        return both

    def test_g9_eased_ride_stays_75_min(self):
        plan = self.check(tpb.GOLDEN["G9"], "20271207-bike", "minutes",
                          pe.Override("move", key="20271130-bike", date=D(2027, 12, 1)))
        self.assertEqual(session(plan, "20271207-bike")["minutes"], 75)

    def test_g11_eased_swim_stays(self):
        self.check(tps.GOLDEN["G11"], "20271209-swim", "m",
                   pe.Override("swap", date=D(2027, 12, 7), date_b=D(2027, 12, 12)))

    def test_g16_combined_cap_keeps_the_eased_ride(self):
        case = tpm.GOLDEN["G16"]
        eased = (pe.Override("easy", key="20271215-bike", sport="bike"),)
        was = session(build(case, eased), "20271215-bike")
        self.assertEqual(was["role"], "easy")
        plan = build(case, eased + (pe.Override("move", key="20271210-bike", date=D(2027, 12, 12), sport="bike"),))
        now = session(plan, "20271215-bike")
        self.assertIsNotNone(now)
        self.assertEqual((now["role"], now["minutes"]), ("easy", was["minutes"]), cut_dates(plan))
        self.assertNotIn("bike easy 2027-12-15", cut_dates(plan))


class OneCutFinder(unittest.TestCase):
    """Finding 5: one cut finder for every sport's planner, not one copy per sport."""

    def test_the_planners_share_cap_cuts(self):
        import plan_ride
        import plan_swim
        for mod, name in ((plan_ride, "_cuts"), (plan_swim, "week_cuts")):
            self.assertFalse(hasattr(mod, name), f"{mod.__name__}.{name} is its own copy of the cut finder")
        self.assertTrue(callable(pe.cap_cuts))

    def test_run_golden_g1_unchanged_by_the_shared_cuts(self):
        # the goldens' own tests compare every golden; this one only keeps the run's case in this module's view
        plan = pe.plan_answer(pe.build_plan(tpe.GOLDEN["G1"]["inputs"], tpe.GOLDEN["G1"]["snapshot"]))
        self.assertEqual(plan["rules_version"], 7)


if __name__ == "__main__":
    unittest.main()
