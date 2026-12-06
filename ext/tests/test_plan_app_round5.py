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
    "bike": pe.PlanInputs(
        race_date=A, sport="bike", race_distance="custom", distance_m=120000.0, b_races=(pe.BRace(B, "bike"),)
    ),
    "swim": pe.PlanInputs(
        race_date=A, sport="swim", race_distance="custom", distance_m=3800.0, b_races=(pe.BRace(B, "swim"),)
    ),
    "tri": pe.PlanInputs(
        race_date=A, sport="tri", race_distance="70.3", tri_preset="70.3", b_races=(pe.BRace(B, "tri_olympic"),)
    ),
    "run_bike": pe.PlanInputs(
        race_date=A, race_distance="half", plan_sports=("run", "bike"), b_races=(pe.BRace(B, "run"),)
    ),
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
                for o in (
                    pe.Override("rest", date=day),
                    pe.Override("easy", date=day),
                    pe.Override("cap_km", date=day, km=5.0),
                    pe.Override("cap_long", date=day, km=5.0),
                    pe.Override("swap", date=day, date_b=day - dt.timedelta(days=1)),
                ):
                    with self.subTest(plan=name, day=day.isoformat(), kind=o.kind):
                        out = refused(inputs, o)
                        self.assertEqual(len(out), 1, out)
                        rule = out[0]["rule"]
                        self.assertNotIn(rule, ("no_session_that_day", "unknown_session"), out)
                        if pm.combined(inputs):
                            self.assertEqual(
                                (rule, out[0]["value"], out[0]["limit"]),
                                (pe.RACE_SESSION_RULE, day.isoformat(), pe.RACE_SESSION_LIMIT),
                            )
                        elif o.kind in ("easy",) or (name == "run" and o.kind in ("cap_km", "cap_long")):
                            self.assertEqual(rule, pe.RACE_SESSION_RULE)


class EasyWithItsUnit(unittest.TestCase):
    """App test 7b: an easy edit with minutes and no sport was refused as `unit` with no limit, where the docs say
    the unit names the sport (minutes a ride). An edit that takes no size with the plan's own unit applies (the
    unit sizes nothing, as km on a run plan's easy); another sport's unit is refused with the unit it takes."""

    def hard_day(self, name, sport):
        base = pe.build_plan(PLANS[name], snapshot(), what_if_runs=False)
        return D.fromisoformat(
            next(
                s["date"]
                for w in base["weeks"]
                for s in w["sessions"]
                if s.get("sport") == sport
                and s["role"] in ("sweetspot", "threshold", "technique", "vo2", "intervals", "css")
                and s["date"] > "2027-12-20"
            )
        )

    def test_the_unit_names_the_sport_and_sizes_nothing(self):
        for name, sport, unit in (
            ("tri", "bike", "minutes"),
            ("run_bike", "bike", "minutes"),
            ("bike", "bike", "minutes"),
            ("swim", "swim", "m"),
        ):
            with self.subTest(plan=name):
                o = pe.Override("easy", date=self.hard_day(name, sport), **{unit: 45.0})
                plan = pe.build_plan(dataclasses.replace(PLANS[name], overrides=(o,)), snapshot(), what_if_runs=False)
                self.assertEqual(plan["overrides"]["refused"], [])
                self.assertEqual(plan["overrides"]["applied"], [o.echo()])

    def test_another_sports_unit_is_refused_with_the_unit_it_takes(self):
        o = pe.Override("easy", date=self.hard_day("bike", "bike"), km=5.0)
        out = refused(PLANS["bike"], o)
        self.assertEqual([(r["rule"], r["value"], r["limit"]) for r in out], [("unit", "km", "minutes")])


VERDICT_RANK = {"feasible": 0, "ambitious": 1, "unrealistic": 2}


