"""Plan rules v5 (1.2.2): the plan-engine items the 1.2.0 review left open, each with a check that fails on the
rules v4 engine. Standard library only; every athlete here is fictional (the goldens' and plan_multi's sample
numbers)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import unittest
from unittest import mock

import plan_bike as pb
import plan_engine as pe
import plan_engine.calendar as plan_engine_calendar
import plan_fitness as pf
import plan_multi as pm
import plan_ride as pr
import test_plan_bike as tbk
import test_plan_engine as te
import test_plan_fitness as tpf
import test_plan_multi as tm
import test_plan_shape as shape
import test_plan_swim as tsw

D = dt.date
TODAY = D(2027, 11, 24)


def build(inputs, snap):
    return pe.build_plan(inputs, snap, what_if_runs=False)


def golden(module, name):
    """A golden plan of test module `module`, built without its what-if variants."""
    return build(module.GOLDEN[name]["inputs"], module.GOLDEN[name]["snapshot"])


def warnings_of(plan, wid):
    return [x for x in plan["warnings"] if x["id"] == wid]


def weeks_of(plan, kind=None):
    return [w for w in plan["weeks"] if w["kind"] != "week0" and (kind is None or w["kind"] == kind)]


def long_of(week, sport):
    """The week's long session of `sport` in the answer's unit (km, min or m), or None."""
    unit = {"run": "km", "bike": "minutes", "swim": "m"}[sport]
    return next(
        (
            s[unit]
            for s in week["sessions"]
            if (s.get("sport") or "run") == sport
            and s["role"] == "long"
            and not str(s.get("key", "")).endswith("-brick")
        ),
        None,
    )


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
        self.assertLessEqual(after[0], before[-1] + 20)  # one 20-minute step at most
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


HARD_QUALITY = {
    "run": ("threshold", "intervals", "mp"),
    "bike": ("sweetspot", "threshold", "intervals"),
    "swim": ("threshold", "intervals"),
}


def quality_only_in_deloads(plan, sport):
    """The deload weeks that hold a hard quality session of `sport` while none of the normal weeks since the
    deload before them does (C6), as week numbers."""
    out, block = [], []
    for w in weeks_of(plan):
        n = sum(1 for s in w["sessions"] if (s.get("sport") or "run") == sport and s["role"] in HARD_QUALITY[sport])
        if w["kind"] == "normal":
            block.append(n)
        elif w["kind"] == "deload":
            if block and not any(block) and n:
                out.append(w["week"])
            block = []
    return out


class DeloadHoldsNoQualityItsBlockHadNone(unittest.TestCase):
    """C6: a 10K with swims swam its only threshold swims in its deloads: the build weeks' two quality runs and
    two long sessions left the swim no hard day, and the deload, with one quality run fewer, had one."""

    def test_a_10k_with_swims_has_no_quality_swim_in_a_deload_alone(self):
        plan = shape.ten_k_with_swims(shape.SWIM_M)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(quality_only_in_deloads(plan, "swim"), [])
        said = [x for x in warnings_of(plan, "quality_reduced") if "deload week(s) plan no swim quality" in x["detail"]]
        self.assertEqual(len(said), 1, plan["warnings"])
        deloads = {w["start"] for w in weeks_of(plan, "deload")}
        self.assertTrue(set(said[0]["dates"]) <= deloads and said[0]["dates"])
        # the run, the race's own sport, keeps its deload quality run: a build or peak deload its threshold run
        # (its normal weeks have quality runs), and the base deload (rules v7) the strides of the base weeks of
        # strides before it (v6 ran the plan's first threshold run there)
        for w in weeks_of(plan, "deload"):
            role = "strides" if w["phase"] == "base" else "threshold"
            self.assertTrue(any(s["role"] == role and not s.get("sport") for s in w["sessions"]), w["start"])

    def test_the_goldens_keep_a_deload_quality_session_their_normal_weeks_have(self):
        for name in ("G13", "G14", "G15", "G16"):
            plan = tm.build(name, what_if_runs=False)
            for sport in ("bike", "swim"):  # the run's base weeks of strides ask for no hard slot
                with self.subTest(plan=name, sport=sport):
                    self.assertEqual(quality_only_in_deloads(plan, sport), [])


class SupportingSportRampIsSaid(unittest.TestCase):
    """C7: a sport planned beside another sport's race builds to the peak ceiling of a race of its own while the
    race's sport builds too: a half marathon with rides took the rides from 4-5 h a week to max(1.3 x the biggest
    week, the start + 3 h), and nothing said so."""

    def test_a_half_with_rides_says_how_far_the_rides_grow(self):
        inputs, snap = shape.half_with_rides()
        plan = build(inputs, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = warnings_of(plan, "support_ramp")
        self.assertEqual(len(said), 1, plan["warnings"])
        top = max(weeks_of(plan, "normal"), key=lambda w: w["sports"]["bike"]["target"])
        start = plan["start"]["bike_min0"]
        self.assertIn(
            f"the rides grow from {start} min a week to {top['sports']['bike']['target']} min", said[0]["detail"]
        )
        self.assertIn("leave bike out of plan_sports", said[0]["detail"])
        self.assertGreaterEqual(top["sports"]["bike"]["target"], 1.25 * start)
        self.assertEqual(
            said[0]["dates"],
            [
                min(
                    w["start"]
                    for w in weeks_of(plan, "normal")
                    if w["sports"]["bike"]["target"] == top["sports"]["bike"]["target"]
                )
            ],
        )

    def test_a_supporting_sport_that_holds_and_the_races_own_sport_say_nothing(self):
        # swims already at their supporting ceiling (4.0 x 1500 m): no ramp; the runs are the race's own
        plan = shape.ten_k_with_swims([6000] * 8)
        self.assertEqual(warnings_of(plan, "support_ramp"), [])
        for name in ("G13", "G14", "G15", "G16"):  # a triathlon's legs are no supporting sports
            self.assertEqual(warnings_of(tm.build(name, what_if_runs=False), "support_ramp"), [], name)


class MiniTaperCapNamesItsDays(unittest.TestCase):
    """C14: b_race_capped said "race-week runs before a B race are held to at most 8.0 km" in a week whose
    Tuesday run, four days before a bike B race (3 mini-taper days), was longer."""

    def test_a_bike_b_race_names_its_three_days(self):
        snap = pm.sample_snapshot(TODAY, [75, 80, 78, 82, 80, 84, 82, 86], [0] * 8, [0] * 8)
        b_day = D(2028, 2, 5)  # a Saturday
        plan = build(
            pe.PlanInputs(
                race_date=D(2028, 3, 12),
                race_distance="half",
                run_days=(1, 3, 4, 5, 6),
                rest_days=(0, 2),
                b_races=(pe.BRace(b_day, "bike"),),
            ),
            snap,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = [x for x in warnings_of(plan, "b_race_capped") if "mini-taper days" in x["detail"]]
        self.assertEqual(len(said), 1, warnings_of(plan, "b_race_capped"))
        self.assertTrue(
            said[0]["detail"].startswith(
                "runs on the 3 mini-taper days of the bike B race on 2028-02-05 (2028-02-02 to 2028-02-04) are held "
                "to at most 8.0 km"
            ),
            said[0]["detail"],
        )
        self.assertFalse([x for x in plan["warnings"] if "race-week runs" in x["detail"]])
        week = next(w for w in plan["weeks"] if w["start"] == "2028-01-31")
        runs = {s["date"]: s["km"] for s in week["sessions"] if s["role"] not in ("b_race",)}
        self.assertTrue(set(said[0]["dates"]) <= {"2028-02-02", "2028-02-03", "2028-02-04"})
        for day in said[0]["dates"]:
            self.assertLessEqual(runs[day], 8.0)
        self.assertGreater(runs["2028-02-01"], 8.0)  # the Tuesday before the three days keeps its km


class EmptiedWeekDropsTheBuildReason(unittest.TestCase):
    """C15: a week the athlete's edits emptied still opened with the reason of the week as built ("easy rides stop
    at 90 min, so the week ends below its target; then your edits left the week at 0 of 389 min"), which no ride of the week bears out any more."""

    def test_a_gran_fondo_week_with_every_ride_rested(self):
        inputs = pe.PlanInputs(
            race_date=D(2028, 5, 7),
            sport="bike",
            race_distance="custom",
            distance_m=120000.0,
            bike_days=(1, 3, 5),
            long_ride_day=5,
        )
        snap = pm.sample_snapshot(TODAY, [20] * 8, [6] * 8, [2000] * 8)
        base = build(inputs, snap)
        said = next(x for x in base["warnings"] if x["id"] == "volume_capped")
        week = next(w for w in base["weeks"] if w["start"] == said["dates"][0])
        rests = tuple(pe.Override("rest", date=D.fromisoformat(s["date"])) for s in week["sessions"])
        edited = pe.plan_answer(build(dataclasses.replace(inputs, overrides=rests), snap))
        now = [x for x in edited["warnings"] if x["id"] == "volume_capped" and x["dates"] == said["dates"]]
        self.assertEqual(len(now), 1, now)
        block = week["sports"]["bike"]
        self.assertEqual(
            now[0]["detail"],
            (
                f"week {week['week']} was planned at {block['planned_min']} min; then your edits (overrides.applied) left the "
                f"week at 0 of {block['target_min']} min"
            ),
        )
        # a week an edit only shortens keeps its reason and goes on with the final minutes
        one = pe.plan_answer(build(dataclasses.replace(inputs, overrides=rests[:1]), snap))
        kept = [x for x in one["warnings"] if x["id"] == "volume_capped" and x["dates"] == said["dates"]]
        self.assertTrue(kept and all(x["detail"].startswith(said["detail"]) for x in kept), kept)


