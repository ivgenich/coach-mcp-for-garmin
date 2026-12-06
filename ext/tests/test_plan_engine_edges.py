"""plan_engine: run-planner edge cases Hypothesis found (2026-11-29), each kept as a regression test.

Standard library only. All of them predate 1.2 (the 1.1.2 engine gives the same plans):

1. The planned-ratio cap raised a week's target: in a week with a blocked date the km the weeks after grow from
   count what the week would have placed without it (its capacity, a dry run of 7 sessions), but the 100 m
   rounding allowance counted the 6 sessions placed, so a capacity 600 m and a fraction short of its target
   was taken for a shortfall. The plan without the cap (a longer long run, a worse split) grew from less than
   the capped plan.
2. A blocked date moved km to a day that runs nothing without it (rule 11): the blocked day held the week's
   only run (a long run turned easy after a B race) and the easy split put the whole week on a free day.
3. long_cap's "no long run in any normal week 21 or more days before the race" counted a week as clean
   (nothing took its long run) when rule 7 had turned the long run into an easy run (under 10 days after a
   full-distance triathlon), or a fixed hard or long session sat next to every day the long run may go on.
4. Known, not fixed here: a blocked date can lower the long runs after it (rule 3's gap; here the blocked day
   is the calendar long run's own, so that week has no long run), and the easy runs that fill the rest of a
   week split it evenly in whole 100 m, so a week with a longer long run may place 100 m less of the same
   target than the week with the shorter one. Fixing it (the spare 100 m to the first easy runs) changes every
   golden plan; it waits for the owner's decision.
5. Known, not fixed here (found 2026-11-30 by an extra property-test seed; the 1.1.3 engine gives the same
   plans): a blocked date can change the week's layout. Without it a Tuesday long run moves to Monday to keep
   hard days apart from the Wednesday quality slot; blocking Wednesday frees Tuesday, so the long run goes
   back to it and Monday gets strides, and the week keeps 8.0 of its 8.6 km instead of dropping the blocked
   day's 4.6 km (rule 11 caps only the easy runs by the week without the block, not the long run's day).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe

D = dt.date
PREDICTIONS = (("marathon", 13200), ("half", 6300))


def _answer(inputs, snap):
    plan = pe.build_plan(inputs, snap, what_if_runs=False)
    return plan, pe.plan_answer(plan)


class CapacityRoundingAllowance(unittest.TestCase):
    """1: the cap never raises a week's target; a blocked week's capacity counts its own sessions' rounding."""

    def setUp(self):
        today = D(2026, 11, 25)
        week_m = (8000.0, 8000.0, 8000.0, 8000.0, 60146.0, 8000.0, 45273.0, 70947.0)
        acts, garmin = pe.sample_loads(today, week_m, garmin_gap=0.0, run_lpm=1.0, bike_min=0)
        self.inputs = pe.PlanInputs(
            race_date=D(2027, 1, 11),
            run_days=tuple(range(7)),
            rest_days=(),
            long_run_day=0,
            quality_per_week=1,
            max_long_km=24.0,
            blocked_dates=(D(2026, 12, 7),),
            long_share=0.5,
        )
        self.snap = pe.Snapshot(
            today=today,
            week_m=week_m,
            week_runs=(4,) * 8,
            longest_run_8w_m=19500.0,
            lt_speed_mps=pe.MetersPerSecond(3.0),
            prediction_s=PREDICTIONS,
            activity_load=acts,
            garmin_load=garmin,
        )

    def test_the_cap_never_raises_a_target(self):
        held_plan, held = _answer(self.inputs, self.snap)
        free_plan, free = _answer(self.inputs, dataclasses.replace(self.snap, garmin_load=()))
        self.assertTrue(held["acwr"]["enforced"])
        self.assertTrue(held["acwr"]["cuts"])
        self.assertTrue(held_plan["invariants"]["ok"], held_plan["invariants"]["failed"])
        self.assertTrue(free_plan["invariants"]["ok"], free_plan["invariants"]["failed"])
        for wa, wb in zip(held["weeks"], free["weeks"]):
            self.assertLessEqual(wa["target_km"], wb["target_km"] + 0.05 + 1e-6, wa["start"])

    def test_the_blocked_week_grows_the_next_from_its_full_target(self):
        plan, _ = _answer(self.inputs, dataclasses.replace(self.snap, garmin_load=()))
        week = next(w for w in plan["_check"]["weeks"] if w.start == D(2026, 12, 7))
        self.assertEqual(week.base, week.target)