class QualityResolvedAndWhatIfChecks(unittest.TestCase):
    """App test 7e: a 70.3 echoed quality_per_week 2 (the run plan's default) and planned one quality run a week,
    and a what-if variant turned the verdict ambitious with nothing to say why. The answer gives the counts the
    plan resolved (quality_resolved), and each variant the checks it fails that the base passes (checks_failed)
    and the other way round (checks_passed)."""

    def test_a_triathlon_says_the_counts_it_plans_and_why_a_variant_is_worse(self):
        snap = pm.sample_snapshot(TODAY, [40] * 8, [8.0] * 8, [4000] * 8)
        plan = pe.plan_answer(pe.build_plan(pt.plan_inputs(TODAY, "2028-06-04", sport="tri", tri_preset="70.3"), snap))
        self.assertEqual(plan["inputs"]["quality_per_week"], 2)
        self.assertEqual(plan["quality_resolved"], {"run": 1, "bike": 1, "swim": 1})
        weeks = [w for w in plan["weeks"] if w["kind"] == "normal"]
        runs_q = {
            sum(
                1
                for s in w["sessions"]
                if s.get("sport") == "run"
                and s["role"] not in ("easy", "long", "recovery", "strides", "race", "b_race")
            )
            for w in weeks
        }
        self.assertLessEqual(max(runs_q), 1)
        self.assertEqual(plan["feasibility"]["verdict"], "feasible")
        worse = [v for v in plan["what_if"] if VERDICT_RANK[v["verdict"]] > 0]
        self.assertTrue(worse)
        for v in plan["what_if"]:
            with self.subTest(variant=v["variant"]):
                self.assertIn("checks_failed", v)
                self.assertIn("checks_passed", v)
                if VERDICT_RANK[v["verdict"]] > 0:
                    self.assertTrue(v["checks_failed"], v)
        self.assertEqual(next(v for v in worse if v["variant"] == "bike_quality_2")["checks_failed"], ["swim.peak_m"])

    def test_checks_changed(self):
        base = {
            "feasibility": {
                "checks": [
                    {"id": "weeks", "ok": True},
                    {"id": "peak_min", "sport": "bike", "ok": True},
                    {"id": "peak_m", "sport": "swim", "ok": False},
                ]
            }
        }
        other = {
            "feasibility": {
                "checks": [
                    {"id": "weeks", "ok": True},
                    {"id": "peak_min", "sport": "bike", "ok": False},
                    {"id": "peak_m", "sport": "swim", "ok": True},
                ]
            }
        }
        self.assertEqual(
            pe.checks_changed(base, other), {"checks_failed": ["bike.peak_min"], "checks_passed": ["swim.peak_m"]}
        )


class CorrectedGoalIsTheFastestThatPasses(unittest.TestCase):
    """App test 8g (D-goal): a 10K's corrected goal was Garmin's prediction rounded up, while feasibility called a
    goal 30 s faster feasible: it was no fastest goal in reach. It is the fastest goal that passes every goal check,
    up to the whole minute; a goal out of reach races at it."""

    def snap(self):
        return dataclasses.replace(
            pm.sample_snapshot(TODAY, [40, 42, 38, 44, 41, 43, 40, 44], [0] * 8, [0] * 8, lt_pace_s=240.0),
            prediction_s=(("10k", 47 * 60),),
        )

    def plan(self, goal):
        return pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="10k", goal_time_s=goal),
            self.snap(),
            what_if_runs=False,
        )

    def goal_checks(self, plan):
        return {c["id"]: c["ok"] for c in plan["feasibility"]["checks"] if c["id"].startswith("goal")}

    def test_the_corrected_goal_passes_and_a_minute_faster_does_not(self):
        out = self.plan(36 * 60)
        corrected = out["feasibility"]["corrected_goal_s"]
        self.assertEqual(corrected, 46 * 60)  # 3% under 0:47:00 is 0:45:35, up to the whole minute
        self.assertFalse(all(self.goal_checks(out).values()))
        self.assertTrue(all(self.goal_checks(self.plan(corrected)).values()))
        self.assertFalse(all(self.goal_checks(self.plan(corrected - 60)).values()))
        self.assertTrue(all(self.goal_checks(self.plan(46 * 60 + 30)).values()))
        self.assertEqual(out["race"]["race_pace"], pe.pace_text(10000.0 / corrected))
        text = next(w["detail"] for w in out["warnings"] if w["id"] == "goal_beyond_feasible")
        self.assertIn("10K race-pace steps use the corrected goal 0:46:00 (4:36/km)", text)

    def test_a_plan_without_a_goal_still_paces_from_the_prediction(self):
        out = self.plan(None)
        self.assertEqual(out["feasibility"]["corrected_goal_s"], 47 * 60)
        self.assertEqual(out["race"]["race_pace"], pe.pace_text(10000.0 / (47 * 60)))