class TinyRunHistory(unittest.TestCase):
    """V2-F4: with a weekly run history under the easy minimum (3 km a week) every run week planned 0 km and
    growth_cap failed, so the preview had no commit token; no run at all planned normally (a plan of several
    sports) or was refused in plain words (a plan of runs)."""

    def test_a_plan_of_runs_is_refused_in_plain_words(self):
        snap = pm.sample_snapshot(TODAY, [3] * 8, [0] * 8, [0] * 8)
        with self.assertRaises(pe.PlanError) as cm:
            build(pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half"), snap)
        self.assertIn("under 4 km of running a week in the last 4 weeks (3.0 km)", str(cm.exception))
        # the assessment still answers, with the refusal among what is missing
        a = pe.assess(pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half"), snap)
        self.assertTrue(any("no starting volume" in m for m in a["missing"]), a["missing"])
        # 6 km a week plans, as before
        ok = build(
            pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half"),
            pm.sample_snapshot(TODAY, [6] * 8, [0] * 8, [0] * 8),
        )
        self.assertTrue(ok["invariants"]["ok"], ok["invariants"]["failed"])

    def test_a_plan_of_several_sports_starts_such_a_runner_as_a_new_one(self):
        cases = (
            pe.PlanInputs(race_date=D(2028, 6, 4), sport="tri", race_distance="70.3", tri_preset="70.3"),
            pe.PlanInputs(race_date=D(2028, 3, 12), sport="tri", race_distance="olympic", tri_preset="olympic"),
            pe.PlanInputs(
                race_date=D(2028, 3, 12),
                race_distance="10k",
                plan_sports=("run", "swim"),
                run_days=(1, 3, 5, 6),
                swim_days=(0, 2, 4),
                rest_days=(),
            ),
        )
        for inputs in cases:
            for run_km in (3, 0):
                snap = pm.sample_snapshot(TODAY, [run_km] * 8, [4.0] * 8, [4000] * 8)
                with self.subTest(race=inputs.race_distance, run_km=run_km):
                    plan = build(inputs, snap)
                    self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                    new = [x["detail"] for x in warnings_of(plan, "sport_new") if "runs start at" in x["detail"]]
                    self.assertEqual(len(new), 1, plan["warnings"])
                    self.assertIn(
                        "under 4 km of running a week in the last 4 weeks (3.0 km)"
                        if run_km
                        else "no runs recorded in the last 4 weeks",
                        new[0],
                    )
                    self.assertTrue(all(w["planned_km"] > 0 for w in weeks_of(plan, "normal")))


class DefaultLongDayMoved(unittest.TestCase):
    """App test A: a triathlon's week-1 long ride on another day than its Saturday (the calendar held that day)
    had no word: long_day_moved spoke only for a day the athlete gave."""

    def _plan(self, **kw):
        # a hard calendar run on week 1's Saturday
        snap = pm.sample_snapshot(
            TODAY, tm.RUN_KM, tm.BIKE_H, tm.SWIM_M, fixed=(pe.FixedSession(D(2027, 12, 4), "run", True, False, 60.0),)
        )
        return build(
            pe.PlanInputs(
                race_date=D(2028, 6, 4),
                sport="tri",
                race_distance="70.3",
                tri_preset="70.3",
                run_days=(1, 2, 3, 4, 5, 6),
                rest_days=(0,),
                **kw,
            ),
            snap,
        )

    def test_a_default_day_that_moved_is_said(self):
        plan = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week1 = next(w for w in plan["weeks"] if w["week"] == 1)
        ride = next(s for s in week1["sessions"] if s.get("sport") == "bike" and s["role"] == "long")
        self.assertNotEqual(D.fromisoformat(ride["date"]).weekday(), 5)
        said = [x for x in warnings_of(plan, "long_day_moved") if "long bike session" in x["detail"]]
        self.assertEqual(len(said), 1, plan["warnings"])
        self.assertIn(week1["start"], said[0]["dates"])
        self.assertIn("than its usual one (sat)", said[0]["detail"])
        # every week it names has its long ride off Saturday, and no other week does
        off = [
            w["start"]
            for w in weeks_of(plan)
            for s in w["sessions"]
            if s.get("sport") == "bike" and s["role"] == "long" and D.fromisoformat(s["date"]).weekday() != 5
        ]
        self.assertEqual(said[0]["dates"], off)

    def test_a_day_the_athlete_gave_keeps_its_own_text_once(self):
        plan = self._plan(long_ride_day=5)
        said = [x["detail"] for x in warnings_of(plan, "long_day_moved") if "long bike session" in x["detail"]]
        self.assertEqual(len(said), 1, said)
        self.assertIn("than the one asked", said[0])

    def test_the_goldens_long_days_are_where_they_say(self):
        for name in ("G13", "G14", "G15", "G16"):
            plan = tm.build(name, what_if_runs=False)
            named = {d for x in warnings_of(plan, "long_day_moved") for d in x["dates"]}
            for w in weeks_of(plan):
                for s in w["sessions"]:
                    if s["role"] == "long" and (s.get("sport") or "run") in ("bike", "run"):
                        usual = 5 if s.get("sport") == "bike" else 6
                        with self.subTest(plan=name, day=s["date"]):
                            self.assertTrue(D.fromisoformat(s["date"]).weekday() == usual or w["start"] in named)


class EasyCapIsNamed(unittest.TestCase):
    """App test B: volume_capped said "easy runs stop at the easy cap" without the cap's km (the rides' text
    names its 90 min)."""

    def test_g2_names_the_km(self):
        plan = te.build("G2")
        ctx = plan["_check"]["ctx"]
        cap = pe.km(pe._floor_m(pe.easy_cap(ctx.paces, ctx.rules)))
        said = [x for x in warnings_of(plan, "volume_capped") if "easy cap" in x["detail"]]
        self.assertTrue(said)
        for x in said:
            self.assertEqual(
                x["detail"], f"easy runs stop at the easy cap ({cap} km), so the week ends below its target"
            )
            week = next(w for w in plan["weeks"] if w["start"] == x["dates"][0])
            easy = [s["km"] for s in week["sessions"] if s["role"] in ("easy", "strides")]
            self.assertTrue(easy and max(easy) <= cap + 0.05, (easy, cap))
            self.assertLess(week["planned_km"], week["target_km"])


class CalendarSessionsNearARace(unittest.TestCase):
    """V2-F6: a long calendar session in the race week, or on a B race's recovery days, got no warning: the plan
    tapers and holds its own sessions there and keeps the calendar's as they are."""

    RACE = D(2028, 3, 12)

    def test_a_long_calendar_run_in_race_week_is_said(self):
        fixed = (pe.FixedSession(D(2028, 3, 8), "run", False, True, 110.0, km=18.0),)
        cases = (
            pe.PlanInputs(race_date=self.RACE, race_distance="half"),
            pe.PlanInputs(
                race_date=self.RACE,
                sport="tri",
                race_distance="70.3",
                tri_preset="70.3",
                run_days=(1, 2, 3, 4, 5, 6),
                rest_days=(0,),
            ),
            pe.PlanInputs(race_date=self.RACE, sport="bike", race_distance="custom", distance_m=120000.0),
            pe.PlanInputs(
                race_date=self.RACE, sport="swim", race_distance="custom", distance_m=3800.0, swim_days=(0, 2, 4)
            ),
        )
        for inputs in cases:
            snap = pm.sample_snapshot(TODAY, tm.RUN_KM, tm.BIKE_H, tm.SWIM_M, fixed=fixed)
            with self.subTest(sport=inputs.sport):
                plan = build(inputs, snap)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                said = warnings_of(plan, "calendar_in_taper")
                self.assertEqual(len(said), 1, [x["id"] for x in plan["warnings"]])
                self.assertEqual(said[0]["dates"], ["2028-03-08"])
                self.assertTrue(
                    said[0]["detail"].startswith(
                        "on the calendar, the long run on 2028-03-08 is in the taper before the race (from 4 days before "
                        "it)"
                    ),
                    said[0]["detail"],
                )

    def test_a_calendar_session_outside_the_taper_says_nothing(self):
        fixed = (
            pe.FixedSession(D(2028, 1, 12), "run", False, True, 110.0, km=18.0),
            pe.FixedSession(D(2028, 3, 8), "run", False, False, 40.0, km=7.0),
        )  # an easy run in race week
        plan = build(
            pe.PlanInputs(race_date=self.RACE, race_distance="half"),
            pm.sample_snapshot(TODAY, tm.RUN_KM, tm.BIKE_H, tm.SWIM_M, fixed=fixed),
        )
        self.assertEqual(warnings_of(plan, "calendar_in_taper") + warnings_of(plan, "calendar_in_b_window"), [])

    def test_a_long_calendar_run_after_a_b_race_is_said(self):
        b_day = D(2028, 1, 23)
        fixed = (
            pe.FixedSession(b_day + dt.timedelta(days=2), "run", False, True, 110.0, km=18.0),
            pe.FixedSession(b_day + dt.timedelta(days=3), "swim", True, False, 60.0),
        )  # a run race: no swims
        plan = build(
            pe.PlanInputs(race_date=self.RACE, race_distance="half", b_races=(pe.BRace(b_day, "run"),)),
            pm.sample_snapshot(TODAY, tm.RUN_KM, tm.BIKE_H, tm.SWIM_M, fixed=fixed),
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = warnings_of(plan, "calendar_in_b_window")
        self.assertEqual(len(said), 1, plan["warnings"])
        self.assertEqual(said[0]["dates"], ["2028-01-25"])
        self.assertTrue(
            said[0]["detail"].startswith(
                "on the calendar, the long run on 2028-01-25 is on the recovery days after the run B race on 2028-01-23"
            ),
            said[0]["detail"],
        )


class LongRunOnACalendarSessionsDay(unittest.TestCase):
    """V2-F10: a plan of runs beside long calendar rides on Saturdays moved the long run from Sunday onto the
    ride's Saturday and said "the long run moved one day to keep hard days apart"."""

    def _plan(self, **kw):
        rides = tuple(
            pe.FixedSession(D(2027, 12, 4) + dt.timedelta(days=7 * k), "bike", False, True, 300.0) for k in range(14)
        )
        snap = pm.sample_snapshot(TODAY, tm.RUN_KM, tm.BIKE_H, tm.SWIM_M, fixed=rides)
        return build(pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", **kw), snap), {f.date for f in rides}

    def test_a_long_run_that_shares_the_rides_day_says_so(self):
        plan, ride_days = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        moved = warnings_of(plan, "long_moved")
        self.assertTrue(moved)
        shared = 0
        for w in weeks_of(plan):
            lg = next((s for s in w["sessions"] if s["role"] == "long"), None)
            if lg is None or D.fromisoformat(lg["date"]) not in ride_days:
                continue
            shared += 1
            text = next(x["detail"] for x in moved if x["dates"][0] == w["start"])
            self.assertIn(f"to {lg['date']}, the day of the long ride on the calendar", text)
            self.assertNotIn("to keep hard days apart", text)
        self.assertGreater(shared, 5)

    def test_a_free_day_is_taken_before_the_rides_day(self):
        # the long-run day (Sunday) is no run day: every run day is an option, the nearest first (Saturday, the
        # ride's day); Thursday holds no calendar session and keeps the hard days apart
        plan, ride_days = self._plan(run_days=(1, 3, 5), rest_days=(0, 2, 4, 6))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        longs = [D.fromisoformat(s["date"]) for w in weeks_of(plan) for s in w["sessions"] if s["role"] == "long"]
        self.assertGreater(len(longs), 8)
        self.assertFalse([d for d in longs if d in ride_days])


class SwimAcwrMarginal(unittest.TestCase):
    """Review R2: a swim plan never said acwr_marginal, the documented warning a run or bike plan gives when the
    check that decides whether the load cap is enforced is within 0.02 of the 0.15 tolerance."""

    def _plan(self, gap):
        return build(tsw.GOLDEN["G11"]["inputs"], tsw.swim_snapshot(tsw.TODAY, tsw.G11_WEEKS, gap=gap))

    def test_a_gap_near_the_tolerance_says_so_either_side(self):
        for gap, enforced in ((0.14, True), (0.16, False)):
            with self.subTest(gap=gap):
                plan = self._plan(gap)
                self.assertEqual(plan["acwr"]["enforced"], enforced)
                said = warnings_of(plan, "acwr_marginal")
                self.assertEqual(len(said), 1, [x["id"] for x in plan["warnings"]])
                self.assertIn(
                    f"the cap is {'enforced' if enforced else 'not enforced'} by a small margin", said[0]["detail"]
                )
                self.assertIn("against the 0.15 tolerance", said[0]["detail"])

    def test_a_gap_far_from_it_says_nothing(self):
        for gap in (0.03, 0.3):
            self.assertEqual(warnings_of(self._plan(gap), "acwr_marginal"), [], gap)
        self.assertEqual(warnings_of(tsw.build("G11"), "acwr_marginal"), [])


def run_sessions(plan, number):
    """(weekday, role, km) of the runs of week `number`."""
    week = next(w for w in pe.plan_answer(plan)["weeks"] if w["week"] == number)
    return [(s["weekday"], s["role"], s["km"]) for s in week["sessions"] if "sport" not in s]


BLOCK_10K = pe.PlanInputs(race_date=D(2028, 3, 9), race_distance="10k", run_days=(1, 2, 3, 5, 6), rest_days=(0, 4))


def block_10k_snapshot():
    return pm.sample_snapshot(
        TODAY, [23.2, 16.0, 21.0, 23.4, 14.8, 20.6, 25.4, 16.0], [], [], lt_pace_s=250.0, loads=False
    )


class BlockedDateTakesOnlyItsOwnRun(unittest.TestCase):
    """1.2.2 review (high): a blocked date holding no run in the week without it changes nothing there, and
    one holding an easy run removes that run alone. The first v5 build cut the kept layout's long run to the
    length it has after it yields to an easy run, then never placed that easy run."""

    def test_a_blocked_day_with_no_run_changes_nothing(self):
        snap = block_10k_snapshot()
        free = build(BLOCK_10K, snap)
        blocked = build(dataclasses.replace(BLOCK_10K, blocked_dates=(D(2027, 12, 25),)), snap)  # a Saturday
        self.assertNotIn("sat", [d for d, _r, _k in run_sessions(free, 4)])
        self.assertIn(("wed", "easy", 4.7), run_sessions(free, 4))
        self.assertEqual(run_sessions(blocked, 4), run_sessions(free, 4))
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])

    def test_a_blocked_rest_day_changes_nothing(self):
        snap = pm.sample_snapshot(TODAY, [7.8] * 8, [], [], lt_pace_s=250.0)
        inputs = pe.PlanInputs(
            race_date=D(2028, 2, 6),
            race_distance="half",
            goal_time_s=6476,
            max_long_km=18.0,
            run_days=(0, 4, 6),
            rest_days=(1, 2, 3, 5),
        )
        free = build(inputs, snap)
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D(2028, 1, 18),)), snap)  # a rest day
        self.assertEqual(pe.plan_answer(blocked)["weeks"], pe.plan_answer(free)["weeks"])
        self.assertEqual(blocked["warnings"], free["warnings"])

    def test_a_blocked_easy_day_takes_that_run_alone(self):
        snap = block_10k_snapshot()
        free = build(BLOCK_10K, snap)
        # the easy Wednesday (rules v7: week 4, a base deload, runs strides on Tuesday, so its easy run is the
        # next day; v6's threshold run put it on Thursday)
        blocked = build(dataclasses.replace(BLOCK_10K, blocked_dates=(D(2027, 12, 22),)), snap)
        self.assertIn(("wed", "easy", 4.7), run_sessions(free, 4))
        self.assertEqual(run_sessions(blocked, 4), [s for s in run_sessions(free, 4) if s[0] != "wed"])
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])


