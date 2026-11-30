"""Regressions from the owner's second live test of the 1.2.0 release candidate (multisport plans, overrides and
texts). Every athlete here is fictional: synthetic numbers only."""
from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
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



RUN_KM = [40, 42, 38, 44, 40, 43, 41, 42]
BIKE_H = [4, 4.5, 4, 5, 4, 4.5, 4, 4.5]


def _tri(preset, race, snap, **kw):
    return pe.build_plan(pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset, **kw),
                         snap, what_if_runs=False)


class BrickRunRefusalNamesThePlan(unittest.TestCase):
    """N4: a long_run_day edit onto a brick day of a 70.3 was refused one_run_per_day with the calendar's words, "a
    run is already on the calendar", while the run there is the plan's own brick run."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, [4000] * 8)

    def test_the_refusal_says_it_is_the_brick_run(self):
        race = D(2028, 6, 4)
        plan = pe.plan_answer(_tri("70.3", race, self.SNAP))
        brick = next(s for w in plan["weeks"] if w["kind"] == "normal" for s in w["sessions"]
                     if s["key"].endswith("-brick"))
        day = D.fromisoformat(brick["date"])
        start = day - dt.timedelta(days=day.weekday())
        edit = pe.Override("long_run_day", week_start=start, weekday=day.weekday())
        refused = _tri("70.3", race, self.SNAP, overrides=(edit,))["overrides"]["refused"]
        self.assertEqual([(r["rule"], r["value"], r["limit"]) for r in refused],
                         [("one_run_per_day", brick["date"],
                           "the plan already has a run that day (the brick run after the long ride)")])

    def test_a_calendar_run_keeps_the_calendar_words(self):
        snap = _snap(TODAY, RUN_KM, 16.0, lt=3.6, fixed=(pe.FixedSession(D(2028, 1, 8)),))   # a Saturday
        edit = pe.Override("long_run_day", week_start=D(2028, 1, 3), weekday=5)
        plan = pe.build_plan(pe.PlanInputs(race_date=D(2028, 3, 19), race_distance="half", overrides=(edit,)),
                             snap, what_if_runs=False)
        self.assertEqual([(r["rule"], r["limit"]) for r in plan["overrides"]["refused"]],
                         [("one_run_per_day", "a run is already on the calendar")])



class LongRideCheckAndWarningAgree(unittest.TestCase):
    """N10: a full's feasibility long_ride_min passed (0.6 x the leg's estimated duration) while long_short_of_race
    said in the same answer that the longest ride was under 0.8 x what the leg needs (at most the preset's longest
    ride): two bases, opposite answers."""

    def test_one_basis_for_both(self):
        for hours in (4, 6, 8):
            snap = pm.sample_snapshot(TODAY, RUN_KM, [hours] * 8, [4000] * 8)
            for preset, race in (("full", D(2028, 7, 2)), ("70.3", D(2028, 6, 4))):
                with self.subTest(hours=hours, preset=preset):
                    plan = _tri(preset, race, snap)
                    check = next(c for c in plan["feasibility"]["checks"] if c["id"] == "long_ride_min")
                    short = [x for x in plan["warnings"] if x["id"] == "long_short_of_race"
                             and x["detail"].startswith("the plan's longest bike session")]
                    self.assertEqual(check["ok"], not short, (check, short))

    def test_a_full_on_six_hours_a_week(self):
        snap = pm.sample_snapshot(TODAY, RUN_KM, [6] * 8, [4000] * 8)
        plan = _tri("full", D(2028, 7, 2), snap)
        check = next(c for c in plan["feasibility"]["checks"] if c["id"] == "long_ride_min")
        self.assertEqual((check["ok"], check["value"], check["limit"]), (False, 275, 288))
        self.assertIn("0.8 x what the race's bike leg needs (360 min", check["detail"])
        self.assertEqual(plan["feasibility"]["verdict"], "ambitious")



class RideSlotTooSmallGoesBackToTheRun(unittest.TestCase):
    """N1: a 70.3 with bike_quality 2 (brick on Wednesday, rides Tue/Wed/Thu/Sat/Sun): in the late base weeks the
    layout kept two quality-ride slots, the bike planner made the second one an easy ride (too small beside the
    long ride), and that reserved hard day still cost the run its threshold session (quality_reduced "no week
    layout fit") and cut the long ride for a quality ride that was not there."""

    SNAP = dataclasses.replace(pm.sample_snapshot(TODAY, RUN_KM, [4.0] * 8, [4000] * 8),
                               longest_ride_8w_s=pe.Seconds(3.5 * 3600))
    WEEKS = ["2028-01-03", "2028-01-10", "2028-01-24", "2028-01-31"]

    def _plan(self):
        return _tri("70.3", D(2028, 6, 4), self.SNAP, brick_day=2, bike_days=(1, 2, 3, 5, 6), bike_quality=2,
                    quality_given=("bike",))

    def test_the_run_gets_its_quality_session_on_the_freed_day(self):
        plan = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = {w["start"]: w for w in pe.plan_answer(plan)["weeks"]}
        for start in self.WEEKS:
            sessions = weeks[start]["sessions"]
            run_q = [s for s in sessions if (s.get("sport") or "run") == "run" and s["role"] in pe.QUALITY_ROLES]
            ride_q = [s for s in sessions if s.get("sport") == "bike" and s["role"] in ("sweetspot", "threshold",
                                                                                        "intervals")]
            self.assertEqual((len(run_q), len(ride_q)), (1, 1), start)
            self.assertGreaterEqual(weeks[start]["sports"]["bike"]["long"], 195, start)   # 155 before
        reduced = [x for x in plan["warnings"] if x["id"] == "quality_reduced" and " run " in x["detail"]]
        self.assertFalse(set(self.WEEKS) & {d for x in reduced for d in x["dates"]})

    def test_the_warnings_say_the_ride_count_given_is_not_kept(self):
        warnings = self._plan()["warnings"]
        held = next(x for x in warnings if x["id"] == "quality_too_small" and "layout first gave" in x["detail"])
        self.assertEqual(held["dates"], self.WEEKS)
        kept = next(x for x in warnings if x["id"] == "quality_not_kept")
        self.assertTrue(set(self.WEEKS) <= set(kept["dates"]), kept)


if __name__ == "__main__":
    unittest.main()