def race_sessions(plan):
    return [s for w in plan["weeks"] for s in w["sessions"] if s["role"] in ("race", "b_race")]


class RaceSessionsCarryTheirNumbers(unittest.TestCase):
    """App test 8a: a triathlon's race session had minutes null and km the sum of its legs; a B race km 0.0 and
    minutes null, and in a run plan no sport, so a bike B race read as a 0 km run while the load model counted
    its 180 minutes. A B race now has its sport, the minutes the load model counts and km null; a triathlon's
    race the event's minutes and km null (its legs are in its structure)."""

    def test_a_bike_b_race_in_a_run_plan(self):
        inputs = pe.PlanInputs(race_date=A, race_distance="half", b_races=(pe.BRace(B, "bike"),))
        plan = pe.build_plan(inputs, snapshot(), what_if_runs=False)
        b = next(s for s in race_sessions(plan) if s["role"] == "b_race")
        self.assertEqual((b["sport"], b["km"], b["minutes"]), ("bike", None, 180))
        loads = {x["date"]: x["minutes"] for x in plan["acwr"].get("b_races") or []}
        self.assertEqual(loads.get(B.isoformat(), b["minutes"]), b["minutes"])

    def test_every_plan_types_race_sessions(self):
        for name, inputs in PLANS.items():
            with self.subTest(plan=name):
                plan = pe.build_plan(inputs, snapshot(), what_if_runs=False)
                loads = {x["date"]: x["minutes"] for x in plan["acwr"].get("b_races") or []}
                for s in race_sessions(plan):
                    self.assertIsNotNone(s["minutes"], s)
                    if s["role"] == "b_race":
                        self.assertIsNone(s["km"], s)
                        # a run B race has no sport, as every run session (G7 kept its bytes there)
                        self.assertEqual(
                            s.get("sport", "run"),
                            {"run": "run", "bike": "bike", "swim": "swim", "tri_olympic": "tri"}[
                                next(b.kind for b in inputs.b_races)
                            ],
                        )
                        self.assertNotEqual(s.get("sport"), "run")
                        self.assertEqual(loads.get(s["date"], s["minutes"]), s["minutes"])
                if name == "tri":
                    race = next(s for s in race_sessions(plan) if s["role"] == "race")
                    self.assertIsNone(race["km"])
                    self.assertEqual(race["minutes"], plan["race"]["event_minutes"])


class RacePaceName(unittest.TestCase):
    """App test 8b: race.marathon_pace was answered for a 10K and a custom race too, beside race_pace. A marathon
    and a half answer marathon_pace, every other distance race_pace only."""

    def test_each_distance_names_its_race_pace_once(self):
        snap = dataclasses.replace(snapshot(), prediction_s=(("10k", 47 * 60), ("half", 6000), ("marathon", 12600)))
        for dist, km, key in (
            ("marathon", None, "marathon_pace"),
            ("half", None, "marathon_pace"),
            ("10k", None, "race_pace"),
            ("5k", None, "race_pace"),
            ("custom", 15.0, "race_pace"),
        ):
            with self.subTest(distance=dist):
                inputs = pe.PlanInputs(race_date=A, race_distance=dist, distance_m=km * 1000.0 if km else None)
                race = pe.build_plan(inputs, snap, what_if_runs=False)["race"]
                other = "race_pace" if key == "marathon_pace" else "marathon_pace"
                self.assertIn(key, race)
                self.assertIsNotNone(race[key])
                self.assertNotIn(other, race)