class BlockedRunIsSaid(unittest.TestCase):
    """1.2.2 review: rule 11 drops the run of a blocked date, a strides run too (1.2.1 moved it), and said
    nothing. blocked_run_dropped, one warning for the plan, names each such week with the run's km."""

    def test_one_warning_names_each_week_and_its_km(self):
        snap = block_10k_snapshot()
        free = build(BLOCK_10K, snap)
        self.assertEqual(warnings_of(free, "blocked_run_dropped"), [])
        self.assertIn(("tue", "strides", 5.2), run_sessions(free, 1))
        blocked = build(dataclasses.replace(BLOCK_10K, blocked_dates=(D(2027, 11, 30), D(2027, 12, 22))), snap)
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual(len(said), 1, said)
        self.assertEqual(said[0]["dates"], ["2027-11-30", "2027-12-22"])
        self.assertEqual(
            said[0]["detail"],
            (
                "2 week(s) lose a run to a blocked date (week 1: the 5.2 km strides run on 2027-11-30; week 4: the "
                "4.7 km run on 2027-12-22): a blocked date drops the run of its day and no other day makes up its km"
            ),
        )
        weeks = {w["week"]: w for w in pe.plan_answer(blocked)["weeks"]}
        was = {w["week"]: w for w in pe.plan_answer(free)["weeks"]}
        self.assertAlmostEqual(was[1]["planned_km"] - weeks[1]["planned_km"], 5.2, places=1)
        self.assertAlmostEqual(was[4]["planned_km"] - weeks[4]["planned_km"], 4.7, places=1)
        self.assertNotIn("strides", [r for _d, r, _k in run_sessions(blocked, 1)])

    def test_a_blocked_day_without_a_run_says_nothing(self):
        blocked = build(dataclasses.replace(BLOCK_10K, blocked_dates=(D(2027, 12, 25),)), block_10k_snapshot())
        self.assertEqual(warnings_of(blocked, "blocked_run_dropped"), [])

    def test_a_triathlons_fewer_longer_run(self):
        """Decision 4's fewer, longer easy runs: a blocked date on one of them drops a longer run, and says so."""
        g = tm.GOLDEN["G13"]
        free = build(g["inputs"], g["snapshot"])
        self.assertIn(("wed", "strides", 8.0), [s for s in run_sessions(free, 3)])
        blocked = build(dataclasses.replace(g["inputs"], blocked_dates=(D(2027, 12, 15),)), g["snapshot"])
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual(
            [x["detail"] for x in said],
            [
                "1 week(s) lose a run to a blocked date (week 3: the 8.0 km strides run on 2027-12-15): a blocked date "
                "drops the run of its day and no other day makes up its km"
            ],
        )
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])

    def test_many_weeks_are_counted(self):
        weeks = [
            pe.Week(
                n,
                D(2027, 11, 29) + dt.timedelta(days=7 * n),
                "base",
                "normal",
                blocked_lost=[(D(2027, 11, 30) + dt.timedelta(days=7 * n), "easy", 4000.0)],
            )
            for n in range(1, 9)
        ]
        said = pe.blocked_run_warning(weeks)[0]
        self.assertTrue(said["detail"].startswith("8 week(s) lose a run to a blocked date (week 1: the 4.0 km run"))
        self.assertIn("; and 2 more week(s)): a blocked date", said["detail"])
        self.assertEqual(len(said["dates"]), 8)


