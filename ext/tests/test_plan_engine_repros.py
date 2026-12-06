"""plan_engine: the defects an independent review proved (2026-11-25), each kept as a regression test.

Standard library only. One class per defect:

1. A long-run day that is a rest day (run Monday to Friday, rest at the weekend, the long run left on Sunday)
   planned 15 weeks without a long run, every invariant passing and feasibility "feasible".
2. A half marathon's race pace was clamped by the marathon's sanity band (0.85-0.96 x LT) while its feasibility
   accepts goals up to 1.02 x LT: a feasible 1:30 goal raced and trained at 4:20-4:28/km instead of 4:16.
3. The anchored bands broke rule 5: a threshold fast end faster than the 10K (even the 5K) pace where the
   0.91 x LT floor stopped the shift, intervals faster than the 3K equivalent behind it.
4. Reduce-only overrides on long-run days were refused (long_cap, long_step, easy_share): a sick athlete could
   not rest.
5. MP sessions without a pace target counted metres as seconds in the 80%-easy check.

From the 1.2.0 release-candidate review (2026-11-29):

6. A 5K or 10K race week: the 80%-easy check counted the A race's time while the invariant easy_share leaves
   the races out, so a race week whose only other run was the short sharpener (a blocked day took the easy
   run) failed easy_share and the plan got no commit token.
7. Rule 11's ceiling (a free day runs no more than without the blocked dates) removed the strides run that
   place_week's Q1-as-strides fallback put on a day the unblocked week leaves empty, and the warning
   q1_to_strides still named it.
8. A small 5K week (10-12 km a week, the default two quality sessions, each with 4 km of warm-up and cool-down)
   passed its target with the long run and both sessions; the week's cap dropped the long run whole before a
   quality session, and the weeks after grew from the smaller week, down to a peak under the athlete's km0.
9. The same cap with one quality session left: a 10K runner at 7-9 km a week whose long run is the whole week
   (the longest run of 8 weeks over long_share x target) got the long run dropped for a threshold session,
   which rule 4 then dropped (all hard time). The empty week grew the next ones from 0: 0 km normal weeks
   with every invariant passing; with B races and blocked dates only long_cap noticed.
10. A plan built on a Monday plans nothing on today, and the run today would have had counted as a shortfall:
    the weeks after grew from the smaller week 1 (a half on Mon/Wed/Sat at 30 km a week: week 2 at 30.2 km
    instead of 35.0), and with Monday the only run day every week after week 1 had a 0 km target.
11. Without a recorded long run (longest 0) the long runs started at 2 km (the +2 km step from 0) and stayed
    under the easy minimum; a week whose tiny long run left less than an easy run's minimum placed only that,
    a week whose only run was a quality session lost it to rule 4, and each such week grew the next ones from
    almost nothing: weekly km sank to 0 with every invariant passing.

From the re-review of the 1.2.0 fixes (2026-11-29):

12. Rule 2's floor (base_floor_of_km0) lifted the weeks above what their run days can hold when the shortfall
    was the easy-run cap or the run days, every week: a 10K runner at 61 km a week on 3 days lost every
    quality session of the build to the 80%-easy check (the doses grew with the lifted targets), and each
    deload (30.7 km, with a threshold session) was heavier than the build weeks around it (25.4 km).
13. A strides run that took Q1's place and that the ACWR cap later dropped was still named by q1_to_strides.
14. Rule 7 limited "the first long run after a B race" until a long run came after it; since a long run it holds
    under the 4 km easy minimum is not planned, none came for a runner of 5 km long runs, and the plan had no long
    run after the B race (42 of 2,000 plans of the review's generator, 0 on the candidate it reviewed).
15. A blocked date raised a later week: the week it emptied has no long run, so rule 3's gap held the next long
    run lower; when rule 7 then held that long run (or dropped it under 4 km) anyway, only the smaller cut was
    lost and the easy runs got the difference (a marathoner at 15 km a week: 18.9 -> 20.6 km three weeks later).

From the owner's second live test of 1.2.0 (2026-11-30):

16. A quality session the 80%-easy rule removed left its day empty in a week whose other days could not take
    its km (a blocked long-run day): about half the week's target.
17. The fix for 16 kept that easy run at its own km and capped it at every week's long run, so a week with no
    other easy run lost its leftover (which the easy run on a free day used to take) without a warning.
    long_moved (16's week) gave "to keep hard days apart" as the reason for a long run that left its blocked day,
    and stayed after a rest edit removed that long run.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
from test_plan_engine import GOLDEN, TODAY, _snap

D = dt.date


def _weeks(plan):
    return [w for w in plan["weeks"] if w["kind"] != "week0"]


def _sessions(plan):
    return {s["key"]: s for w in plan["weeks"] for s in w["sessions"]}


def _week_of(plan, day):
    return next(w for w in plan["weeks"] if w["start"] <= day.isoformat() <= w["end"])


def _band_of(plan, role):
    """(low, high) m/s of the first work step of the first session of `role`."""
    for w in plan["weeks"]:
        for s in w["sessions"]:
            if s["role"] != role:
                continue
            for st in _leaves(s["steps"]):
                if st["type"] == "interval" and "speed_mps" in st:
                    return tuple(st["speed_mps"])
    return None


def _leaves(steps):
    for st in steps:
        if st.get("type") == "repeat":
            yield from _leaves(st["steps"])
        else:
            yield st


# --- 1. the long-run day on a rest day -------------------------------------------------------------------------

WEEKDAY_RUNNER = _snap(TODAY, (38, 42, 36, 44, 40, 41, 39, 43), 22.0, lt=3.7)
WEEKDAY_INPUTS = pe.PlanInputs(race_date=D(2028, 3, 10), run_days=(0, 1, 2, 3, 4), rest_days=(5, 6), long_run_day=6)


class LongRunDayOnARestDay(unittest.TestCase):
    def setUp(self):
        self.plan = pe.build_plan(WEEKDAY_INPUTS, WEEKDAY_RUNNER, what_if_runs=False)

    def test_every_normal_week_has_a_long_run_on_the_nearest_run_day(self):
        self.assertTrue(self.plan["invariants"]["ok"], self.plan["invariants"]["failed"])
        late = WEEKDAY_INPUTS.race_date - dt.timedelta(days=21)
        normal = [w for w in _weeks(self.plan) if w["kind"] == "normal" and w["start"] < late.isoformat()]
        self.assertTrue(normal)
        for w in normal:
            longs = [s for s in w["sessions"] if s["role"] == "long"]
            self.assertEqual(len(longs), 1, w)
            # Friday: the run day nearest to Sunday (Monday is as near only across the week's end)
            self.assertEqual(longs[0]["weekday"], "fri", w)
        self.assertIsNotNone(self.plan["summary"]["peak_long_km"])
        self.assertGreaterEqual(self.plan["summary"]["peak_long_km"], 26.0)

    def test_one_warning_names_the_day_the_long_runs_go_on(self):
        ids = [w["id"] for w in self.plan["warnings"]]
        self.assertEqual(ids.count("long_run_day_not_a_run_day"), 1, ids)
        self.assertNotIn("long_dropped", ids)
        note = next(w for w in self.plan["warnings"] if w["id"] == "long_run_day_not_a_run_day")
        self.assertIn("sun", note["detail"])
        self.assertIn("fri", note["detail"])

    def test_no_long_run_on_a_rest_day_and_no_hard_days_touch(self):
        for w in self.plan["weeks"]:
            for s in w["sessions"]:
                if s["role"] not in ("race", "b_race"):
                    self.assertIn(s["weekday"], ("mon", "tue", "wed", "thu", "fri"), s)
        failed = {i["id"] for i in self.plan["invariants"]["failed"]}
        self.assertNotIn("no_adjacent_hard", failed)

    def test_a_plan_without_long_runs_in_its_normal_weeks_fails_an_invariant(self):
        weeks = self.plan["_check"]["weeks"]
        for w in weeks:
            if w.kind == "normal":
                w.sessions = [s for s in w.sessions if s.role != "long"]
        failed = {i["id"]: i["detail"] for i in pe.check_invariants(self.plan) if not i["ok"]}
        self.assertIn("long_cap", failed)
        self.assertIn("no long run in any normal week", failed["long_cap"])

    def test_a_week_whose_long_run_day_is_today_does_not_count_as_one_that_needed_a_long_run(self):
        # Repro (DEEP_EXAMPLES=2000, a half never plans more than a marathon): a half built on Monday 29 Nov with
        # the long run on Monday; the engine plans nothing on today, so week 1 has no long run, and it was the
        # only normal week 21+ days out: "no long run in any normal week" failed a plan that could not have one
        inputs = pe.PlanInputs(
            race_date=D(2027, 12, 20),
            race_distance="half",
            run_days=(0, 2, 3),
            rest_days=(1, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
        )
        snap = _snap(D(2027, 11, 29), [8.0] * 8, 5.0, predictions=(("marathon", 13200), ("half", 6300)))
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        first = _week_of(plan, D(2027, 11, 29))
        self.assertFalse([s for s in first["sessions"] if s["role"] == "long"])

    def test_feasibility_fails_a_plan_with_no_long_run(self):
        f = pe.feasibility(WEEKDAY_INPUTS, WEEKDAY_RUNNER, 15, 59.9, 0.0, 40.8)
        check = next(c for c in f["checks"] if c["id"] == "long_run_km")
        self.assertFalse(check["ok"])
        self.assertEqual(check["level"], "fail")
        self.assertEqual(f["verdict"], "unrealistic")
        # unknown (no plan could be built) is not "none planned": the check is left out
        f = pe.feasibility(WEEKDAY_INPUTS, WEEKDAY_RUNNER, 15, 59.9, None, 40.8)
        self.assertNotIn("long_run_km", [c["id"] for c in f["checks"]])

    def test_a_long_run_day_that_is_a_run_day_keeps_its_day(self):
        inputs = dataclasses.replace(WEEKDAY_INPUTS, long_run_day=4)
        plan = pe.build_plan(inputs, WEEKDAY_RUNNER, what_if_runs=False)
        self.assertNotIn("long_run_day_not_a_run_day", [w["id"] for w in plan["warnings"]])
        days = {s["weekday"] for w in plan["weeks"] for s in w["sessions"] if s["role"] == "long"}
        self.assertEqual(days, {"fri"})

    def test_ties_go_to_the_later_run_day(self):
        # run Tuesday, Thursday and Saturday, long run on Friday: Thursday and Saturday are as near
        inputs = pe.PlanInputs(race_date=D(2028, 3, 10), run_days=(1, 3, 5), rest_days=(0, 2, 4, 6), long_run_day=4)
        plan = pe.build_plan(inputs, WEEKDAY_RUNNER, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        late = inputs.race_date - dt.timedelta(days=21)
        days = [
            s["weekday"]
            for w in _weeks(plan)
            for s in w["sessions"]
            if s["role"] == "long" and w["kind"] == "normal" and s["date"] < late.isoformat()
        ]
        self.assertTrue(days)
        self.assertEqual(set(days), {"sat"})


# --- 2. the half marathon's race pace ----------------------------------------------------------------------------

HALF_RUNNER = _snap(
    TODAY,
    (40, 42, 38, 44, 41, 43, 40, 44),
    18.0,
    lt=3.95,
    predictions=(("half", 3600 + 31 * 60), ("10k", 41 * 60 + 30)),
)
HALF_INPUTS = pe.PlanInputs(race_date=D(2028, 3, 19), race_distance="half", goal_time_s=3600 + 30 * 60)


class HalfMarathonRacePace(unittest.TestCase):
    def test_a_feasible_goal_is_raced_and_trained_at_its_pace(self):
        plan = pe.build_plan(HALF_INPUTS, HALF_RUNNER, what_if_runs=False)
        self.assertEqual(plan["feasibility"]["verdict"], "feasible")
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        goal = 21097.5 / HALF_INPUTS.goal_time_s  # 4:16/km
        for role in ("race", "mp"):
            band = _band_of(plan, role)
            self.assertIsNotNone(band, role)
            self.assertLessEqual(band[0], goal + 0.001, (role, band))
            self.assertGreaterEqual(band[1], goal - 0.001, (role, band))
        self.assertEqual(plan["race"]["marathon_pace"], "4:16")
        self.assertNotIn("mp_clamped", [w["id"] for w in plan["warnings"]])

    def test_the_half_sanity_band_matches_its_feasibility(self):
        half = pe.RULES["by_distance"]["half"]["mp_of_lt_sanity"]
        f = pe.RULES["feasibility"]["half"]
        self.assertEqual(float(half[1]), float(f["max_goal_of_lt"]))
        self.assertLess(float(half[0]), float(f["corrected_of_lt"]))
        self.assertEqual(pe.by_distance(pe.RULES, "marathon", "mp_of_lt_sanity"), pe.RULES["mp_of_lt_sanity"])

    def test_a_half_goal_out_of_reach_races_at_the_corrected_goal(self):
        # 1.2.0 live test A6: a goal past the band (1.12 x LT) fails goal_vs_threshold; it was clamped to the band's
        # top (1.02 x LT, a pace neither the goal nor the corrected goal), now its sessions take the corrected goal
        warnings = []
        fast = dataclasses.replace(HALF_INPUTS, goal_time_s=3600 + 15 * 60)
        mp = pe.marathon_pace(fast, HALF_RUNNER, pe.RULES, warnings)
        corrected = pe.corrected_goal_s(fast, HALF_RUNNER, pe.rules_for(pe.RULES, fast))
        # the fastest goal that passes every goal check: 3% under the prediction 1:31 (1.02 x LT is faster), up
        # to the whole minute (app test 8g: it was the slower of the prediction and 0.97 x LT, 1:32:00)
        self.assertEqual(corrected, 3600 + 29 * 60)
        self.assertAlmostEqual(mp, 21097.5 / corrected, places=6)
        self.assertEqual([w["id"] for w in warnings], ["goal_beyond_feasible"])
        self.assertIn("half-marathon race-pace steps use the corrected goal 1:29:00", warnings[0]["detail"])


class UnreachableShortRaceGoal(unittest.TestCase):
    """1.2.0 live test A6: a 5K goal far beyond feasibility (unrealistic, corrected goal 0:21:00) raced its race
    step at 110% of LT, neither the goal nor the corrected goal, and its warnings spoke of MP sessions a 5K does
    not have, and said they keep the goal pace."""

    def test_a_5k_goal_out_of_reach_races_at_the_corrected_goal(self):
        snap = _snap(TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 14.0, lt=4.2, predictions=(("5k", 20 * 60 + 15),))
        inputs = pe.PlanInputs(race_date=D(2028, 2, 13), race_distance="5k", goal_time_s=17 * 60)
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        f = plan["feasibility"]
        self.assertEqual(f["verdict"], "unrealistic")
        corrected = f["corrected_goal_s"]
        # 3% under the prediction (slower than 1.10 x LT), up to the whole minute (app test 8g: the prediction,
        # 0:21:00)
        self.assertEqual(corrected, 20 * 60)
        race = next(s for w in plan["weeks"] for s in w["sessions"] if s["role"] == "race")
        lo, hi = race["steps"][0]["speed_mps"]
        self.assertLessEqual(lo, 5000.0 / corrected + 1e-9)
        self.assertGreaterEqual(hi, 5000.0 / corrected - 1e-9)
        self.assertEqual(plan["race"]["race_pace"], pe.pace_text(5000.0 / corrected))
        ids = [w["id"] for w in plan["warnings"]]
        self.assertNotIn("mp_clamped", ids)
        text = next(w["detail"] for w in plan["warnings"] if w["id"] == "goal_beyond_feasible")
        self.assertIn("5K race-pace steps use the corrected goal 0:20:00 (4:00/km)", text)
        self.assertNotIn("MP sessions", text)
        # every pace warning names the race's own steps
        names = {
            d: pe.race_pace_sessions(pe.PlanInputs(race_date=D(2028, 2, 13), race_distance=d))
            for d in ("5k", "10k", "half", "marathon")
        }
        self.assertEqual(
            names,
            {
                "5k": "5K race-pace steps",
                "10k": "10K race-pace steps",
                "half": "half-marathon race-pace steps",
                "marathon": "MP sessions",
            },
        )
        custom = pe.PlanInputs(race_date=D(2028, 2, 13), race_distance="custom", distance_m=15000.0)
        self.assertEqual(pe.race_pace_sessions(custom), "15.0 km race-pace steps")


# --- 3. the anchored bands against rule 5 -------------------------------------------------------------------------


def _anchor_case(lt, t5):
    snap = _snap(TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 20.0, lt=lt, predictions=(("5k", t5),))
    return snap, pe.build_plan(pe.PlanInputs(race_date=D(2028, 3, 10)), snap, what_if_runs=False)


class AnchoredBandsKeepRule5(unittest.TestCase):
    CASES = ((4.17, 25 * 60), (4.0, 22 * 60), (3.9, 22 * 60 + 30))  # LT 4:00, 4:10, 4:16; 5K 5:00, 4:24, 4:30

    def test_threshold_never_faster_than_10k_and_intervals_never_faster_than_3k(self):
        for lt, t5 in self.CASES:
            with self.subTest(lt=lt, t5=t5):
                snap, plan = _anchor_case(lt, t5)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                paces = plan["_check"]["ctx"].paces
                v5 = 5000.0 / t5
                v10 = pe.riegel_speed(v5, 5000.0, 10000.0, 1.06)
                v3 = pe.riegel_speed(v5, 5000.0, 3000.0, 1.06)
                thr, itv = paces.band("threshold"), paces.band("intervals")
                self.assertLessEqual(thr[1], v10 + 0.0005, pe.band_text(thr))
                self.assertLess(thr[0], thr[1])
                self.assertLessEqual(itv[1], v3 + 0.0005, pe.band_text(itv))
                self.assertGreaterEqual(itv[0], v5 - 0.0005, pe.band_text(itv))
                self.assertGreaterEqual(itv[0], thr[1] - 0.0005)

    def test_the_conflict_with_the_floor_warns(self):
        # LT 4:10/km, 5K 4:24/km: the 10K pace (4:35) is under 0.91 x LT, the floor that keeps the band hard
        _snap_, plan = _anchor_case(4.0, 22 * 60)
        warns = [w for w in plan["warnings"] if w["id"] == "threshold_anchor_conflict"]
        self.assertEqual(len(warns), 1, plan["warnings"])
        self.assertIn("10K", warns[0]["detail"])
        self.assertEqual(_band_of(plan, "threshold"), plan["_check"]["ctx"].paces.band("threshold"))

    def test_a_10k_pace_just_under_the_shifted_band_narrows_it_to_the_floor(self):
        lt = pe.MetersPerSecond(4.0)
        v10 = 0.95 * lt  # the 0.97-1.03 band shifted to the 10K pace would end at 0.895 x LT, under 0.91
        snap = _snap(TODAY, (40,) * 8, 20.0, lt=4.0, predictions=(("10k", int(round(10000 / v10))),))
        warnings = []
        lo, hi = pe.anchored_bands(lt, snap, pe.RULES, warnings)["threshold"]
        self.assertLessEqual(hi, 10000 / int(round(10000 / v10)) + 1e-9)
        self.assertAlmostEqual(lo, 0.91 * lt, places=6)
        self.assertEqual([w["id"] for w in warnings], ["threshold_anchor_conflict"])

    def test_no_conflict_no_warning(self):
        lt = pe.MetersPerSecond(1000.0 / 280.0)  # LT 4:40, 5K 23:00, 10K 48:00
        snap = _snap(TODAY, (40,) * 8, 20.0, lt=lt, predictions=(("5k", 1380), ("10k", 2880)))
        warnings = []
        pe.anchored_bands(lt, snap, pe.RULES, warnings)
        self.assertEqual(warnings, [])


# --- 4. reduce-only overrides on long-run days ---------------------------------------------------------------------


def _g(name, *overrides):
    case = GOLDEN[name]
    return pe.build_plan(
        dataclasses.replace(case["inputs"], overrides=tuple(overrides)), case["snapshot"], what_if_runs=False
    )


class ReduceOnlyOverridesOnLongRuns(unittest.TestCase):
    def assert_applied(self, plan, n=1):
        self.assertEqual(plan["overrides"]["refused"], [])
        self.assertEqual(len(plan["overrides"]["applied"]), n)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_g4_long_run_can_be_rested_eased_or_capped(self):
        day = D(2027, 12, 12)  # G4 week 2's long run, 27.9 km
        base = _sessions(_g("G4"))
        key = next(k for k, s in base.items() if s["date"] == day.isoformat())
        for o in (
            pe.Override("easy", date=day),
            pe.Override("cap_long", date=day, km=20.0),
            pe.Override("cap_km", date=day, km=20.0),
            pe.Override("rest", date=day),
            pe.Override("cap_week_km", week_start=D(2027, 12, 6), km=0.0),
        ):
            with self.subTest(edit=o.echo()):
                plan = _g("G4", o)
                self.assert_applied(plan)
                now = _sessions(plan)
                self.assertTrue(key not in now or now[key]["km"] <= base[key]["km"])
                # the later weeks are as planned: the long run reduced by an override is not the step reference
                for k, s in base.items():
                    if s["date"] > "2027-12-12":
                        self.assertEqual(now[k], s, k)
                if o.kind in ("rest", "cap_week_km", "easy", "cap_long", "cap_km"):
                    relaxed = [w for w in plan["warnings"] if w["id"] == "override_relaxed"]
                    self.assertTrue(relaxed, plan["warnings"])
                    self.assertEqual(relaxed[0]["dates"], ["2027-12-06", "2027-12-12"])
                    self.assertIn("long_step", relaxed[0]["detail"])

    def test_g1_rest_and_cap_long_on_a_long_run_day_apply_with_a_warning(self):
        for o in (pe.Override("rest", date=D(2028, 1, 23)), pe.Override("cap_long", date=D(2028, 2, 13), km=16.0)):
            with self.subTest(edit=o.echo()):
                plan = _g("G1", o)
                self.assert_applied(plan)
                w = _week_of(plan, o.date)
                relaxed = [x for x in plan["warnings"] if x["id"] == "override_relaxed"]
                self.assertEqual([x["dates"] for x in relaxed], [[w["start"], w["end"]]])
                self.assertIn("easy_share", relaxed[0]["detail"])

    def test_still_refused_when_the_b_race_limit_follows_the_plan_as_it_is(self):
        # rule 7: the first long run after a half-distance triathlon is at most 0.75 x the last one before it,
        # so shortening the one before is refused until that one is capped first
        plan = _g("G1", pe.Override("cap_long", date=D(2028, 1, 23), km=15.0))
        self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], ["b_windows"])
        plan = _g(
            "G1",
            pe.Override("cap_long", date=D(2028, 2, 6), km=11.2),
            pe.Override("cap_long", date=D(2028, 1, 23), km=15.0),
        )
        self.assert_applied(plan, 2)

    def test_still_refused_when_it_raises_load(self):
        plan = _g("G4", pe.Override("cap_long", date=D(2027, 12, 12), km=29.0))
        self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], ["raises_load"])

    def test_the_week_after_steps_from_the_long_run_as_built(self):
        plan = _g("G4", pe.Override("cap_long", date=D(2027, 12, 12), km=12.0))
        self.assert_applied(plan)
        longs = [(w["start"], w["long_km"]) for w in _weeks(plan)][:3]
        self.assertEqual(longs, [("2027-11-29", 25.9), ("2027-12-06", 12.0), ("2027-12-13", 29.9)])
        # the invariant recounts it: the reduced long run counts as built for the step and the cap
        failed = [i for i in pe.check_invariants(plan) if not i["ok"]]
        self.assertEqual(failed, [])

    def test_a_move_that_breaks_hard_day_spacing_is_still_refused(self):
        base = _g("G4")
        w = next(
            x
            for x in _weeks(base)
            if any(s["role"] in pe.QUALITY_ROLES for s in x["sessions"])
            and any(s["role"] == "long" for s in x["sessions"])
        )
        q = next(s for s in w["sessions"] if s["role"] in pe.QUALITY_ROLES)
        long_day = D.fromisoformat(next(s["date"] for s in w["sessions"] if s["role"] == "long"))
        # the quality session swapped with the easy run the day before the long run
        plan = _g("G4", pe.Override("swap", date=D.fromisoformat(q["date"]), date_b=long_day - dt.timedelta(days=1)))
        self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], ["no_adjacent_hard"])


# --- 5. MP sessions without a pace target --------------------------------------------------------------------------


class MarathonPaceSessionsWithoutATarget(unittest.TestCase):
    def setUp(self):
        self.plan = pe.build_plan(pe.PlanInputs(race_date=D(2028, 3, 10)), WEEKDAY_RUNNER, what_if_runs=False)
        self.weeks, self.ctx = self.plan["_check"]["weeks"], self.plan["_check"]["ctx"]

    def test_their_work_counts_in_seconds(self):
        paces = self.ctx.paces
        self.assertIsNone(paces.mp)
        self.assertIn("marathon_pace", self.plan["missing"])
        mps = [s for w in self.weeks for s in w.sessions if s.role == "mp"]
        self.assertTrue(mps)
        # the estimate is feasibility's corrected goal: 0.93 x LT for a marathon
        speed = 0.93 * 3.7
        for s in mps:
            work = sum(st.value for st in pe._leaves(s.steps) if st.kind == "interval")
            hard, total = pe.hard_seconds(s, paces)
            self.assertAlmostEqual(hard, work / speed, delta=work / speed * 0.02)
            self.assertLess(hard, total)

    def test_they_are_not_held_at_the_minimum_by_a_unit_mix_up(self):
        works = [
            sum(st.value for st in pe._leaves(s.steps) if st.kind == "interval")
            for w in self.weeks
            if w.kind == "normal"
            for s in w.sessions
            if s.role == "mp"
        ]
        self.assertTrue(works)
        self.assertGreater(max(works), 3000.0)
        self.assertTrue(self.plan["invariants"]["ok"], self.plan["invariants"]["failed"])


# --- 6. the 80%-easy check in a 5K or 10K race week ----------------------------------------------------------------


class RaceWeekEasyShare(unittest.TestCase):
    SNAP = _snap(D(2026, 11, 25), (25,) * 8, 8.75, lt=3.4, predictions=(("5k", 1440), ("10k", 3000)), runs=3)

    def _plan(self, blocked=(), distance="10k", run_days=(1, 3, 6)):
        inp = pe.PlanInputs(
            race_date=D(2027, 2, 28),
            race_distance=distance,
            run_days=run_days,
            rest_days=tuple(d for d in range(7) if d not in run_days),
            long_run_day=6,
            quality_per_week=1,
            blocked_dates=blocked,
        )
        return pe.build_plan(inp, self.SNAP, what_if_runs=False)

    def test_a_blocked_day_in_race_week_keeps_the_plan_committable(self):
        # Tue/Thu/Sun, the race on Sunday and Thursday blocked: the race week was a 6.5 km threshold_short and
        # the race, 74% easy without the race, so invariants.ok was false
        plan = self._plan(blocked=(D(2027, 2, 25),))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        race_week = _week_of(plan, D(2027, 2, 28))
        self.assertEqual(
            [(s["date"], s["role"]) for s in race_week["sessions"]], [("2027-02-23", "strides"), ("2027-02-28", "race")]
        )
        warn = [w for w in plan["warnings"] if w["id"] == "quality_dropped_easy_share"]
        self.assertEqual([w["dates"] for w in warn], [["2027-02-23"]])
        self.assertIn("became strides", warn[0]["detail"])

    def test_engine_and_invariant_count_the_same_sessions(self):
        for blocked in ((), (D(2027, 2, 23),), (D(2027, 2, 25),)):
            for distance in ("5k", "10k"):
                for run_days in ((1, 3, 6), (1, 5), (2, 6)):
                    with self.subTest(blocked=blocked, distance=distance, run_days=run_days):
                        plan = self._plan(blocked, distance, run_days)
                        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                        ctx = plan["_check"]["ctx"]
                        for w in plan["_check"]["weeks"]:
                            self.assertTrue(pe._easy_share_ok(w.sessions, ctx), w.number)

    def test_without_the_blocked_day_the_sharpener_stays(self):
        plan = self._plan()
        race_week = _week_of(plan, D(2027, 2, 28))
        self.assertIn("threshold", [s["role"] for s in race_week["sessions"]])
        self.assertNotIn("quality_dropped_easy_share", [w["id"] for w in plan["warnings"]])


# --- 7. q1_to_strides names only a strides run the plan has ------------------------------------------------------


class QualityToStridesWarningIsTruthful(unittest.TestCase):
    TRIP = tuple(D(2027, 1, 20) + dt.timedelta(days=k) for k in range(10))  # Wed 20 to Fri 29 January
    RACE = D(2027, 3, 7)

    def _plan(self, race=RACE, week_km=30):
        snap = _snap(
            D(2026, 11, 25),
            (week_km,) * 8,
            0.4 * week_km,
            lt=3.4,
            predictions=(("half", 6300), ("marathon", 13200)),
            runs=5,
        )
        inp = pe.PlanInputs(
            race_date=race,
            race_distance="half",
            run_days=(1, 2, 3, 5, 6),
            rest_days=(0, 4),
            long_run_day=6,
            blocked_dates=self.TRIP,
        )
        return pe.build_plan(inp, snap, what_if_runs=False)

    def test_the_week_after_a_trip_warns_q1_dropped(self):
        # the week of 25 January runs only on Saturday and Sunday: the long run on Sunday, Q1 as strides on
        # Saturday, which runs nothing without the trip, so rule 11 leaves it empty
        plan = self._plan()
        week = _week_of(plan, D(2027, 1, 25))
        self.assertEqual([s["role"] for s in week["sessions"]], ["long"])
        dates = [week["start"], week["end"]]
        ids = [w["id"] for w in plan["warnings"] if w["dates"] == dates]
        self.assertIn("q1_dropped", ids)
        self.assertNotIn("q1_to_strides", ids)

    def test_every_q1_to_strides_week_has_a_strides_run(self):
        for race in (D(2027, 3, 7), D(2027, 3, 21), D(2027, 4, 11)):
            for week_km in (28, 34, 40):
                with self.subTest(race=race, week_km=week_km):
                    plan = self._plan(race, week_km)
                    for w in plan["warnings"]:
                        if w["id"] == "q1_to_strides":
                            week = _week_of(plan, D.fromisoformat(w["dates"][0]))
                            self.assertIn("strides", [s["role"] for s in week["sessions"]], w)
                        elif w["id"] == "q1_dropped":
                            week = _week_of(plan, D.fromisoformat(w["dates"][0]))
                            self.assertNotIn("strides", [s["role"] for s in week["sessions"]], w)


# --- 8. a small 5K week keeps its long run -------------------------------------------------------------------------


class SmallWeekKeepsItsLongRun(unittest.TestCase):
    # 10 km a week (12 before round 5: its deload then planned 5.8 of 9.8 km, a long run and no easy run, and the
    # weeks after grew from that; the long run now yields to an easy run there, and those weeks hold both sessions)
    SNAP = _snap(D(2026, 11, 29), (10,) * 8, 4.8, lt=3.0, predictions=(("5k", 1680),), runs=4)

    def _plan(self, quality):
        inp = pe.PlanInputs(
            race_date=D(2027, 1, 31),
            race_distance="5k",
            run_days=(1, 3, 5, 6),
            rest_days=(0, 2, 4),
            long_run_day=6,
            quality_per_week=quality,
        )
        return pe.build_plan(inp, self.SNAP, what_if_runs=False)

    def test_the_second_quality_session_goes_before_the_long_run(self):
        plan = self._plan(2)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = _week_of(plan, D(2026, 12, 28))  # target 13.6 km: was intervals + threshold, no long run
        self.assertEqual([s["role"] for s in week["sessions"]], ["intervals", "long"])
        self.assertIn(["2026-12-31"], [w["dates"] for w in plan["warnings"] if w["id"] == "quality_too_small"])

    def test_the_weeks_after_do_not_shrink_below_km0(self):
        two, one = self._plan(2), self._plan(1)
        normal = [w for w in two["_check"]["weeks"] if w.kind == "normal"]
        self.assertGreaterEqual(min(float(w.target) for w in normal), 10000.0)
        # with room for one session only, the default two plan the weeks the one-session plan does
        self.assertEqual([w["target_km"] for w in two["weeks"]], [w["target_km"] for w in one["weeks"]])

    def test_only_the_small_week_as_built_changes_the_order(self):
        # the cap_week_km override and plan_review's cap (which a rebuild repeats) still cut the long run first
        plan = self._plan(2)
        ctx = plan["_check"]["ctx"]
        built = next(w for w in plan["_check"]["weeks"] if w.start == D(2026, 12, 28))
        day = D(2026, 12, 31)
        threshold = pe.make_session(
            pe.session_key(day),
            day,
            "threshold",
            pe.Meters(0.0),
            ctx.paces,
            ctx.rules,
            pe.quality_work("threshold", built.target, ctx.rules),
        )
        sessions = sorted(built.sessions + [threshold], key=lambda s: s.date)
        self.assertEqual([s.role for s in sessions], ["intervals", "threshold", "long"])
        limit = pe.Meters(sum(s.distance for s in sessions if s.role != "long"))
        for keep_long, roles in ((False, ["intervals", "threshold"]), (True, ["intervals", "long"])):
            week = dataclasses.replace(built, sessions=list(sessions))
            pe._cap_week(week, limit, ctx, keep_long=keep_long)
            self.assertEqual([s.role for s in week.sessions], roles, keep_long)


# --- 9. a small week never ends empty, nor the weeks after it ------------------------------------------------------


class SmallWeekNeverEndsEmpty(unittest.TestCase):
    TODAY = D(2026, 12, 1)

    def _snap(self, weeks_km, predictions=(("half", 8515),)):
        return pe.Snapshot(
            today=self.TODAY,
            week_m=tuple(k * 1000.0 for k in weeks_km),
            week_runs=(5,) * 8,
            longest_run_8w_m=12000.0,
            lt_speed_mps=None,
            prediction_s=predictions,
        )

    def _low_volume_10k(self):
        inp = pe.PlanInputs(
            race_date=D(2027, 1, 26),
            race_distance="10k",
            run_days=(1, 2, 4, 5, 6),
            rest_days=(0, 3),
            long_run_day=1,
            quality_per_week=1,
            long_share=0.6,
        )
        return pe.build_plan(inp, self._snap((7,) * 8), what_if_runs=False)

    def test_a_low_volume_10k_keeps_its_weeks(self):
        plan = self._low_volume_10k()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = [w for w in plan["_check"]["weeks"] if w.kind != "week0"]
        # rc-1.2.0: weeks 3-6 empty, targets 8.8, 0, 0, 0 km
        for w in weeks[:-1]:
            self.assertGreater(float(w.target), 6000.0, w.number)
            self.assertIn("long", [s.role for s in w.sessions], w.number)
        self.assertEqual([(s.date, s.role) for s in weeks[2].sessions], [(D(2026, 12, 22), "long")])
        self.assertIn(["2026-12-25"], [w["dates"] for w in plan["warnings"] if w["id"] == "quality_too_small"])

    def test_fuzz_case_with_b_races_and_blocked_days(self):
        # review fuzz seed 17 case 920: long_cap "no long run in any normal week ... (2 weeks)", weeks 4-6 at 0 km
        inp = pe.PlanInputs(
            race_date=D(2027, 1, 12),
            race_distance="10k",
            goal_time_s=4354,
            b_races=(pe.BRace(D(2026, 12, 5), "tri_olympic"), pe.BRace(D(2026, 12, 15), "bike")),
            run_days=(1, 2, 4, 5, 6),
            rest_days=(0, 3),
            long_run_day=1,
            quality_per_week=2,
            max_long_km=16.0,
            long_share=0.6,
            blocked_dates=tuple(D(2026, 12, d) for d in (2, 3, 9, 11, 13, 15)),
        )
        snap = self._snap((8.7, 9.9, 9.6, 9.6, 8.5, 9.1, 7.9, 6.1), (("half", 8515), ("marathon", 9067)))
        plan = pe.build_plan(inp, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        later = [w for w in plan["_check"]["weeks"] if w.kind in ("normal", "taper")]
        self.assertEqual(len(later), 3)
        for w in later:
            self.assertGreater(float(w.target), 6000.0, w.number)
            self.assertIn("long", [s.role for s in w.sessions], w.number)

    def test_long_cap_names_the_distance_s_own_window(self):
        # a 10K counts its normal weeks 14 or more days out (late_long_days), and the problem text says so
        plan = self._low_volume_10k()
        for w in plan["_check"]["weeks"]:
            w.sessions = [s for s in w.sessions if s.role != "long"]
        long_cap = next(i for i in pe._invariant_problems(plan) if i["id"] == "long_cap")
        self.assertFalse(long_cap["ok"])
        self.assertIn("no long run in any normal week 14 or more days before the race", long_cap["detail"])


# --- 10. today's run day is not a shortfall -----------------------------------------------------------------------


class TodayIsNotAShortfall(unittest.TestCase):
    MONDAY = D(2026, 11, 23)
    SNAP = pe.Snapshot(
        today=MONDAY,
        week_m=(30000.0,) * 8,
        week_runs=(3,) * 8,
        longest_run_8w_m=14000.0,
        lt_speed_mps=pe.MetersPerSecond(3.4),
        prediction_s=(("half", 6300),),
    )

    def _inputs(self, run_days, long_day):
        return pe.PlanInputs(
            race_date=D(2027, 3, 7),
            race_distance="half",
            run_days=run_days,
            rest_days=tuple(d for d in range(7) if d not in run_days),
            long_run_day=long_day,
        )

    def _targets(self, plan):
        return [round(float(w.target) / 1000, 1) for w in plan["_check"]["weeks"]]

    def test_week_2_grows_from_the_whole_week_1(self):
        plan = pe.build_plan(self._inputs((0, 2, 5), 5), self.SNAP, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse([s for w in plan["weeks"] for s in w["sessions"] if s["date"] == self.MONDAY.isoformat()])
        self.assertEqual(self._targets(plan)[:3], [32.4, 35.0, 37.8])  # rc-1.2.0: 32.4, 30.2, 32.6

    def test_a_monday_only_plan_is_not_zero(self):
        plan = pe.build_plan(self._inputs((0,), 0), self.SNAP, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        normal = [w for w in plan["_check"]["weeks"] if w.kind == "normal"]
        self.assertGreater(min(float(w.target) for w in normal), 10000.0)  # rc-1.2.0: 0 km from week 2

    def test_a_rebuild_the_next_day_keeps_the_weeks(self):
        import plan_tools as pt

        inputs = self._inputs((0, 2, 5), 5)
        plan = pe.build_plan(inputs, self.SNAP, what_if_runs=False)
        body = dict(pe.plan_answer(plan), basis=pe.plan_basis(plan))
        again = pt.build_rebuilt(inputs, dataclasses.replace(self.SNAP, today=self.MONDAY + dt.timedelta(days=1)), body)
        self.assertEqual(pe.plan_answer(again)["weeks"], body["weeks"])


# --- 11. the weekly km and the long runs never collapse -------------------------------------------------------------


class WeeklyKmNeverCollapse(unittest.TestCase):
    def _check(self, plan):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        ctx = plan["_check"]["ctx"]
        weeks = plan["_check"]["weeks"]
        for w in weeks:
            if w.kind == "normal":
                self.assertGreaterEqual(float(w.target), 0.78 * float(ctx.km0) - 1.0, w.number)
            for s in w.sessions:
                if s.role == "long":
                    self.assertGreaterEqual(float(s.distance), 4000.0, (w.number, s.date))
        return weeks

    def test_no_recorded_long_run(self):
        # review fuzz 11:115 (no load data): rc-1.2.0 planned long runs of 2.0, 1.4, ... 0.1 km and targets to 0
        snap = pe.Snapshot(
            today=D(2026, 11, 29),
            week_m=(5484.0, 5753.0, 7175.0, 5672.0, 7645.0, 0.0, 5983.0, 8976.0),
            week_runs=(1,) * 8,
            longest_run_8w_m=0.0,
            lt_speed_mps=pe.MetersPerSecond(3.0),
            prediction_s=(("5k", 1087), ("10k", 3275), ("marathon", 8889)),
        )
        inp = pe.PlanInputs(
            race_date=D(2027, 5, 10),
            race_distance="custom",
            distance_m=30000.0,
            b_races=(pe.BRace(D(2026, 12, 21), "bike"), pe.BRace(D(2027, 3, 1), "bike")),
            run_days=(0, 1, 3, 4, 5, 6),
            rest_days=(2,),
            long_run_day=4,
            quality_per_week=1,
            max_long_km=10.0,
            long_share=0.5,
        )
        weeks = self._check(pe.build_plan(inp, snap, what_if_runs=False))
        self.assertTrue(any(s.role == "long" for w in weeks for s in w.sessions))

    def test_a_week_whose_only_run_is_a_quality_session_keeps_a_run(self):
        # review fuzz 11:641 (no load data): Monday the only run day; rc-1.2.0 dropped the week's only run (a
        # quality session, all hard time) and the targets sank to 0
        snap = pe.Snapshot(
            today=D(2026, 11, 30),
            week_m=(13837.0, 13121.0, 15131.0, 14828.0, 13883.0, 0.0, 7977.0, 12585.0),
            week_runs=(1,) * 8,
            longest_run_8w_m=0.0,
            prediction_s=(("5k", 1875), ("half", 4867)),
        )
        inp = pe.PlanInputs(
            race_date=D(2027, 1, 23),
            race_distance="custom",
            distance_m=42195.0,
            b_races=(pe.BRace(D(2026, 12, 11), "tri_olympic"), pe.BRace(D(2026, 12, 14), "tri_sprint")),
            run_days=(0,),
            rest_days=(1, 2, 3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=2,
            max_long_km=16.0,
            long_share=0.35,
            blocked_dates=(D(2027, 1, 20),),
        )
        plan = pe.build_plan(inp, snap, what_if_runs=False)
        weeks = self._check(plan)
        ctx = plan["_check"]["ctx"]
        for w in weeks:
            if w.kind == "normal" and not pe.closed_days(w, ctx):  # week 1 starts today, its only run day
                self.assertTrue([s for s in w.sessions if s.counts], w.number)

    def test_the_invariants_catch_a_collapse(self):
        snap = TodayIsNotAShortfall.SNAP
        inp = pe.PlanInputs(
            race_date=D(2027, 3, 7), race_distance="half", run_days=(1, 3, 5, 6), rest_days=(0, 2, 4), long_run_day=6
        )
        plan = pe.build_plan(inp, dataclasses.replace(snap, today=D(2026, 11, 25)), what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        normal = [w for w in plan["_check"]["weeks"] if w.kind == "normal"]
        normal[2].target = pe.Meters(0.0)
        long_s = next(s for s in normal[1].sessions if s.role == "long")
        normal[1].sessions[normal[1].sessions.index(long_s)] = dataclasses.replace(long_s, distance=pe.Meters(3000.0))
        found = {i["id"]: i.get("problems", []) for i in pe._invariant_problems(plan)}
        self.assertIn(f"week {normal[2].number}: a 0 km target (the weekly km collapsed)", found["growth_cap"])
        self.assertIn(f"week {normal[1].number}: long 3.0 km under the easy minimum 4.0 km", found["long_cap"])

    def test_a_week_rule_7_empties_is_no_shortfall(self):
        # review fuzz 11:635 (one run day, a 5 km long run): rule 7 held the long run before a sprint triathlon
        # under the easy minimum, the week kept nothing, and with rule 2's floor no higher than what such a week
        # holds the weeks after it grew from that: 0 km targets from March on. Rule 7 now leaves one easy run
        # of the minimum and counts the rest as its cut.
        snap = _snap(D(2026, 12, 4), (11.4, 14.0, 8.1, 7.4, 14.1, 15.2, 7.8, 12.2), 5.0, lt=2.6, runs=2)
        inp = pe.PlanInputs(
            race_date=D(2027, 5, 13),
            race_distance="custom",
            distance_m=30000.0,
            b_races=(pe.BRace(D(2027, 1, 29), "tri_sprint"), pe.BRace(D(2027, 2, 10), "tri_full")),
            run_days=(3,),
            rest_days=(0, 1, 2, 4, 5, 6),
            long_run_day=3,
            quality_per_week=2,
            max_long_km=10.0,
            long_share=0.2,
        )
        plan = pe.build_plan(inp, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = next(w for w in plan["_check"]["weeks"] if w.start == D(2027, 1, 18))
        self.assertEqual([(s.role, float(s.distance)) for s in week.sessions if s.counts], [("easy", 4000.0)])
        normal = [w for w in plan["_check"]["weeks"] if w.kind == "normal"]
        self.assertTrue(all(w.target >= 5000.0 for w in normal), [float(w.target) for w in normal])


# --- 12. rule 2's floor never lifts a week above what its run days hold ---------------------------------------------


class FloorKeepsTheWeekItsRunDaysHold(unittest.TestCase):
    # the re-review's case: a 10K at about 61 km a week on Mon/Wed/Fri, the long run on Friday
    SNAP = _snap(
        D(2026, 12, 6),
        (56.2, 59.0, 70.7, 70.2, 71.9, 56.2, 61.6, 53.2),
        22.0,
        lt=3.2,
        predictions=(("5k", 1471), ("marathon", 10781)),
        runs=3,
    )
    INP = pe.PlanInputs(
        race_date=D(2027, 5, 22), race_distance="10k", run_days=(0, 2, 4), rest_days=(1, 3, 5, 6), long_run_day=4
    )

    def test_the_build_keeps_its_quality_and_deloads_stay_lighter(self):
        plan = pe.build_plan(self.INP, self.SNAP, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = plan["_check"]["weeks"]
        build = [w for w in weeks if w.kind == "normal" and w.phase in ("build", "peak")]
        self.assertTrue(build)
        for w in build:  # rc-1.2.0-fixes: easy 11.3 | long 14.1 every week, both sessions dropped
            self.assertEqual(sum(1 for s in w.sessions if s.role in pe.QUALITY_ROLES), 2, w.start)
        self.assertNotIn("quality_dropped_easy_share", [x["id"] for x in plan["warnings"]])
        last = None
        for w in weeks:
            p = sum(s.distance for s in w.sessions if s.counts)
            if w.kind == "normal":
                last = p
            elif w.kind in ("deload", "taper") and last is not None:  # rc-1.2.0-fixes: 30.7 km after 25.4 km
                self.assertLess(p, last, w.start)

    def test_the_invariants_catch_a_deload_above_the_week_before(self):
        plan = pe.build_plan(self.INP, self.SNAP, what_if_runs=False)
        weeks = [w for w in plan["_check"]["weeks"] if w.kind != "week0"]
        i = next(k for k, w in enumerate(weeks) if w.kind == "deload" and weeks[k - 1].kind == "normal")
        deload, before = weeks[i], weeks[i - 1]
        got = sum(s.distance for s in before.sessions if s.counts)
        long_s = next(s for s in deload.sessions if s.role == "long")
        extra = got - sum(s.distance for s in deload.sessions if s.counts) + 2000.0
        deload.sessions[deload.sessions.index(long_s)] = dataclasses.replace(long_s, distance=long_s.distance + extra)
        found = {f["id"]: f.get("problems", []) for f in pe._invariant_problems(plan)}
        self.assertTrue(
            any("as placed" in p and p.startswith(f"week {deload.number}:") for p in found["deload_depth"]),
            found["deload_depth"],
        )


# --- 13. q1_to_strides after the ACWR cap ----------------------------------------------------------------------------


class QualityToStridesAfterTheCap(unittest.TestCase):
    def test_a_strides_run_the_cap_dropped_is_not_named(self):
        # review fuzz 1:21: the taper week's strides run (Q1's place) is dropped by the ACWR cap. The second B race
        # was a bike race; since rule 7 holds no long run before a B race without a run (1.2.0), the cap no longer
        # drops the strides run there, so an olympic triathlon B race (it has a run) keeps the case
        snap = _snap(
            D(2026, 12, 2),
            (19.4, 24.0, 18.0, 17.8, 18.1, 19.2, 22.6, 18.8),
            4.9,
            lt=3.6,
            predictions=(("5k", 1438), ("half", 6383)),
            runs=4,
            loads={},
        )
        trip = tuple(D(2026, 12, 20) + dt.timedelta(days=k) for k in range(7))
        inp = pe.PlanInputs(
            race_date=D(2027, 3, 13),
            race_distance="10k",
            b_races=(pe.BRace(D(2027, 1, 13), "tri_sprint"), pe.BRace(D(2027, 2, 28), "tri_olympic")),
            run_days=(0, 1, 4, 5),
            rest_days=(2, 3, 6),
            long_run_day=4,
            blocked_dates=(D(2026, 12, 7),) + trip + (D(2027, 1, 7), D(2027, 2, 16)),
        )
        plan = pe.build_plan(inp, snap, what_if_runs=False)
        week = _week_of(plan, D(2027, 3, 1))
        self.assertNotIn("strides", [s["role"] for s in week["sessions"]])
        self.assertIn(
            "strides run 2027-03-06 dropped", " ".join(w["detail"] for w in plan["warnings"] if w["id"] == "acwr_cut")
        )
        ids = [w["id"] for w in plan["warnings"] if w["dates"] == [week["start"], week["end"]]]
        self.assertIn("q1_dropped", ids)
        self.assertNotIn("q1_to_strides", ids)
        for w in plan["warnings"]:
            if w["id"] == "q1_to_strides":
                week = _week_of(plan, D.fromisoformat(w["dates"][0]))
                self.assertIn("strides", [s["role"] for s in week["sessions"]], w)


# --- 14. rule 7's first long run after a B race goes by dates -------------------------------------------------------


class FirstLongRunAfterABRaceByDate(unittest.TestCase):
    def test_the_long_runs_come_back_after_a_b_race(self):
        # re-review fuzz rf.gen(1, 234): a 5.3 km long run; rule 7 held the first long run
        # after the B race of 15 December under 4 km, so none was planned, the next one was "the first" again,
        # and no long run came back for the rest of the plan
        snap = _snap(
            D(2026, 11, 27),
            (20.2, 20.6, 23.3, 19.9, 19.0, 19.0, 22.1, 18.9),
            5.2,
            predictions=(("marathon", 13241),),
            runs=5,
            loads={},
        )
        inp = pe.PlanInputs(
            race_date=D(2027, 4, 18),
            race_distance="10k",
            b_races=(pe.BRace(D(2026, 12, 15), "run"), pe.BRace(D(2027, 3, 19), "run")),
            run_days=(0, 1, 2, 3, 6),
            rest_days=(4, 5),
            long_run_day=1,
            long_share=0.25,
        )
        plan = pe.build_plan(inp, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        ctx = plan["_check"]["ctx"]
        # the first long-run day after each B race's recovery days: Tuesday 22 December (a B week, no long
        # run: the limit ends with it all the same) and Tuesday 30 March (held at 0.70 x the reference)
        self.assertEqual([pe.b_first_long_day(ctx, bw) for bw in ctx.windows], [D(2026, 12, 22), D(2027, 3, 30)])
        normal = [
            w
            for w in plan["_check"]["weeks"]
            if w.kind == "normal" and w.start > D(2026, 12, 22) and w.start < D(2027, 3, 15)
        ]
        self.assertTrue(normal)
        for w in normal:
            self.assertIn("long", [s.role for s in w.sessions], w.start)
        held = [x["dates"] for x in plan["warnings"] if x["id"] == "b_race_capped"]
        self.assertIn(["2027-03-30"], held)
        self.assertNotIn(["2027-01-05"], held)

    def test_the_tri_half_note_names_the_first_long_run_by_date(self):
        # the long run of 21 December (the first long-run day after the recovery) is held under 4 km and not
        # planned: 28 December's 4.0 km long run is not limited, and carries no first-long-run note
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 8,
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        inp = pe.PlanInputs(
            race_date=D(2027, 1, 4),
            race_distance="marathon",
            b_races=(pe.BRace(D(2026, 12, 14), "tri_half"),),
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            blocked_dates=(D(2026, 11, 30),),
        )
        plan = pe.build_plan(inp, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        runs = {s["date"]: s for w in pe.plan_answer(plan)["weeks"] for s in w["sessions"]}
        self.assertNotEqual(runs["2026-12-21"]["role"], "long")
        self.assertEqual((runs["2026-12-28"]["role"], runs["2026-12-28"]["km"]), ("long", 4.0))
        self.assertNotIn("note", runs["2026-12-28"])


# --- 15. a blocked date never raises the week rule 7 holds -----------------------------------------------------------


class BlockedDateNeverRaisesARule7Week(unittest.TestCase):
    def test_the_cut_counts_from_the_long_run_without_the_gap(self):
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(15000.0,) * 8,
            week_runs=(4,) * 8,
            longest_run_8w_m=10000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        inp = pe.PlanInputs(
            race_date=D(2027, 3, 14),
            race_distance="marathon",
            b_races=(pe.BRace(D(2027, 1, 15), "run"),),
            run_days=(0, 2, 4, 6),
            rest_days=(1, 3, 5),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
        )
        base = pe.build_plan(inp, snap, what_if_runs=False)
        blocked = pe.build_plan(dataclasses.replace(inp, blocked_dates=(D(2027, 1, 4),)), snap, what_if_runs=False)
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])
        a = next(w for w in base["_check"]["weeks"] if w.start == D(2027, 1, 25))
        b = next(w for w in blocked["_check"]["weeks"] if w.start == D(2027, 1, 25))
        self.assertLess(b.long_target, a.long_target)  # rule 3's gap after the emptied week
        self.assertEqual(b.b_cut, a.b_cut)  # rule 7 takes the same km off
        planned = [sum(s.distance for s in w.sessions if s.counts) for w in (a, b)]
        self.assertLessEqual(planned[1], planned[0] + 50.0, planned)  # 20.6 km against 18.9 before

    def test_a_blocked_long_run_day_after_a_full_distance_triathlon(self):
        # test_a_blocked_date_never_raises_another_day at 10x examples: 2027-01-18 went 8.4 -> 8.8 km
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 8,
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        inp = pe.PlanInputs(
            race_date=D(2027, 2, 8),
            race_distance="marathon",
            b_races=(pe.BRace(D(2026, 12, 7), "tri_full"),),
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
        )
        base = pe.plan_answer(pe.build_plan(inp, snap, what_if_runs=False))
        edited = pe.build_plan(dataclasses.replace(inp, blocked_dates=(D(2026, 12, 21),)), snap, what_if_runs=False)
        self.assertTrue(edited["invariants"]["ok"], edited["invariants"]["failed"])
        for wa, wb in zip(base["weeks"], pe.plan_answer(edited)["weeks"]):
            self.assertLessEqual(wb["planned_km"], wa["planned_km"] + 0.05, wa["start"])


# --- 16. a quality session the 80%-easy rule removes keeps its day as an easy run -----------------------------------


class EasyShareDropKeepsTheDay(unittest.TestCase):
    """Owner's second live test (F1): a 10K build week whose long-run Sunday was blocked moved the long run to
    Saturday; the easy runs had no day left, and the 80%-easy check after them removed Thursday's intervals, so
    the week planned about half its target with Thursday empty, and volume_capped blamed the easy cap (the
    blocked Sunday's dropped share was over it). Fictional numbers."""

    SNAP = _snap(
        D(2026, 11, 25), (48, 50, 46, 52, 49, 51, 47, 50), 18.0, lt=4.0, predictions=(("10k", 2550), ("5k", 1230))
    )

    def _plan(self):
        inp = pe.PlanInputs(
            race_date=D(2027, 3, 7),
            race_distance="10k",
            goal_time_s=2520,
            run_days=(1, 3, 5, 6),
            rest_days=(0, 2, 4),
            long_run_day=6,
            quality_per_week=2,
            blocked_dates=(D(2027, 1, 10),),
        )
        return pe.build_plan(inp, self.SNAP, what_if_runs=False)

    def test_the_removed_session_becomes_an_easy_run_of_its_day(self):
        plan = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = _week_of(pe.plan_answer(plan), D(2027, 1, 7))
        days = {s["date"]: (s["role"], s["km"]) for s in week["sessions"]}
        self.assertEqual(days["2027-01-07"][0], "easy")
        self.assertGreaterEqual(days["2027-01-07"][1], 4.0)
        # Tuesday's threshold, Thursday's easy run and the long run moved to Saturday; Sunday is blocked
        self.assertEqual(sorted(days), ["2027-01-05", "2027-01-07", "2027-01-09"])
        self.assertGreater(week["planned_km"], 0.6 * week["target_km"])
        warn = [x for x in plan["warnings"] if x["id"] == "quality_dropped_easy_share"]
        self.assertEqual([x["dates"] for x in warn], [["2027-01-07"]])
        self.assertIn("became an easy run", warn[0]["detail"])
        ctx = plan["_check"]["ctx"]
        for w in plan["_check"]["weeks"]:
            self.assertTrue(pe._easy_share_ok(w.sessions, ctx), w.number)

    def test_a_blocked_day_share_is_not_called_the_easy_cap(self):
        plan = self._plan()
        capped = [x["dates"] for x in plan["warnings"] if x["id"] == "volume_capped"]
        self.assertNotIn(["2027-01-04"], capped)

    def test_long_moved_names_the_blocked_day_and_goes_with_the_long_run(self):
        # re-review of F1: long_moved said "to keep hard days apart" of a long run that moved off its blocked
        # Sunday, and still said it after a rest edit had removed that long run
        plan = self._plan()
        moved = [x for x in plan["warnings"] if x["id"] == "long_moved" and x["dates"][0] == "2027-01-04"]
        self.assertEqual([x["detail"] for x in moved], ["the long run moved off its day: 2027-01-10 is blocked"])
        inp = dataclasses.replace(
            plan["_check"]["ctx"].inputs, overrides=(pe.Override(kind="rest", date=D(2027, 1, 9)),)
        )
        edited = pe.build_plan(inp, self.SNAP, what_if_runs=False)
        self.assertEqual(edited["overrides"]["applied"], [{"kind": "rest", "date": "2027-01-09"}])
        week = _week_of(pe.plan_answer(edited), D(2027, 1, 7))
        self.assertNotIn("long", [s["role"] for s in week["sessions"]])
        self.assertFalse([x for x in edited["warnings"] if x["id"] == "long_moved" and x["dates"][0] == "2027-01-04"])


# --- 17. the easy run a removed quality session becomes takes the week's leftover --------------------------------------


class EasyShareDropTakesTheLeftover(unittest.TestCase):
    """Re-review of the owner's second live test fix (16): the removed session became an easy run of its own km,
    and _easy_run_on_spare_day, which used to put the week's whole leftover on a free day, returns in a week that
    has an easy run. The leftover was lost without a warning, and the weeks after grew from the smaller week (a
    5K, rest Wednesday and Thursday: Friday's easy run 7.6 km where 10.8 km had been, the week 27.5 of 30.7 km).
    Fictional numbers."""

    def _plan(self, **kw):
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [14.0, 14.9, 15.7, 16.6, 17.4, 18.3, 19.1, 20.0],
            [0] * 8,
            [0] * 8,
            lt_pace_s=None,
            ftp_w=160,
            swim_pace_s=120,
            loads=False,
            garmin_gap=0.03,
        )
        inp = pe.PlanInputs(
            race_date=D(2027, 4, 12),
            rest_days=(2, 3),
            run_days=(0, 1, 4, 5, 6),
            long_run_day=6,
            race_distance="5k",
            **kw,
        )
        return pe.build_plan(inp, snap, what_if_runs=False)

    def test_the_converted_easy_run_takes_the_week_leftover(self):
        plan = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = _week_of(pe.plan_answer(plan), D(2027, 3, 29))
        friday = next(s for s in week["sessions"] if s["date"] == "2027-04-02")
        self.assertEqual(friday["role"], "easy")
        self.assertEqual(
            [
                x["dates"]
                for x in plan["warnings"]
                if x["id"] == "quality_dropped_easy_share"
                and x["dates"][0] >= week["start"]
                and x["dates"][0] <= week["end"]
            ],
            [["2027-04-02"]],
        )
        self.assertAlmostEqual(week["planned_km"], week["target_km"], delta=0.15)
        ctx = plan["_check"]["ctx"]
        for w in plan["_check"]["weeks"]:
            self.assertTrue(pe._easy_share_ok(w.sessions, ctx), w.number)
        # every normal week that dropped a session for the 80%-easy rule and warns nothing else plans its target
        for w in pe.plan_answer(plan)["weeks"]:
            ids = {x["id"] for x in plan["warnings"] if any(w["start"] <= d <= w["end"] for d in x["dates"])}
            if w["kind"] == "normal" and ids == {"quality_dropped_easy_share"}:
                self.assertAlmostEqual(w["planned_km"], w["target_km"], delta=0.15, msg=w["start"])


if __name__ == "__main__":
    unittest.main()