def swim_plan(goal):
    """A fictional 1.5 km swim in a 25 yd pool (G12's weeks, with a threshold pace)."""
    from test_plan_swim import G12_WEEKS, swim_inputs, swim_snapshot

    inputs = swim_inputs(
        D(2028, 2, 6),
        1500.0,
        swim_days=(0, 2, 4, 6),
        rest_days=(1, 5),
        run_days=(0, 2, 3, 4, 6),
        swim_quality=1,
        pool_length_m=22.86,
        goal_time_s=goal,
    )
    snap = swim_snapshot(D(2027, 11, 24), G12_WEEKS, pool_m=22.86, pace_s=128.0, gap=None)
    return pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))


class SwimRaceStepInMetres(unittest.TestCase):
    """App test 8d: a 1.5 km race in a 25 yd plan read "1640 yd race". The race step is in metres, its own unit,
    at its pace per 100 m, with the pace per 100 yd beside it."""

    def test_a_yard_pool_race(self):
        race = next(s for w in swim_plan(40 * 60)["weeks"] for s in w["sessions"] if s["role"] == "race")
        self.assertRegex(race["structure"], r"^1500 m race at [\d:-]+/100 m \([\d:-]+/100 yd\)$")


class SwimRacePaceIsTheRaceSteps(unittest.TestCase):
    """App test 8c: race.race_pace_100m (and _100yd) kept the goal's pace while the race step raced at the
    corrected goal (the goal out of reach). The race block gives the pace the race step uses, and the goal's own
    as goal_pace_100m (and _100yd) beside it when the two differ."""

    def test_an_out_of_reach_goal(self):
        import plan_swim

        plan = swim_plan(18 * 60)
        corrected = plan["feasibility"]["corrected_goal_s"]
        self.assertIsNotNone(corrected)
        race = next(s for w in plan["weeks"] for s in w["sessions"] if s["role"] == "race")
        self.assertEqual(plan["race"]["race_pace_100m"], plan_swim.pace_text(1500.0 / corrected))
        self.assertEqual(plan["race"]["race_pace_100yd"], plan_swim.pace_text(1500.0 / corrected, plan_swim.YARD_M))
        self.assertEqual(plan["race"]["goal_pace_100m"], plan_swim.pace_text(1500.0 / (18 * 60)))
        self.assertEqual(plan["race"]["goal_pace_100yd"], plan_swim.pace_text(1500.0 / (18 * 60), plan_swim.YARD_M))
        lo, hi = race["steps"][0]["speed_mps"]
        self.assertLessEqual(lo, 1500.0 / corrected + 1e-9)
        self.assertGreaterEqual(hi, 1500.0 / corrected - 1e-9)

    def test_a_goal_in_reach_has_one_pace(self):
        import plan_swim

        race = swim_plan(40 * 60)["race"]
        self.assertNotIn("goal_pace_100m", race)
        self.assertEqual(race["race_pace_100m"], plan_swim.pace_text(1500.0 / (40 * 60)))