class BlockedDateMovesNoKm(unittest.TestCase):
    """2: rule 11, a day the week leaves without a run gets none when a blocked date takes another day's."""

    def test_the_week_after_a_triathlon_does_not_move_its_run(self):
        inputs = pe.PlanInputs(
            race_date=D(2027, 1, 11),
            b_races=(pe.BRace(D(2026, 12, 7), "tri_full"),),
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 8,
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=PREDICTIONS,
        )
        _, base = _answer(inputs, snap)
        week = next(w for w in base["weeks"] if w["start"] == "2026-12-14")
        self.assertEqual([(s["date"], s["role"]) for s in week["sessions"]], [("2026-12-15", "easy")])
        edited_plan, edited = _answer(dataclasses.replace(inputs, blocked_dates=(D(2026, 12, 15),)), snap)
        self.assertTrue(edited_plan["invariants"]["ok"], edited_plan["invariants"]["failed"])
        # a B race session has km null (app test 8a: its load is its minutes), so only the runs compare
        old = {s["date"]: s["km"] for w in base["weeks"] for s in w["sessions"] if s["km"] is not None}
        for wa, wb in zip(base["weeks"], edited["weeks"]):
            self.assertLessEqual(wb["planned_km"], wa["planned_km"] + 0.05, wb["start"])
            for s in wb["sessions"]:
                if s["km"] is not None:
                    self.assertLessEqual(s["km"], old.get(s["date"], 0.0) + 0.05, s["date"])
        self.assertEqual(next(w for w in edited["weeks"] if w["start"] == "2026-12-14")["sessions"], [])