SWIM_TODAY = D(2027, 11, 29)


def swim_weeks(plan):
    """(target, planned) metres of the swims of every week but week 0."""
    return [
        (w["sports"]["swim"]["target"], w["sports"]["swim"]["planned"])
        for w in pe.plan_answer(plan)["weeks"]
        if w["kind"] != "week0"
    ]


class SwimsGrowPastOneCappedSwim(unittest.TestCase):
    """1.2.2 review: a swimmer of 2000 to 2299 m a week (under two swims of the 1200 m minimum) was planned one
    swim cut at the longest-swim cap (1500 m), each next week grew from that cut swim, and the whole block
    stayed at 1 x 1500 m while target_beyond_block said how many weeks more it needed. A leftover under the
    shortest swim with a swim day still free is no shortfall for the weeks after (plan_swim.fill_week), in a
    fitness plan and beside a race."""

    def test_a_fitness_plan_reaches_two_swims(self):
        for sports, hours in ((("swim",), 3.0), (("run", "swim"), 5.0), (("run", "bike", "swim"), 8.0)):
            for meters in (2000, 2200):
                with self.subTest(sports=sports, meters=meters):
                    snap = pm.sample_snapshot(
                        SWIM_TODAY,
                        [21] * 8 if "run" in sports else [],
                        [2.75] * 8 if "bike" in sports else [],
                        [meters] * 8,
                    )
                    plan = build(tpf.make_inputs(pf.end_for(SWIM_TODAY, 12), sports, hours), snap)
                    self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                    weeks = swim_weeks(plan)
                    self.assertEqual(weeks[0][1], 1500)  # week 1: one swim, the cap
                    self.assertGreaterEqual(max(p for _t, p in weeks), 3000, weeks)
                    normal = [t for (t, _p), w in zip(weeks, weeks_of(plan)) if w["kind"] == "normal"]
                    self.assertEqual(normal, sorted(normal))  # the targets only grow
                    self.assertGreater(len(set(normal)), 6)

    def test_the_warning_numbers_are_the_plans(self):
        snap = pm.sample_snapshot(SWIM_TODAY, [], [], [2200] * 8)
        plan = build(tpf.make_inputs(pf.end_for(SWIM_TODAY, 12), ("swim",), 3.0), snap)
        swim = plan["fitness"]["by_sport"]["swim"]
        weeks = swim_weeks(plan)
        self.assertEqual(swim["block_planned"], max(p for _t, p in weeks))
        self.assertEqual(swim["block_peak"], max(t for t, _p in weeks))
        said = warnings_of(plan, "target_beyond_block")[0]["detail"]
        self.assertIn(f"its biggest week plans {swim['block_planned']:g} m; each sport grows", said)
        self.assertIn(f"at least {swim['weeks_more']} more week(s)", said)

    def test_one_swim_day_holds_no_more_and_says_so(self):
        """One swim day a week holds one swim of the cap: no number of weeks reaches the target, so the answer
        gives no weeks_more and the warning names the days, not the growth cap."""
        snap = pm.sample_snapshot(SWIM_TODAY, [], [], [2200] * 8)
        inputs = tpf.make_inputs(
            pf.end_for(SWIM_TODAY, 12), ("swim",), 3.0, swim_days=(1,), run_days=(1,), rest_days=(0, 2, 3, 4, 5, 6)
        )
        plan = build(inputs, snap)
        swim = plan["fitness"]["by_sport"]["swim"]
        self.assertEqual({p for _t, p in swim_weeks(plan)}, {1500, 1300})
        self.assertNotIn("weeks_more", swim)
        self.assertEqual((swim["held"], swim["block_planned"]), (True, 1500))
        said = warnings_of(plan, "target_beyond_block")[0]["detail"]
        self.assertIn(
            "its biggest week plans 1500 m; the swim days of the last weeks hold no more than they plan", said
        )
        self.assertNotIn("more week(s)", said)
        self.assertNotIn("Preview the plan again", said)

    def test_a_supporting_swim_beside_a_race_grows_too(self):
        snap = pm.sample_snapshot(SWIM_TODAY, [21] * 8, [], [2200] * 8)
        plan = build(pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", plan_sports=("swim", "run")), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = swim_weeks(plan)
        self.assertEqual(weeks[:3], [(2300, 1500), (2400, 2400), (2500, 2400)])
        self.assertGreaterEqual(max(p for _t, p in weeks), 3600)


HARD_QUALITY = {
    "run": ("threshold", "intervals", "mp"),
    "bike": ("sweetspot", "threshold", "intervals"),
    "swim": ("threshold", "intervals"),
}


def quality_count(week, sport):
    return sum(1 for s in week["sessions"] if s.get("sport", "run") == sport and s["role"] in HARD_QUALITY[sport])


class RaceSportKeepsOneQualitySession(unittest.TestCase):
    """Rules v5, the owner's decision (1.2.2 review): the race's own sport keeps one quality session a week. A
    half marathon with rides and bike_quality 2 planned no threshold or interval run in weeks 5 to 13 (the given
    count never stepped down, the race's defaulted one did, to none), and quality_reduced said "one run quality
    session fewer" of weeks that planned none of two."""

    SNAP_RUNS = [30, 32, 31, 33, 32, 34, 33, 34]

    def check(self, inputs, snap, race, support, field):
        plan = build(inputs, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        answer_ = pe.plan_answer(plan)
        weeks = {w["start"]: w for w in answer_["weeks"]}
        for w in weeks_of(plan, "normal"):
            if w["phase"] in ("build", "peak"):
                self.assertGreaterEqual(quality_count(w, race), 1, w["week"])
        said = [x for x in warnings_of(plan, "quality_reduced") if f"{field} gives" in x["detail"]]
        self.assertEqual(len(said), 1, warnings_of(plan, "quality_reduced"))
        noun = pm.QUALITY_NOUN[support]
        self.assertEqual(
            said[0]["detail"],
            (
                f"{len(said[0]['dates'])} week(s) plan one {support} quality session fewer than the 2 {field} gives: "
                f"the race's own sport keeps one quality session a week, and no week layout fit 2 {noun} beside it "
                f"(one hard session a day and the hard-day spacing)"
            ),
        )
        self.assertGreaterEqual(len(said[0]["dates"]), 5)
        for start in said[0]["dates"]:  # the count in the text is the plan's: each such week plans one of the two
            self.assertEqual(plan["_check"]["multi"].layout.week_quality[D.fromisoformat(start)][support], 1)
            self.assertLessEqual(quality_count(weeks[start], support), 1)
            self.assertGreaterEqual(plan["_check"]["multi"].layout.week_quality[D.fromisoformat(start)][race], 1)
        return plan

    def test_a_half_marathon_with_two_quality_rides_given(self):
        snap = pm.sample_snapshot(TODAY, self.SNAP_RUNS, [3, 3.5, 3, 3.5, 3, 3.5, 3, 3.5], [])
        inputs = pe.PlanInputs(
            race_date=D(2028, 3, 12), race_distance="half", plan_sports=("bike", "run"), bike_quality=2
        )
        plan = self.check(inputs, snap, "run", "bike", "bike_quality")
        roles = [
            s["role"]
            for w in weeks_of(plan, "normal")
            if 5 <= w["week"] <= 13
            for s in w["sessions"]
            if "sport" not in s
        ]
        self.assertGreaterEqual(roles.count("threshold"), 7)

    def test_a_bike_race_with_two_quality_runs_given(self):
        snap = pm.sample_snapshot(TODAY, self.SNAP_RUNS, [5, 5.5, 5, 5.5, 5, 5.5, 5, 5.5], [])
        inputs = pe.PlanInputs(
            race_date=D(2028, 3, 12),
            sport="bike",
            race_distance="custom",
            distance_m=120000.0,
            plan_sports=("bike", "run"),
            quality_per_week=2,
            quality_given=("run",),
        )
        self.check(inputs, snap, "bike", "run", "quality_per_week")

    def test_a_count_that_fits_is_kept_and_a_triathlon_is_unchanged(self):
        snap = pm.sample_snapshot(TODAY, self.SNAP_RUNS, [3, 3.5, 3, 3.5, 3, 3.5, 3, 3.5], [])
        one = build(
            pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", plan_sports=("bike", "run"), bike_quality=1),
            snap,
        )
        self.assertEqual(one["_check"]["multi"].layout.given_reduced, {})
        self.assertFalse([x for x in warnings_of(one, "quality_reduced") if "gives" in x["detail"]])
        tri = golden(tm, "G13")
        self.assertEqual(tri["_check"]["multi"].layout.given_reduced, {})

    def test_the_text_counts_the_weeks_that_plan_none(self):
        layout = mock.Mock()
        layout.reduced_by = {"run": {"a": (2, 1), "b": (2, 2), "c": (2, 2), "d": (1, 1)}}
        self.assertEqual(pm._fewer_text(layout, "run", ["a", "d"]), "2 week(s) plan one run quality session fewer")
        self.assertEqual(
            pm._fewer_text(layout, "run", ["a", "b", "c"]),
            "3 week(s) plan fewer run quality sessions (1 of them one fewer, 2 none of the 2 asked)",
        )
        self.assertEqual(
            pm._fewer_text(layout, "run", ["b", "c"]),
            "2 week(s) plan fewer run quality sessions (2 none of the 2 asked)",
        )


class DeloadWarningNamesWeeksAsTheAnswerShowsThem(unittest.TestCase):
    """1.2.2 review: quality_reduced "N deload week(s) plan no swim quality session" counted the swims' own
    deloads, and a week of a run B race is one (the swims do not follow that race) while the answer shows it as
    b_race. Each warning names weeks of the kind it says."""

    def test_a_b_race_week_is_not_called_a_deload(self):
        inputs = pe.PlanInputs(
            race_date=D(2028, 5, 28),
            race_distance="half",
            b_races=(pe.BRace(D(2028, 4, 15), "run"),),
            run_days=(0, 1, 4, 6),
            rest_days=(2, 3, 5),
            plan_sports=("swim", "run"),
            swim_days=(1, 4, 6),
        )
        plan = build(inputs, pm.sample_snapshot(TODAY, [60] * 8, [], [5000] * 8))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        kinds = {w["start"]: w["kind"] for w in pe.plan_answer(plan)["weeks"]}
        said = [x for x in warnings_of(plan, "quality_reduced") if "plan no swim quality session" in x["detail"]]
        deloads = [x for x in said if "deload week(s) plan no" in x["detail"]]
        others = [x for x in said if x not in deloads]
        self.assertEqual((len(deloads), len(others)), (1, 1))
        self.assertEqual({kinds[d] for d in deloads[0]["dates"]}, {"deload"})
        self.assertTrue(deloads[0]["detail"].startswith(f"{len(deloads[0]['dates'])} deload week(s) plan no swim"))
        self.assertEqual([kinds[d] for d in others[0]["dates"]], ["b_race"])
        self.assertEqual(
            others[0]["detail"],
            (
                "1 week(s) plan no swim quality session: each is a deload week of the swims (the plan shows it as a B "
                "race week, which the swims do not follow), no week layout fit one in the normal weeks before them "
                "(one hard session a day and the hard-day spacing), and a deload holds no quality session those weeks "
                "had none of"
            ),
        )
        swims = {w.start.isoformat(): w.kind for w in plan["_check"]["multi"].planners["swim"].weeks}
        self.assertEqual(swims[others[0]["dates"][0]], "deload")


class RebuildLateInTheWeekSaysNoQualityDayIsLeft(unittest.TestCase):
    """1.2.2 review: a plan of several sports rebuilt late in its current week, on or after the last day of a
    sport, planned no quality session of it that week (a build week of the grid) and no warning said why:
    quality_said failed and the preview had no commit token. long_dropped already said "no run day of the week is
    left after today" for the long session; quality_reduced says it for the quality session."""

    def rebuilt(self, inputs, snap, later_snap, later_inputs=None):
        import plan_tools as pt

        first = build(inputs, snap)
        self.assertTrue(first["invariants"]["ok"], first["invariants"]["failed"])
        stored = json.loads(json.dumps({**pe.plan_answer(first), "basis": pe.plan_basis(first)}, default=str))
        return pt.build_rebuilt(later_inputs or inputs, later_snap, stored, what_if_runs=False)

    def check(self, plan, week_start, sports):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = {x["detail"] for x in warnings_of(plan, "quality_reduced") if x["dates"] == [week_start]}
        for sport in sports:
            self.assertIn(
                f"this week plans no {sport} quality session: no {sport} day of the week is left after today", said
            )

    def test_a_fitness_plan_rolled_on_the_saturday_of_week_5(self):
        days = dict(run_days=(1, 5), rest_days=(0, 2, 3, 4, 6), bike_days=(1,), swim_days=(1,), long_run_day=5)
        snap = pm.sample_snapshot(D(2027, 11, 28), [8.5] * 8, [3] * 8, [1500] * 8)
        first = tpf.make_inputs(pf.end_for(snap.today, 5), ("run", "bike", "swim"), 9.3, **days)
        later = D(2028, 1, 1)  # the Saturday of week 5, the block's last week
        again = tpf.make_inputs(pf.end_for(later, 5), ("run", "bike", "swim"), 9.3, **days)
        plan = self.rebuilt(first, snap, pm.sample_snapshot(later, [8.5] * 8, [3] * 8, [1500] * 8), again)
        week = next(w for w in pe.plan_answer(plan)["weeks"] if w["start"] == "2027-12-27")
        self.assertEqual((week["week"], week["phase"], week["kind"]), (5, "build", "normal"))
        self.check(plan, "2027-12-27", ("run",))

    def test_a_race_plan_rebuilt_on_its_last_run_day(self):
        inputs = pe.PlanInputs(
            race_date=D(2028, 3, 12),
            race_distance="half",
            plan_sports=("bike", "run"),
            run_days=(1, 3, 5),
            bike_days=(2, 6),
            rest_days=(0, 4),
            long_run_day=5,
        )
        snap = pm.sample_snapshot(TODAY, [30] * 8, [3] * 8, [])
        # the Saturday of week 7, a build week
        plan = self.rebuilt(inputs, snap, pm.sample_snapshot(D(2028, 1, 15), [45] * 8, [3] * 8, []))
        self.assertFalse(
            [
                x
                for x in warnings_of(plan, "acwr_cut") + warnings_of(plan, "acwr_floor")
                if x["dates"] and x["dates"][0] <= "2028-01-16"
            ]
        )  # no load-cap word stands in for it
        self.check(plan, "2028-01-10", ("run",))


class TriathlonEasyRunIsNotLongerThanTheLongRun(unittest.TestCase):
    """1.2.2 review: a small triathlon week with one free run day put what the long run left on it, so a deload
    ran 5.8 km of strides beside a 5.6 km long run and a taper week a 6.5 km easy run beside a 6.2 km one. The
    week's split is held to the long run, as the fewer, longer runs of decision 4 already are."""

    def plan(self):
        inputs = pe.PlanInputs(
            race_date=D(2028, 6, 4),
            sport="tri",
            race_distance="70.3",
            tri_preset="70.3",
            plan_sports=("bike", "run"),
            run_days=(1, 3, 4, 5, 6),
            rest_days=(0, 2),
            long_run_day=5,
        )
        return build(inputs, pm.sample_snapshot(TODAY, [14] * 8, [3] * 8, []))

    def test_no_easy_or_strides_run_is_longer_than_the_weeks_long_run(self):
        plan = self.plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = {w["week"]: w for w in pe.plan_answer(plan)["weeks"]}
        self.assertEqual(run_sessions(plan, 4), [("tue", "strides", 5.6), ("sun", "long", 5.6)])
        self.assertEqual(run_sessions(plan, 26), [("tue", "easy", 6.2), ("sun", "long", 6.2)])
        for w in weeks.values():
            runs = [s for s in w["sessions"] if "sport" not in s and s["km"]]
            longs = [s["km"] for s in runs if s["role"] == "long"]
            for s in runs:
                if longs and s["role"] in ("easy", "strides"):
                    self.assertLessEqual(s["km"], longs[0], (w["week"], s["weekday"]))

    def test_a_plan_of_runs_keeps_its_split(self):
        ctx = mock.Mock(long_share_max=None)
        day = D(2027, 12, 21)
        per_day = {day: pe.Meters(5800.0)}
        long_run = mock.Mock(role="long", distance=pe.Meters(5600.0))
        pe._cap_at_long_run(ctx, [long_run], per_day)
        self.assertEqual(per_day[day], 5800.0)
        ctx.long_share_max, ctx.inputs.blocked_dates = 0.55, ()
        pe._cap_at_long_run(ctx, [long_run], per_day)
        self.assertEqual(per_day[day], 5600.0)


if __name__ == "__main__":
    unittest.main()


class FewRideDaysDefaultToOneQualityRide(unittest.TestCase):
    """Owner's decision 1: a bike A race on three ride days or fewer planned two quality rides and the long ride
    when bike_quality was not given, so no normal week had an easy ride and every week ended short of its target
    (volume_capped "every ride day holds a long or quality ride"). The default there is now one quality ride."""

    FONDO = pe.PlanInputs(
        race_date=D(2028, 4, 30),
        sport="bike",
        race_distance="custom",
        distance_m=110000.0,
        plan_sports=("bike",),
        bike_days=(1, 3, 5),
        long_ride_day=5,
    )
    SNAP = pb.sample_snapshot(TODAY, [4.2, 4.6, 5.2, 3.6, 5.3, 2.8, 4.3, 4.0], 3.0, ftp_w=230, loads={})

    @staticmethod
    def quality_rides(week):
        return [s for s in week["sessions"] if s["role"] in pb.QUALITY_ROLES]

    def test_three_ride_days_keep_an_easy_ride(self):
        plan = build(self.FONDO, self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        normal = weeks_of(plan, "normal")
        self.assertEqual({len(self.quality_rides(w)) for w in normal}, {1})
        # week 1 is too small for one (27 min left of its target, under the 45-minute easy ride: said)
        self.assertEqual([w["week"] for w in normal if not any(s["role"] == "easy" for s in w["sessions"])], [1])
        self.assertFalse([x for x in warnings_of(plan, "volume_capped") if "every ride day" in x["detail"]])
        self.assertEqual(pr.bike_quality(self.FONDO), 1)

    def test_a_count_given_is_kept(self):
        two = build(dataclasses.replace(self.FONDO, bike_quality=2), self.SNAP)
        self.assertEqual(max(len(self.quality_rides(w)) for w in weeks_of(two, "normal")), 2)
        self.assertTrue([x for x in warnings_of(two, "volume_capped") if "every ride day" in x["detail"]])
        none = build(dataclasses.replace(self.FONDO, bike_quality=0), self.SNAP)
        self.assertEqual({len(self.quality_rides(w)) for w in weeks_of(none)}, {0})

    def test_four_ride_days_keep_two(self):
        four = dataclasses.replace(self.FONDO, bike_days=(1, 3, 5, 6))
        self.assertEqual(pr.bike_quality(four), 2)
        plan = build(four, self.SNAP)
        self.assertEqual(max(len(self.quality_rides(w)) for w in weeks_of(plan, "normal")), 2)
        # rest days count: five training days with two of them rest days are three ride days
        self.assertEqual(pr.bike_quality(dataclasses.replace(self.FONDO, bike_days=(), rest_days=(0, 2, 4, 6))), 1)
        self.assertEqual(pr.bike_quality(tbk.GOLDEN["G9"]["inputs"]), 2)  # G9, five ride days: unchanged

    def test_the_what_if_variants_step_from_the_default(self):
        plan = pe.build_plan(self.FONDO, self.SNAP)
        self.assertEqual([v["variant"] for v in plan["what_if"]], ["bike_quality_0", "bike_quality_2"])

    def test_a_bike_race_with_runs_takes_the_same_default(self):
        snap = pm.sample_snapshot(TODAY, [20] * 8, [4.0] * 8, [0] * 8)
        both = dataclasses.replace(self.FONDO, plan_sports=("bike", "run"))
        self.assertEqual(pm.resolved_quality(both, None)["bike"], 1)
        self.assertEqual(pm.resolved_quality(dataclasses.replace(both, bike_days=(1, 2, 3, 5)), None)["bike"], 2)
        self.assertEqual(
            pm.resolved_quality(dataclasses.replace(both, bike_quality=2, quality_given=("bike",)), None)["bike"], 2
        )
        plan = build(both, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        # a ride that supports another race keeps its one, whatever the ride days
        half = pe.PlanInputs(
            race_date=D(2028, 3, 12), race_distance="half", plan_sports=("run", "bike"), bike_days=(1, 2, 3, 5, 6)
        )
        self.assertEqual(pm.resolved_quality(half, None)["bike"], 1)


class NoDeloadBeforeTheTaper(unittest.TestCase):
    """Owner's decision 2: a deload the cadence put in the week before the taper made two or three reduced weeks
    in a row before the race. That week is now a normal week, in every planner, and deload_cadence allows the
    one normal week more before a taper as it does before a B week."""

    @staticmethod
    def kinds(plan):
        return [w["kind"] for w in weeks_of(plan)]

    def assert_none_before_the_taper(self, plan, msg=None):
        kinds = self.kinds(plan)
        self.assertNotIn(("deload", "taper"), list(zip(kinds, kinds[1:])), msg)
        self.assertTrue(plan["invariants"]["ok"], (msg, plan["invariants"]["failed"]))

    def test_g12s_week_before_the_taper_is_a_normal_week(self):
        plan = golden(tsw, "G12")
        self.assertEqual(self.kinds(plan), ["normal"] * 3 + ["deload"] + ["normal"] * 4 + ["taper", "race"])
        self.assert_none_before_the_taper(plan)
        self.assertIn("deload_cadence", plan["invariants"]["checked"])
        week8 = weeks_of(plan)[7]
        self.assertGreaterEqual(week8["sports"]["swim"]["planned"], weeks_of(plan)[6]["sports"]["swim"]["planned"])

    def test_every_golden_race_plan(self):
        for module in (te, tbk, tsw, tm):
            for name in module.GOLDEN:
                self.assert_none_before_the_taper(golden(module, name), name)

    def test_every_planner_at_each_length(self):
        run_snap = te.GOLDEN["G1"]["snapshot"]
        bike, swim, tri = tbk.GOLDEN["G9"], tsw.GOLDEN["G11"], tm.GOLDEN["G13"]
        half = pe.PlanInputs(race_date=TODAY, race_distance="half", plan_sports=("run", "bike"))
        multi_snap = pm.sample_snapshot(TODAY, [30] * 8, [3.0] * 8, [0] * 8)
        skipped = 0
        for n in range(8, 25):
            race = pe.week1_start(TODAY) + dt.timedelta(days=7 * (n - 1) + 6)
            for label, inputs, snap in (
                ("run", pe.PlanInputs(race_date=race), run_snap),
                ("bike", bike["inputs"], bike["snapshot"]),
                ("swim", swim["inputs"], swim["snapshot"]),
                ("tri", tri["inputs"], tri["snapshot"]),
                ("half with rides", half, multi_snap),
            ):
                plan = build(dataclasses.replace(inputs, race_date=race), snap)
                self.assert_none_before_the_taper(plan, (label, n))
                kinds = self.kinds(plan)
                taper = kinds.index("taper") if "taper" in kinds else 0  # a short plan: the race week alone
                skipped += kinds[max(0, taper - 4) : taper] == ["normal"] * 4
        self.assertGreater(skipped, 10)  # the lengths whose cadence fell there: four normal weeks, then the taper

    def test_a_taper_of_the_race_week_alone_keeps_the_deload_before_it(self):
        # G3 (a half marathon in 5 weeks): no taper week, so week 4's deload is the easier week before the race
        self.assertEqual(self.kinds(golden(te, "G3")), ["normal"] * 3 + ["deload", "race"])

    def test_the_cadence_still_holds_everywhere_else(self):
        # five normal weeks before the taper, or four anywhere else, still fail deload_cadence
        plan = golden(te, "G1")
        weeks = [w for w in plan["_check"]["weeks"] if w.kind != "week0"]
        taper = next(i for i, w in enumerate(weeks) if w.kind == "taper")
        last = max(i for i, w in enumerate(weeks[:taper]) if w.kind == "deload")
        weeks[last].kind = "normal"
        self.assertIn("deload_cadence", {r["id"] for r in pe.check_invariants(plan) if not r["ok"]})


class CalendarSessionsOnARestDay(unittest.TestCase):
    """Owner's decision 3: a calendar session of a planned sport on one of the plan's rest days got no word. The
    plan keeps the calendar's sessions as they are, so that day is no rest day; calendar_on_rest_day names it.
    Report only, in every kind of plan."""

    RACE = D(2028, 3, 12)
    MON, FRI = D(2028, 1, 3), D(2028, 1, 14)  # the default rest days are Monday and Friday
    TEXT_ONE = (
        "on the calendar, the {noun} on 2028-01-03 (mon) is on a rest day of the plan: the plan places no "
        "session of its own there and keeps the calendar's as it is, so it does not count on that day as "
        "rest; move it to another day to keep the rest day"
    )

    def cases(self):
        fit_end = pf.end_for(TODAY, 12)
        return (
            ("run", pe.PlanInputs(race_date=self.RACE, race_distance="half")),
            ("bike", pe.PlanInputs(race_date=self.RACE, sport="bike", race_distance="custom", distance_m=120000.0)),
            (
                "swim",
                pe.PlanInputs(
                    race_date=self.RACE, sport="swim", race_distance="custom", distance_m=3800.0, swim_days=(1, 2, 5)
                ),
            ),
            ("run", pe.PlanInputs(race_date=self.RACE, sport="tri", race_distance="70.3", tri_preset="70.3")),
            ("run", pe.PlanInputs(race_date=self.RACE, race_distance="half", plan_sports=("run", "bike"))),
            ("run", tpf.make_inputs(fit_end, ("run", "bike", "swim"), 8.0)),
            ("swim", tpf.make_inputs(fit_end, ("swim",), 2.0)),
        )

    @staticmethod
    def snap(fixed):
        return pm.sample_snapshot(TODAY, tm.RUN_KM, tm.BIKE_H, tm.SWIM_M, fixed=fixed)

    def test_every_kind_of_plan_says_it_and_changes_no_session(self):
        for sport, inputs in self.cases():
            fixed = (pe.FixedSession(self.MON, sport, minutes=40.0),)
            with self.subTest(sport=inputs.sport, goal=inputs.goal, sports=inputs.sports):
                plan = build(inputs, self.snap(fixed))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                said = warnings_of(plan, "calendar_on_rest_day")
                self.assertEqual(len(said), 1, [x["id"] for x in plan["warnings"]])
                self.assertEqual(said[0]["dates"], ["2028-01-03"])
                noun = {"run": "run", "bike": "ride", "swim": "swim"}[sport]
                self.assertEqual(said[0]["detail"], self.TEXT_ONE.format(noun=noun))
                # no race term: a fitness plan says the same text
                for word in ("race", "taper", "peak"):
                    self.assertNotIn(word, said[0]["detail"])
                with mock.patch.object(plan_engine_calendar, "calendar_rest_day_warnings", return_value=[]):
                    silent = build(inputs, self.snap(fixed))
                self.assertEqual(pe.plan_answer(silent)["weeks"], pe.plan_answer(plan)["weeks"])
                self.assertEqual(warnings_of(silent, "calendar_on_rest_day"), [])

    def test_several_sessions_are_one_warning(self):
        inputs = pe.PlanInputs(race_date=self.RACE, sport="tri", race_distance="70.3", tri_preset="70.3")
        fixed = (pe.FixedSession(self.FRI, "swim", minutes=45.0), pe.FixedSession(self.MON, "run", minutes=40.0))
        said = warnings_of(build(inputs, self.snap(fixed)), "calendar_on_rest_day")
        self.assertEqual([x["dates"] for x in said], [["2028-01-03", "2028-01-14"]])
        self.assertEqual(
            said[0]["detail"],
            (
                "on the calendar, the run on 2028-01-03 (mon) and the swim on 2028-01-14 (fri) are on rest days of the "
                "plan: the plan places no session of its own there and keeps the calendar's as they are, so it does "
                "not count on those days as rest; move them to another day to keep the rest days"
            ),
        )
        # a club run every Monday: the first three are named, every date is in "dates"
        weekly = tuple(pe.FixedSession(self.MON + dt.timedelta(days=7 * k), "run", minutes=40.0) for k in range(6))
        many = warnings_of(build(inputs, self.snap(weekly)), "calendar_on_rest_day")
        self.assertEqual(len(many), 1)
        self.assertEqual(len(many[0]["dates"]), 6)
        self.assertIn(
            "the run on 2028-01-17 (mon) and 3 more calendar sessions are on rest days of the plan", many[0]["detail"]
        )

    def test_what_is_not_said(self):
        half = pe.PlanInputs(race_date=self.RACE, race_distance="half")
        tue = self.MON + dt.timedelta(days=1)
        quiet = (
            ("a run on a run day", half, pe.FixedSession(tue, "run", minutes=40.0)),
            ("a sport the plan does not schedule", half, pe.FixedSession(self.MON, "swim", minutes=40.0)),
            (
                "a day that is no rest day of this plan",
                dataclasses.replace(half, rest_days=(4,)),
                pe.FixedSession(self.MON, "run", minutes=40.0),
            ),
            (
                "the race week's Monday is said; a day after the race is not",
                half,
                pe.FixedSession(self.RACE + dt.timedelta(days=1), "run", minutes=40.0),
            ),
            (
                "a session after a fitness block's last day",
                tpf.make_inputs(pf.end_for(TODAY, 4), ("run",), 3.0),
                pe.FixedSession(pf.end_for(TODAY, 4) + dt.timedelta(days=1), "run", minutes=40.0),
            ),
        )
        for label, inputs, f in quiet:
            with self.subTest(case=label):
                self.assertEqual(warnings_of(build(inputs, self.snap((f,))), "calendar_on_rest_day"), [])
        # G14's club swims are on the calendar because the plan schedules no swims: nothing to say
        self.assertEqual(warnings_of(golden(tm, "G14"), "calendar_on_rest_day"), [])


class TriathlonEasyRunsAreNotVeryShort(unittest.TestCase):
    """Owner's decision 4: a triathlon's weeks split their easy km over every free run day, down to the 4 km
    easy minimum (a full's base weeks: five 4.1 km runs beside the rides and swims). A normal or deload week
    whose split would be under 6 km now plans fewer, longer easy runs of the same km, and fewer_run_days names
    the weeks. Rules v7 (1.2.4): the same one warning also names the weeks whose easy runs only the 4 km easy
    minimum merges, as with the rule off. `off` is the same plan with the rule off (tri_easy_min_km at the easy
    minimum)."""

    OFF = dict(pe.RULES, tri_easy_min_km=pe.RULES["easy_min_km"])
    _plans = {}

    @classmethod
    def pair(cls, name):
        if name not in cls._plans:
            case = tm.GOLDEN[name]
            cls._plans[name] = tuple(
                pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"], rules, what_if_runs=False))
                for rules in (pe.RULES, cls.OFF)
            )
        return cls._plans[name]

    @staticmethod
    def easy_runs(week):
        return [
            s
            for s in week["sessions"]
            if (s.get("sport") or "run") == "run" and s["role"] in pe.EASY_ROLES and not s["key"].endswith("-brick")
        ]

    @staticmethod
    def others(week):
        """Everything of the week but its easy and strides runs: the long run, the quality runs, the brick run,
        every ride and swim, the race."""
        return [
            (s["key"], s["date"], s["role"], s.get("km"), s.get("minutes"), s.get("m"))
            for s in week["sessions"]
            if not (
                (s.get("sport") or "run") == "run" and s["role"] in pe.EASY_ROLES and not s["key"].endswith("-brick")
            )
        ]

    def said(self, plan):
        found = warnings_of(plan, "fewer_run_days")
        self.assertLessEqual(len(found), 1)
        return set(found[0]["dates"]) if found else set()

    def test_the_named_weeks_plan_fewer_longer_runs_of_the_same_km(self):
        for name in tm.GOLDEN:
            on, off = self.pair(name)
            self.assertTrue(on["invariants"]["ok"], (name, on["invariants"]["failed"]))
            named, minimum = self.said(on), self.said(off)
            self.assertTrue(named, name)
            for a, b in zip(on["weeks"], off["weeks"]):
                at = (name, a["week"])
                self.assertEqual(a["target_km"], b["target_km"], at)
                self.assertEqual(self.others(a), self.others(b), at)  # the long, quality and brick runs too
                self.assertGreaterEqual(a["planned_km"], b["planned_km"], at)  # the week's run km never drop
                for sport in a.get("sports") or {}:
                    self.assertEqual(a["sports"][sport], b["sports"][sport], at)
                mine, theirs = self.easy_runs(a), self.easy_runs(b)
                if mine == theirs:
                    # rules v7 (1.2.4): a week the rule leaves as it was is named only when the 4 km easy minimum
                    # merges its runs, as with the rule off
                    self.assertEqual(a["start"] in named, a["start"] in minimum, at)
                    continue
                self.assertIn(a["start"], named, at)
                self.assertIn(a["kind"], ("normal", "deload"), at)
                self.assertTrue(1 <= len(mine) < len(theirs), at)
                self.assertLess(min(s["km"] for s in theirs), 6.0, at)
                self.assertGreaterEqual(min(s["km"] for s in mine), 6.0, at)
                self.assertEqual(
                    sum(s["role"] == "strides" for s in mine), sum(s["role"] == "strides" for s in theirs), at
                )
                self.assertLessEqual(max(s["km"] for s in mine), a["long_km"] or 99.0, at)
                self.assertLessEqual({s["date"] for s in mine}, {s["date"] for s in theirs}, at)  # no new run day

    def test_g15s_base_weeks(self):
        on, off = self.pair("G15")
        self.assertEqual([s["km"] for s in self.easy_runs(off["weeks"][1])], [4.1] * 5)
        self.assertEqual([s["km"] for s in self.easy_runs(on["weeks"][1])], [6.9] * 3)
        self.assertEqual((off["weeks"][1]["planned_km"], on["weeks"][1]["planned_km"]), (38.5, 38.7))
        text = warnings_of(on, "fewer_run_days")[0]["detail"]
        # rules v7 (1.2.4): with the taper and race weeks whose runs the 4 km easy minimum merges
        self.assertEqual(
            text,
            (
                "18 week(s) plan fewer, longer easy runs than their free run days would hold (weeks 1-12, 16, 20, 24, "
                "28 and 31-32): split over every free run day the easy runs would be under 6 km each (weeks 1-12, 16, "
                "20, 24 and 28) or under the 4 km easy minimum (weeks 31-32), so the same km are on fewer run days; the "
                "long run, a quality run and a brick run stay as they are"
            ),
        )

    def test_taper_race_and_b_weeks_keep_their_runs(self):
        on, off = self.pair("G16")
        kinds = {w["start"]: w["kind"] for w in on["weeks"]}
        changed = {a["start"] for a, b in zip(on["weeks"], off["weeks"]) if self.easy_runs(a) != self.easy_runs(b)}
        self.assertLessEqual({kinds[d] for d in changed}, {"normal", "deload"})
        short = {w["kind"] for w in on["weeks"] if any(s["km"] < 6.0 for s in self.easy_runs(w))}
        self.assertLessEqual({"taper", "race", "b_race"}, short)  # they still split down to the easy minimum
        # rules v7 (1.2.4): and are named when the easy minimum leaves a free run day without a run
        self.assertLessEqual({"taper", "race", "b_race"}, {kinds[d] for d in self.said(on) - changed})

    def test_a_week_whose_km_fit_no_fewer_runs_keeps_them(self):
        # G14 week 4 (a deload): 11.7 km of easy running is over one run's easy cap (11.1 km), so it stays two
        # runs of 5.8 km; rules v7 (1.2.4) names it for the 4 km easy minimum (two runs on five free run days),
        # as with the rule off
        on, off = self.pair("G14")
        week = on["weeks"][4]
        self.assertEqual((week["week"], week["kind"]), (4, "deload"))
        self.assertEqual([s["km"] for s in self.easy_runs(week)], [5.8, 5.8])
        self.assertEqual(week, off["weeks"][4])
        self.assertIn(week["start"], self.said(on))
        self.assertIn(week["start"], self.said(off))
        self.assertIn("under the 4 km easy minimum (weeks 1, 4,", warnings_of(on, "fewer_run_days")[0]["detail"])

    def test_a_week_the_load_cap_cuts_keeps_its_shorter_runs(self):
        # G14 week 1: the load cap (rule 12) cuts a run there, so the week is built with its three shorter runs,
        # as before; the cut is the one the plan had. Rules v7 (1.2.4) names it for the 4 km easy minimum only
        # (three runs on five free run days), as with the rule off
        on, off = self.pair("G14")
        week = on["weeks"][1]
        self.assertEqual(week["week"], 1)
        self.assertEqual(week, off["weeks"][1])
        self.assertEqual([s["km"] for s in self.easy_runs(week)], [5.0, 4.0, 5.0])
        self.assertIn(week["start"], self.said(on))
        self.assertIn(week["start"], self.said(off))
        self.assertIn("under the 4 km easy minimum (weeks 1, 4,", warnings_of(on, "fewer_run_days")[0]["detail"])
        self.assertEqual(
            [x["detail"] for x in warnings_of(on, "acwr_cut")], [x["detail"] for x in warnings_of(off, "acwr_cut")]
        )
        mp = golden(tm, "G14")["_check"]["multi"]
        self.assertEqual(pm._fewer_weeks_the_cap_cut({"_check": {"multi": mp}}), set())

    def test_other_plans_keep_the_easy_minimum(self):
        # a half marathon with rides, a plan of runs and a fitness plan: the rule is the triathlon's
        half = pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", plan_sports=("run", "bike"))
        snap = pm.sample_snapshot(TODAY, [22] * 8, [3.0] * 8, [0] * 8)
        cases = [(half, snap), (te.GOLDEN["G1"]["inputs"], te.GOLDEN["G1"]["snapshot"])]
        cases += [(tpf.GOLDEN[n]["inputs"], tpf.GOLDEN[n]["snapshot"]) for n in ("G18", "G19")]
        for inputs, snapshot in cases:
            plan = build(inputs, snapshot)
            # rules v7 (1.2.4): every plan with runs but a triathlon (a plan of runs such as G1, a run on a week
            # layout such as the half with rides and G18-G19) names the weeks whose runs the 4 km easy minimum
            # merges, never by the triathlon's 6 km
            for x in warnings_of(plan, "fewer_run_days"):
                self.assertIn("under the 4 km easy minimum", x["detail"])
                self.assertNotIn("fewer, longer", x["detail"])
            self.assertFalse(any(w.easy_runs_fewer for w in plan["_check"]["weeks"]))
        on = pe.plan_answer(build(half, snap))
        off = pe.plan_answer(pe.build_plan(half, snap, self.OFF, what_if_runs=False))
        self.assertEqual(on["weeks"], off["weeks"])
        self.assertTrue(any(s["km"] < 6.0 for w in on["weeks"] for s in self.easy_runs(w)))

    def test_the_days_and_the_week_numbers(self):
        mon = D(2027, 11, 29)
        days = [mon + dt.timedelta(days=k) for k in (1, 2, 3, 5)]
        self.assertEqual(pe._spread_days(days[:3], 2, None), [days[0], days[2]])  # 2 of 3: the first and last
        self.assertEqual(pe._spread_days(days[:2], 1, None), [days[1]])  # 1 of 2: the second
        self.assertEqual(pe._spread_days(days, 2, None), [days[1], days[3]])
        self.assertEqual(pe._spread_days(days, 3, None), [days[0], days[2], days[3]])
        self.assertEqual(sorted(pe._spread_days(days[:2], 1, days[0])), [days[0]])  # the strides run's day stays
        self.assertEqual(sorted(pe._spread_days(days, 2, days[0])), [days[0], days[3]])
        self.assertEqual(pe._spread_days(days, 4, None), days)
        self.assertEqual(pm.week_numbers_text([4]), "week 4")
        self.assertEqual(pm.week_numbers_text([3, 1, 2]), "weeks 1-3")
        self.assertEqual(pm.week_numbers_text([1, 2, 3, 5, 7, 8]), "weeks 1-3, 5 and 7-8")