class BrickKm(unittest.TestCase):
    """App test 8e: a week's planned_km leaves the brick runs out (they count toward load, not toward the runs'
    weekly km), and nothing gave their km without summing the sessions. A week with a brick answers brick_km."""

    def test_a_triathlon_week_with_a_brick(self):
        plan = pe.build_plan(PLANS["tri"], snapshot(), what_if_runs=False)
        with_brick = 0
        for w in plan["weeks"]:
            bricks = [s for s in w["sessions"] if s["key"].endswith("-brick")]
            if bricks:
                with_brick += 1
                self.assertEqual(w["brick_km"], round(sum(s["km"] for s in bricks), 1))
                runs = [
                    s
                    for s in w["sessions"]
                    if s.get("sport", "run") == "run"
                    and s["role"] not in ("race", "b_race")
                    and not s["key"].endswith("-brick")
                ]
                self.assertEqual(w["planned_km"], round(sum(s["km"] for s in runs), 1))
            else:
                self.assertNotIn("brick_km", w)
        self.assertGreater(with_brick, 0)


class HeldLongSessionsAfterTheWeeksPasses(unittest.TestCase):
    """The warning-number checker in the synthetic fuzz (round 5): b_race_capped's "the long run is held at 7.0
    km" (or "the long ride ... at 65 min") was written when rule 7 capped it, before the week's own later passes
    (a small week's cut, a long ride that gives way so an easy ride fits), which then left the day 6.7 km or no
    long ride; a long ride held under one easy ride (45 min) said "held at 30 min" beside the day's easy ride;
    and volume_capped's "then the load cap's cut left the week at 50.6 of 83.2 km" summed the metres before
    rounding, beside a planned_km of 50.7. Fictional fuzz inputs (today 2026-11-25)."""

    T = D(2026, 11, 25)

    def plan(self, run, bike, swim, fixed=(), snap=None, **kw):
        s = pm.sample_snapshot(self.T, run, bike, swim, fixed=tuple(fixed), **(snap or {}))
        return pe.plan_answer(pe.build_plan(pe.PlanInputs(**kw), s, what_if_runs=False))

    def held(self, plan, text):
        import test_plan_warning_numbers as twn

        self.assertEqual(twn.problems(plan), [])
        said = [x["detail"] for x in plan["warnings"] if x["id"] in ("b_race_capped", "volume_capped")]
        self.assertTrue(any(text in d for d in said), said)

    def test_a_small_week_takes_the_held_long_run_further(self):
        # (the long run's yield to one easy run, 1.2.0 app test, then takes the held 8.8 km long run to 7.2 km)
        plan = self.plan(
            [20.0, 19.0, 18.0, 17.0, 16.0, 15.0, 14.0, 13.0],
            [5.0] * 8,
            [0.0] * 8,
            snap=dict(lt_pace_s=None, ftp_w=220, swim_pace_s=140, loads=False, garmin_gap=0.03),
            race_date=D(2027, 3, 11),
            rest_days=(0,),
            run_days=(1, 2, 4, 6),
            long_run_day=6,
            race_distance="5k",
            b_races=(pe.BRace(D(2027, 2, 24), "tri_olympic"),),
        )
        self.held(plan, "; then fitting the week's target left it at ")

    def test_a_long_ride_held_under_one_easy_ride_is_no_long_ride(self):
        fixed = (
            pe.FixedSession(D(2026, 12, 28), "swim", hard=True, long=False, minutes=45.0, own=False),
            pe.FixedSession(D(2026, 12, 7), "run", hard=False, long=True, minutes=None, own=False),
            pe.FixedSession(D(2026, 12, 18), "swim", hard=False, long=False, minutes=60.0, own=False),
        )
        plan = self.plan(
            [60.0] * 8,
            [1.0, 1.0, 1.0, 0.0, 0.0, 1.0, 0.0, 1.0],
            [10000.0, 9428.6, 8857.1, 8285.7, 7714.3, 7142.9, 6571.4, 6000.0],
            fixed,
            dict(lt_pace_s=None, ftp_w=160, swim_pace_s=160, loads=True, garmin_gap=0.03),
            race_date=D(2027, 1, 31),
            rest_days=(0, 6),
            run_days=(1, 2, 3, 4, 5),
            long_run_day=3,
            sport="tri",
            race_distance="full",
            tri_preset="full",
            swim_days=(2, 3),
            long_swim_day=3,
            pool_length_m=25.0,
            b_races=(pe.BRace(D(2026, 12, 22), "run"),),
        )
        self.held(plan, "it would be under 45 min; the minutes it loses are not made up")

    def test_a_held_long_ride_that_gives_way_says_so(self):
        fixed = (
            pe.FixedSession(D(2026, 12, 4), "swim", hard=True, long=False, minutes=45.0, own=False),
            pe.FixedSession(D(2026, 12, 22), "bike", hard=True, long=True, minutes=None, own=False),
        )
        plan = self.plan(
            [0.0] * 8,
            [3.0] * 6 + [0.6, 1.2],
            [15000.0] * 8,
            fixed,
            dict(lt_pace_s=None, ftp_w=160, swim_pace_s=120, loads=True, garmin_gap=0.1),
            race_date=D(2027, 1, 24),
            rest_days=(0,),
            run_days=(1, 2, 3, 4, 5, 6),
            long_run_day=6,
            sport="tri",
            race_distance="70.3",
            tri_preset="70.3",
            brick_day=5,
            long_ride_day=4,
            bike_quality=1,
            swim_days=(1, 3, 5, 6),
            pool_length_m=50.0,
            b_races=(pe.BRace(D(2026, 12, 5), "tri_olympic"),),
            blocked_dates=(D(2026, 12, 3),),
        )
        self.held(plan, "; then fitting the week's target left no long ride that day")

    def test_a_held_long_run_that_is_an_easy_run_follows_the_load_cap(self):
        # the long run is an easy run of 4.2 km beside a B race, and the load cap's cut takes it to 4.0 km
        fixed = (
            pe.FixedSession(D(2027, 1, 4), "bike", hard=True, long=False, minutes=None, own=False),
            pe.FixedSession(D(2026, 12, 20), "bike", hard=False, long=False, minutes=None, own=False),
        )
        plan = self.plan(
            [0.0] * 8,
            [1.0, 0.9, 0.9, 0.8, 0.8, 0.7, 0.7, 0.6],
            [2500.0] * 8,
            fixed,
            dict(lt_pace_s=270, ftp_w=280, swim_pace_s=160, loads=True, garmin_gap=0.03),
            race_date=D(2027, 2, 6),
            rest_days=(1, 2),
            run_days=(0, 3, 4, 5, 6),
            long_run_day=5,
            sport="tri",
            race_distance="full",
            tri_preset="full",
            swim_days=(0, 5, 6),
            long_swim_day=5,
            b_races=(pe.BRace(D(2026, 12, 22), "tri_olympic"),),
        )
        self.held(plan, "; then the load cap's cut (acwr_cut) left it at 4.0 km")

    def test_the_then_clause_is_the_weeks_planned_km(self):
        fixed = (
            pe.FixedSession(D(2026, 12, 25), "run", hard=False, long=True, minutes=45.0, own=False),
            pe.FixedSession(D(2026, 12, 17), "run", hard=True, long=False, minutes=60.0, own=False),
        )
        plan = self.plan(
            [80.0] * 8,
            [5.0] * 8,
            [2792.9, 5012.6, 4509.4, 3829.8, 3453.6, 4199.1, 2405.0, 4938.5],
            fixed,
            dict(lt_pace_s=270, ftp_w=320, swim_pace_s=120, loads=True, garmin_gap=0.0),
            race_date=D(2027, 2, 7),
            rest_days=(3, 5),
            run_days=(0, 1, 2, 4, 6),
            long_run_day=6,
            race_distance="marathon",
            blocked_dates=tuple(D(2026, 12, d) for d in range(6, 13)),
        )
        # C1 (1.2.0): the calendar's hard run counts toward its week (2026-12-14), whose easy runs then fit under
        # the cap; the then-clause is checked on a later capped week the load cap cut
        week = next(w for w in plan["weeks"] if w["start"] == "2026-12-28")
        self.held(plan, f"left the week at {week['planned_km']} of ")