class EarlyLongRunCleanWeeks(unittest.TestCase):
    """3: a marathon on Mondays only with a 10 km long-run cap: the one normal week 21+ days out has no long run
    for a reason the plan does not choose, and every invariant holds."""

    SNAP = dict(
        week_m=(7000.0, 8000.0, 6000.0, 7500.0, 8500.0, 7000.0, 7500.0, 8000.0),
        week_runs=(4,) * 8,
        longest_run_8w_m=7000.0,
        lt_speed_mps=3.0,
        prediction_s=(("marathon", 9000), ("half", 4000)),
    )

    def _inputs(self, race, **kw):
        return pe.PlanInputs(
            race_date=race,
            run_days=(0,),
            rest_days=(),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=10.0,
            long_share=0.2,
            **kw,
        )

    def test_rule_7_turns_the_long_run_easy_after_a_full_triathlon(self):
        blocked = tuple(D(2026, 11, 23) + dt.timedelta(days=i) for i in range(7))
        inputs = self._inputs(D(2026, 12, 28), b_races=(pe.BRace(D(2026, 11, 28), "tri_full"),), blocked_dates=blocked)
        plan, a = _answer(inputs, pe.Snapshot(today=D(2026, 11, 23), **self.SNAP))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = next(w for w in a["weeks"] if w["start"] == "2026-12-07")
        self.assertEqual([(s["date"], s["role"]) for s in week["sessions"]], [("2026-12-07", "easy")])

    def test_a_fixed_long_run_the_day_before_takes_the_long_run(self):
        blocked = tuple(D(2026, 12, 7) + dt.timedelta(days=i) for i in range(7))
        inputs = self._inputs(D(2026, 12, 21), blocked_dates=blocked)
        snap = pe.Snapshot(
            today=D(2026, 11, 24), fixed=(pe.FixedSession(D(2026, 11, 29), "run", False, True),), **self.SNAP
        )
        plan, a = _answer(inputs, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = next(w for w in a["weeks"] if w["start"] == "2026-11-30")
        self.assertEqual([s["role"] for s in week["sessions"]], ["easy"])

    def test_still_flagged_when_nothing_took_the_long_run(self):
        # the same plan with the long runs dropped by hand: the oracle still sees a clean week without one
        inputs = self._inputs(D(2026, 12, 21))
        plan = pe.build_plan(inputs, pe.Snapshot(today=D(2026, 11, 24), **self.SNAP), what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        for w in plan["_check"]["weeks"]:
            w.sessions = [dataclasses.replace(s, role="easy") if s.role == "long" else s for s in w.sessions]
        failed = {p["id"]: p["detail"] for p in pe.check_invariants(plan) if not p["ok"]}
        self.assertIn("no long run in any normal week", failed.get("long_cap", ""))


class BlockedDateEvenSplitRounding(unittest.TestCase):
    """4 (known): a blocked date never lifts a week past the target the plan without it has; the strict
    comparison with what that plan placed waits for the even split's rounding decision."""

    def setUp(self):
        self.inputs = pe.PlanInputs(
            race_date=D(2027, 1, 25),
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
        )
        self.snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 7 + (39704.0,),
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=PREDICTIONS,
            fixed=(pe.FixedSession(D(2026, 11, 30), "run", False, True, None),),
        )
        _, self.base = _answer(self.inputs, self.snap)
        edited_plan, self.edited = _answer(
            dataclasses.replace(self.inputs, blocked_dates=(D(2026, 11, 30),)), self.snap
        )
        self.assertTrue(edited_plan["invariants"]["ok"], edited_plan["invariants"]["failed"])

    def test_never_past_the_targets_of_the_plan_without_it(self):
        for wa, wb in zip(self.base["weeks"], self.edited["weeks"]):
            self.assertLessEqual(wb["target_km"], wa["target_km"], wb["start"])
            self.assertLessEqual(wb["planned_km"], wa["target_km"] + 0.05, wb["start"])

    @unittest.expectedFailure
    def test_never_past_what_the_plan_without_it_placed(self):
        # 2027-01-04: 11.7 + 2 x 5.8 = 23.3 km of 23.4 against 11.0 + 2 x 6.2 = 23.4 km
        for wa, wb in zip(self.base["weeks"], self.edited["weeks"]):
            self.assertLessEqual(wb["planned_km"], wa["planned_km"] + 0.05, wb["start"])


class BlockedDateRelayout(unittest.TestCase):
    """5 (fixed in rules v5): a blocked date drops its day's share and moves the long run to no day the week without
    it leaves free."""

    def test_blocking_the_quality_day_keeps_the_layout(self):
        inputs = pe.PlanInputs(
            race_date=D(2026, 12, 7),
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=1,
            quality_per_week=1,
            max_long_km=24.0,
            long_share=0.5,
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 8,
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=PREDICTIONS,
        )
        _, base = _answer(inputs, snap)
        edited_plan, edited = _answer(dataclasses.replace(inputs, blocked_dates=(D(2026, 12, 2),)), snap)
        self.assertTrue(edited_plan["invariants"]["ok"], edited_plan["invariants"]["failed"])
        old = {s["date"]: s["km"] for w in base["weeks"] for s in w["sessions"]}
        # today: 4.0 km long Mon + 4.6 km Wed -> 4.0 km strides Mon + 4.0 km long Tue
        for w in edited["weeks"]:
            for s in w["sessions"]:
                self.assertLessEqual(s["km"] or 0.0, old.get(s["date"], 0.0), s["date"])


if __name__ == "__main__":
    unittest.main()