class ThresholdAnchorNamesGarminsPrediction(unittest.TestCase):
    """App test 8h: threshold_anchor_conflict in a custom 15 km plan said "the 10K pace", which read like a 10K
    plan's text: it is Garmin's 10K prediction (or the 10K pace converted from the 5K prediction), whatever the
    race."""

    def test_the_text_names_the_prediction(self):
        lt = pe.MetersPerSecond(4.0)
        base = pm.sample_snapshot(TODAY, [40] * 8, [0] * 8, [0] * 8, lt_pace_s=250.0)
        for preds, said in (
            ((("10k", int(round(10000 / (0.95 * lt)))),), "Garmin's 10K prediction pace "),
            (((("5k", 22 * 60)),), "the 10K pace from Garmin's 5K prediction "),
        ):
            with self.subTest(said=said):
                warnings = []
                pe.anchored_bands(lt, dataclasses.replace(base, prediction_s=preds), pe.RULES, warnings)
                self.assertEqual([w["id"] for w in warnings], ["threshold_anchor_conflict"])
                self.assertTrue(warnings[0]["detail"].startswith(said), warnings[0]["detail"])


class QualityNotKeptReason(unittest.TestCase):
    """App test 6i: quality_not_kept said "the week is too small for the session" for every week, beside a week
    whose swim_quality_dropped said "no open swim day" (calendar swims took the days). It gives the reasons the
    weeks' own warnings give."""

    def plan(self, fixed):
        snap = pm.sample_snapshot(
            TODAY,
            [40, 42, 38, 44, 40, 43, 41, 42],
            [4.0] * 8,
            [3000] * 8,
            swim_pace_s=150.0,
            fixed=tuple(pe.FixedSession(d, "swim", minutes=40.0) for d in fixed),
        )
        inputs = pt.plan_inputs(
            TODAY,
            "2028-03-12",
            sport="tri",
            tri_preset="sprint",
            swim_quality="1",
            bike_quality="1",
            swim_days="tue,thu,sat",
        )
        return pe.build_plan(inputs, snap, what_if_runs=False)

    def test_a_week_with_no_open_swim_day_says_so(self):
        # week 1 starts Mon 29 Nov 2027; calendar swims on its Tuesday and Thursday leave the Saturday
        plan = self.plan((D(2027, 11, 30), D(2027, 12, 2)))
        open_day = [
            x for x in plan["warnings"] if x["id"] == "swim_quality_dropped" and "no open swim day" in x["detail"]
        ]
        self.assertTrue(open_day)
        kept = next(
            x for x in plan["warnings"] if x["id"] == "quality_not_kept" and x["detail"].startswith("swim_quality")
        )
        # owner's Claude-app test 5.1: a week's technique swim takes no slot of the week layout, so week 1 (whose
        # technique swim had no open day) is not among the weeks that plan fewer quality swims than the layout
        # gave them, and is never called too small; its own warning gives the reason, which reads as "no open day"
        self.assertFalse({d for x in open_day for d in x["dates"]} & set(kept["dates"]))
        self.assertTrue(all(pm._quality_why(x) == "open_day" for x in open_day))
        self.assertEqual(
            pm._quality_why({"id": "swim_quality_downgraded", "detail": "week 6: the week is too small"}), "small"
        )

    def test_weeks_only_too_small_say_only_that(self):
        plan = self.plan(())
        kept = next(
            x for x in plan["warnings"] if x["id"] == "quality_not_kept" and x["detail"].startswith("swim_quality")
        )
        self.assertIn(": the week is too small for the session (the swim warnings", kept["detail"])
        self.assertNotIn("open day", kept["detail"])


if __name__ == "__main__":
    unittest.main()
