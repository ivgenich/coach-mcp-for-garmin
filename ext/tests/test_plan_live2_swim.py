"""The owner's second live test of the 1.2.0 release candidate: swim findings (F3, F5, F7, F9, N6). Standard library
only; the athletes are fictional (synthetic snapshots shaped like the findings, never the owner's numbers)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
import plan_swim
import plan_tri
from test_plan_swim import G11_WEEKS, swim_snapshot

D = dt.date
TODAY = D(2027, 11, 24)
RUN_KM = [40, 42, 38, 44, 40, 43, 41, 42]
SWIM_M = [5000, 5200, 4800, 5400, 5000, 5200, 5100, 5300]


def _plan(inputs, snap):
    return pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))


def _swim(race, distance_m, **kw):
    return pe.PlanInputs(race_date=race, race_distance="custom", distance_m=distance_m, sport="swim", **kw)


def _race_step(plan):
    race = next(s for w in plan["weeks"] for s in w["sessions"] if s["role"] == "race")
    return race["steps"][0]


class SwimGoalOutOfReachRacesAtTheCorrectedGoal(unittest.TestCase):
    """F7: a swim goal the threshold check rejects (a fictional 1500 m in 0:24:00 on a 2:00/100 m threshold: 1.25
    x the threshold speed, the check's limit 1.03) was `unrealistic` with corrected_goal 0:30:00, yet its race
    step was paced at the goal (1:35-1:37/100 m) and no warning said so. The race step now uses the corrected
    goal, and goal_beyond_feasible names both paces, alone and in a plan of several sports."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, [0] * 8, SWIM_M)

    def _check(self, plan):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(plan["feasibility"]["corrected_goal"], "0:30:00")
        step = _race_step(plan)
        self.assertEqual(step["pace_100m"], "1:58-2:02")  # 1500 m in 0:30:00 is 2:00/100 m, +-1.5%
        text = next(w["detail"] for w in plan["warnings"] if w["id"] == "goal_beyond_feasible")
        self.assertIn("goal pace 1:36/100 m is out of reach", text)
        self.assertIn("the corrected goal 0:30:00 (2:00/100 m)", text)

    def test_a_swim_race(self):
        self._check(_plan(_swim(D(2028, 3, 5), 1500.0, goal_time_s=24 * 60, swim_threshold_s=120.0), self.SNAP))

    def test_a_swim_race_with_runs(self):
        inputs = _swim(
            D(2028, 3, 5),
            1500.0,
            goal_time_s=24 * 60,
            swim_threshold_s=120.0,
            plan_sports=("swim", "run"),
            run_days=(1, 3, 6),
            swim_quality=1,
        )
        self._check(_plan(inputs, self.SNAP))

    def test_a_goal_within_reach_keeps_its_pace(self):
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, goal_time_s=30 * 60, swim_threshold_s=120.0), self.SNAP)
        self.assertNotIn("goal_beyond_feasible", [w["id"] for w in plan["warnings"]])
        self.assertEqual(_race_step(plan)["pace_100m"], "1:58-2:02")
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, goal_time_s=29 * 60 + 30, swim_threshold_s=120.0), self.SNAP)
        self.assertNotIn("goal_beyond_feasible", [w["id"] for w in plan["warnings"]])  # 1.017 x: within 1.03
        self.assertIsNone(plan["feasibility"]["corrected_goal"])


class CappedWeekSaysTheMetresItSwims(unittest.TestCase):
    """F3: a swim week held at the longest swim (volume_capped) with a blocked date printed the metres placed
    plus the blocked date's share as what "the week ends at" (5433 of 5800 m of a week that swims 3500 m). It now
    prints the metres placed (sports.swim.planned) and names the blocked share on its own."""

    def test_the_blocked_share_is_said_apart(self):
        blocked = D(2028, 1, 11)  # week 7's Tuesday
        snap = swim_snapshot(TODAY, [(1900, 1900, 1900)] * 8)
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, swim_days=(1, 3, 5), long_swim_day=5, blocked_dates=(blocked,)), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = next(w for w in plan["weeks"] if w["start"] <= blocked.isoformat() <= w["end"])
        text = next(
            x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == [week["start"]]
        )
        planned, target = week["sports"]["swim"]["planned"], week["sports"]["swim"]["target"]
        self.assertLess(planned, target - 1900)
        self.assertIn(
            f"so the week ends at {planned} of {target} m (2 swims); the blocked date(s) "
            f"{blocked.isoformat()} take their share (1933 m)",
            text,
        )


class LongSwimDroppedSaysTheLayoutsReason(unittest.TestCase):
    """F9: a 5K with swims, run_days mon, wed, fri, sun and no swim_days or rest_days: the rest days not given
    are tue, thu and sat, so the swims have Sunday only, which holds the long run. long_swim_dropped said "no open
    swim day for the long swim (next to another hard swim, blocked or in a B window)", none of which the week had,
    and nothing said the swims had one day or which argument gives them more."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, [0] * 8, [3600] * 8)

    def test_one_swim_day_holding_the_long_run(self):
        inputs = pe.PlanInputs(
            race_date=D(2028, 2, 27),
            race_distance="5k",
            plan_sports=("run", "swim"),
            run_days=(0, 2, 4, 6),
            rest_days=(1, 3, 5),
            quality_per_week=1,
        )
        plan = _plan(inputs, self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        texts = [x["detail"] for x in plan["warnings"] if x["id"] == "long_swim_dropped"]
        self.assertTrue(texts)
        for text in texts:
            self.assertNotIn("blocked or in a B window", text)
            self.assertIn(
                "the swims have one day a week (sun), the swim days (tue, thu, sat, sun, the default) "
                "less the rest days (tue, thu, sat), and the week layout gives it to the long run on sun",
                text,
            )
            self.assertIn("give swim_days with more days, or other rest_days, for a long swim", text)

    def test_more_swim_days_name_what_the_layout_put_there(self):
        class Layout:  # a week layout that put the long run on Sunday and a run quality session on Wednesday
            layouts = {D(2028, 1, 3): plan_tri.WeekLayout({"run": 6}, {"run": (2,)}, None)}

        inputs = pe.PlanInputs(
            race_date=D(2028, 2, 27), race_distance="5k", plan_sports=("run", "swim"), swim_days=(2, 6), rest_days=(1,)
        )
        ctx = pe.Context(
            inputs, self.SNAP, pe.RULES, pe.Paces(None, None, pe.RULES), pe.Meters(0.0), pe.Meters(0.0), [], {}, [], []
        )
        ctx.layout = Layout()
        text = plan_swim.layout_long_text(pe.Week(6, D(2028, 1, 3), "build", "normal"), ctx)
        self.assertEqual(
            text,
            "no day for the long swim: the week layout fits it on none of the swim days (wed, "
            "sun): they hold a run quality session on wed, the long run on sun (one hard session "
            "a day and the hard-day spacing)",
        )


class BRaceWindowDaysSwimLess(unittest.TestCase):
    """F5: a swim plan with a swim B race on a Sunday split its B week's metres evenly over its easy swims, so the
    Saturday before the race (a mini-taper day) got the week's largest easy swim, as large as the Tuesday's. The
    easy swims on B window days now take the day's factor of a full day's swim (mini-taper 0.6, recovery 0.5),
    as the run planner's easy days do."""

    def test_the_day_before_a_b_race_is_the_smaller_easy_swim(self):
        b_day = D(2028, 2, 20)
        snap = swim_snapshot(TODAY, G11_WEEKS)
        plan = _plan(_swim(D(2028, 3, 19), 3800.0, b_races=(pe.BRace(b_day, "swim"),)), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        swims = {s["date"]: s for w in plan["weeks"] for s in w["sessions"] if s.get("sport") == "swim"}
        before, tuesday = swims["2028-02-19"], swims["2028-02-15"]
        self.assertEqual((before["role"], tuesday["role"]), ("easy", "easy"))
        self.assertLessEqual(before["m"], 0.6 * tuesday["m"] + 100)  # at most its share, in whole 100 m
        after, thursday = swims["2028-02-22"], swims["2028-02-24"]  # a recovery day against a normal one
        self.assertLessEqual(after["m"], 0.5 * thursday["m"] + 100)
        text = next(x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and "week 12" in x["detail"])
        self.assertIn("the easy swim(s) on 2028-02-19, in a B race's window, take their share", text)

    def test_window_shares_are_relative(self):
        ctx = _plan_ctx(_swim(D(2028, 3, 19), 3800.0, b_races=(pe.BRace(D(2028, 2, 20), "swim"),)))
        mini, tue, rec = D(2028, 2, 19), D(2028, 2, 15), D(2028, 2, 21)
        self.assertEqual(
            plan_swim.window_shares({tue: "easy", mini: "easy", D(2028, 2, 13): "long"}, ctx), {tue: 1.0, mini: 0.6}
        )
        self.assertEqual(plan_swim.window_shares({mini: "easy", rec: "easy"}, ctx), {mini: 1.0, rec: 0.5 / 0.6})
        sizes = plan_swim._window_sizes({tue: 1.0, mini: 0.6}, 2700.0, 1200.0)  # 1012 m under the shortest
        self.assertEqual(sizes, {tue: 1500.0, mini: 1200.0})


class OneQualitySwimRotates(unittest.TestCase):
    """N6: with one quality swim a week (a triathlon's default swim_quality 1) every build and peak week swam the
    same threshold set; the kind never changed. A normal build or peak week's quality swim now takes threshold and
    intervals in turn (the turn moves on only in a week whose layout holds a quality swim), as a plan of several
    sports rotates its one quality run; base weeks keep technique."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, [4, 4.5, 4, 5, 4, 4.5, 4, 4.5], SWIM_M)

    def _kinds(self, plan):
        return [
            s["role"]
            for w in plan["weeks"]
            if w["kind"] == "normal" and w["phase"] in ("build", "peak")
            for s in w["sessions"]
            if s.get("sport") == "swim" and s["role"] in plan_swim.QUALITY_SWIMS
        ]

    def test_triathlons_take_threshold_and_intervals_in_turn(self):
        for preset, race in (("olympic", D(2028, 5, 14)), ("70.3", D(2028, 6, 4)), ("full", D(2028, 7, 30))):
            with self.subTest(preset=preset):
                plan = _plan(
                    pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset), self.SNAP
                )
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                kinds = self._kinds(plan)
                self.assertGreaterEqual(len(kinds), 4, kinds)
                self.assertEqual(kinds, [("threshold", "intervals")[k % 2] for k in range(len(kinds))])

    def test_a_swim_plan_with_one_quality_swim(self):
        plan = _plan(_swim(D(2028, 3, 19), 3800.0, swim_quality=1), swim_snapshot(TODAY, G11_WEEKS))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        kinds = self._kinds(plan)
        self.assertEqual(kinds, [("threshold", "intervals")[k % 2] for k in range(len(kinds))])
        self.assertGreaterEqual(kinds.count("intervals"), 2)

    def test_the_turn_waits_for_a_week_with_a_quality_swim_and_base_keeps_technique(self):
        weeks = [
            pe.Week(n, D(2028, 1, 3) + dt.timedelta(days=7 * n), phase, kind)
            for n, (phase, kind) in enumerate(
                [
                    ("base", "normal"),
                    ("build", "normal"),
                    ("build", "normal"),
                    ("build", "deload"),
                    ("build", "normal"),
                    ("peak", "normal"),
                ]
            )
        ]
        no_slot = weeks[2].start
        kinds = plan_swim.kinds_by_week(weeks, pe.RULES, 1, lambda w: 0 if w.start == no_slot else 1)
        self.assertEqual(
            kinds, [("technique",), ("threshold",), ("intervals",), ("threshold",), ("intervals",), ("threshold",)]
        )
        self.assertEqual(
            plan_swim.kinds_by_week(weeks, pe.RULES, 2)[1:3], [("threshold", "intervals"), ("threshold", "intervals")]
        )  # two a week: unchanged

    def test_an_interval_turn_the_dose_cap_cannot_hold_swims_the_threshold_set(self):
        # a sprint's small swim weeks: 10% of the week holds no 8 x 50 interval set, 18% holds the threshold set
        snap = pm.sample_snapshot(TODAY, RUN_KM, [4, 4.5, 4, 5, 4, 4.5, 4, 4.5], [3600] * 8)
        plan = _plan(
            pe.PlanInputs(race_date=D(2028, 3, 12), sport="tri", race_distance="sprint", tri_preset="sprint"), snap
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        kinds = self._kinds(plan)
        self.assertTrue(kinds)
        self.assertEqual(set(kinds), {"threshold"})


class DefaultLongSwimDayIsNoWarning(unittest.TestCase):
    """N8: long_swim_day_not_a_swim_day said "the long-swim day (sun) is not a swim day" to an athlete who never
    gave long_swim_day (Sunday is the default), as if they had made a mistake. Only a long_swim_day the athlete
    gave warns now; the default that is not a swim day is a neutral assumption."""

    SNAP = swim_snapshot(TODAY, G11_WEEKS)

    def _ids(self, plan):
        return [w["id"] for w in plan["warnings"]], {a["id"]: a for a in plan["assumptions"]}

    def test_the_default_sunday_off_the_swim_days_is_an_assumption(self):
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, swim_days=(0, 2, 5)), self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        warnings, assumptions = self._ids(plan)
        self.assertNotIn("long_swim_day_not_a_swim_day", warnings)
        self.assertEqual(
            assumptions["long_swim_day"]["detail"],
            "no long_swim_day given, and the default (sun) is not one of the swim days: the long swims "
            "go on another swim day",
        )

    def test_a_given_long_swim_day_off_the_swim_days_still_warns(self):
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, swim_days=(0, 2, 5), long_swim_day=3), self.SNAP)
        warnings, assumptions = self._ids(plan)
        self.assertIn("long_swim_day_not_a_swim_day", warnings)
        self.assertNotIn("long_swim_day", assumptions)

    def test_a_given_sunday_off_the_swim_days_warns(self):
        # verifier of final6 (F6): a long_swim_day of sun the athlete gave got the assumption "no long_swim_day
        # given", as the inputs could not tell it from the default
        import plan_tools as pt

        for inputs in (
            _swim(D(2028, 3, 5), 1500.0, swim_days=(1, 3, 5), long_swim_day=6, long_swim_day_given=True),
            pt.plan_inputs(
                TODAY,
                race_date="2028-03-05",
                sport="swim",
                distance_km="1.5",
                swim_days="tue,thu,sat",
                long_swim_day="sun",
            ),
        ):
            with self.subTest(given=inputs.long_swim_day_given):
                self.assertTrue(inputs.long_swim_day_given)
                self.assertEqual(inputs.echo()["long_swim_day"], "sun")
                plan = _plan(inputs, self.SNAP)
                warnings, assumptions = self._ids(plan)
                self.assertIn("long_swim_day_not_a_swim_day", warnings)
                self.assertNotIn("long_swim_day", assumptions)
                self.assertEqual(plan["inputs"]["long_swim_day"], "sun")
        default = pt.plan_inputs(
            TODAY, race_date="2028-03-05", sport="swim", distance_km="1.5", swim_days="tue,thu,sat"
        )
        self.assertFalse(default.long_swim_day_given)
        self.assertNotIn("long_swim_day", default.echo())

    def test_a_triathlon_with_a_given_sunday_warns(self):
        import plan_tools as pt

        inputs = pt.plan_inputs(
            TODAY,
            race_date="2028-04-16",
            sport="tri",
            tri_preset="olympic",
            swim_days="mon,wed,sat",
            long_swim_day="sun",
        )
        self.assertTrue(inputs.long_swim_day_given)
        warnings, assumptions = self._ids(_plan(inputs, pm.sample_snapshot(TODAY, RUN_KM, [4] * 8, SWIM_M)))
        self.assertIn("long_swim_day_not_a_swim_day", warnings)
        self.assertNotIn("long_swim_day", assumptions)

    def test_a_triathlon_with_the_default_says_no_warning(self):
        snap = pm.sample_snapshot(TODAY, RUN_KM, [4] * 8, SWIM_M)
        inputs = pe.PlanInputs(
            race_date=D(2028, 4, 16), race_distance="olympic", sport="tri", tri_preset="olympic", swim_days=(0, 2, 5)
        )
        plan = _plan(inputs, snap)
        warnings, assumptions = self._ids(plan)
        self.assertNotIn("long_swim_day_not_a_swim_day", warnings)
        self.assertIn("long_swim_day", assumptions)


class YardPoolPacesPer100Yards(unittest.TestCase):
    """F10: a 25 yd pool's sets are in yards, but their paces were per 100 m ("10 x (100 yd threshold at
    2:07-2:13/100 m ...)"), while the swimmer reads the clock per 100 yd. The structure and the Garmin workout's
    text now give a yard pool's paces per 100 yd, and each step and session carries pace_100yd beside
    pace_100m; a metre pool keeps per 100 m. The m/s targets Garmin takes do not change."""

    SNAP = swim_snapshot(TODAY, G11_WEEKS)

    def _swims(self, pool):
        plan = _plan(
            _swim(D(2028, 3, 5), 1500.0, swim_threshold_s=120.0, pool_length_m=pool, goal_time_s=30 * 60), self.SNAP
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        return plan, [s for w in plan["weeks"] for s in w["sessions"] if s.get("sport") == "swim" and s["steps"]]

    def _leaves(self, steps):
        for st in steps:
            yield from (self._leaves(st["steps"]) if st["type"] == "repeat" else [st])

    def test_a_yard_pool(self):
        import plan_dto

        plan, swims = self._swims(25 * plan_swim.YARD_M)
        paced = [s for s in swims if s["pace_100m"]]
        self.assertTrue(paced)
        for s in paced:
            self.assertIn("/100 yd", s["structure"])
            if s["role"] == "race":  # app test 8d: the race in metres, per 100 m, and per 100 yd beside it
                self.assertRegex(s["structure"], r"^1500 m race at [\d:-]+/100 m \([\d:-]+/100 yd\)$")
                continue
            self.assertNotIn("/100 m", s["structure"])
            for st in self._leaves(s["steps"]):
                if "speed_mps" in st:
                    slow, fast = st["speed_mps"]
                    want = (
                        f"{plan_swim.pace_text(fast, plan_swim.YARD_M)}-{plan_swim.pace_text(slow, plan_swim.YARD_M)}"
                    )
                    self.assertEqual(st["pace_100yd"], want)
                    self.assertIn(f"at {want}/100 yd", s["structure"])
            self.assertIsNotNone(s["pace_100yd"])
            text = plan_dto.render(plan_dto.workout_dto(s))
            self.assertIn("/100 yd", text)
            self.assertNotIn("/100 m", text)
        # 2:00/100 m is 1:50/100 yd (x 0.9144)
        self.assertEqual(plan_swim.pace_text(100.0 / 120.0, plan_swim.YARD_M), "1:50")
        self.assertEqual(plan["race"]["race_pace_100yd"], "1:50")
        self.assertEqual(plan["race"]["race_pace_100m"], "2:00")

    def test_a_metre_pool_keeps_per_100_m(self):
        import plan_dto

        plan, swims = self._swims(25.0)
        paced = [s for s in swims if s["pace_100m"]]
        self.assertTrue(paced)
        for s in paced:
            self.assertIn("/100 m", s["structure"])
            self.assertNotIn("pace_100yd", s)
            self.assertIn("/100 m", plan_dto.render(plan_dto.workout_dto(s)))
        self.assertNotIn("race_pace_100yd", plan["race"])


class LongSwimIsTheWeeksLongest(unittest.TestCase):
    """Rule 1 of the swims (owner decision for 1.2.0, A9): the long swim is the week's longest swim. A swimmer whose
    recent swims (2400 m) were longer than the long swim a 1500 m race allows (1600 m) kept them as easy,
    technique and quality swims beside it. Every other swim of a week with a long swim now stops at the long
    swim; the metres that holds back go to a free swim day when one can take a swim (the split already gives
    every free day one), else they are not placed and volume_capped says so with their numbers. Weeks without
    a long swim (week 0, deloads) stop at the last long swim too (RuleOneHoldsWeeksWithoutALongSwim)."""

    SNAP = swim_snapshot(TODAY, [(2400, 2000, 2000)] * 8)

    def _plan(self, swim_days=(1, 3, 6)):
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, swim_days=swim_days, long_swim_day=6), self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        return plan

    def test_no_swim_is_longer_than_its_weeks_long_swim(self):
        plan = self._plan()
        weeks = 0
        for w in plan["weeks"]:
            swims = [s for s in w["sessions"] if s.get("sport") == "swim" and s["role"] not in ("race", "b_race")]
            longs = [s["m"] for s in swims if s["role"] == "long"]
            if longs:
                weeks += 1
                self.assertLessEqual(max(s["m"] for s in swims), max(longs), w["week"])
        self.assertGreater(weeks, 5)
        week1 = plan["weeks"][1]
        self.assertEqual(week1["sports"]["swim"], {"unit": "m", "target": 6400, "planned": 4800, "long": 1600})
        text = next(
            x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == [week1["start"]]
        )
        self.assertEqual(
            text,
            "week 1: no swim is longer than 1600 m (the week's long swim is its longest swim), so "
            "the week ends at 4800 of 6400 m (3 swims); the other 1600 m are not placed: no free "
            "swim day for another easy swim",
        )
        # week 0 has no long swim: its easy swims stop at the plan's first long swim (verifier of final6 F1)
        self.assertEqual([s["m"] for s in plan["weeks"][0]["sessions"]], [1600, 1600])

    def test_a_free_swim_day_takes_the_metres_it_can(self):
        # a fourth swim day: the split gives it a swim, so the week reaches its target under the long swim's size
        plan = self._plan(swim_days=(1, 3, 5, 6))
        week1 = plan["weeks"][1]
        swims = [s["m"] for s in week1["sessions"] if s.get("sport") == "swim"]
        self.assertEqual(len(swims), 4)
        self.assertLessEqual(max(swims), week1["sports"]["swim"]["long"])
        self.assertGreaterEqual(week1["sports"]["swim"]["planned"], week1["sports"]["swim"]["target"] - 400)


class RuleOneKeepsTheQualitySwims(unittest.TestCase):
    """Verifier of final6: rule 1 holds every swim of a week with a long swim at that long swim, and the quality
    swims' dose caps were shares of the metres it holds. A week of two swims, each at most the 1600 m long swim,
    held 3200 m: 18% of it (576 m) is under the smallest threshold set (6 x 100) and 10% (320 m) under the
    smallest interval set (8 x 50), so every quality swim of a two-swim week became a technique swim
    (swim_quality_downgraded), a whole triathlon block without intensity. The dose caps are now shares of the
    metres before rule 1's hold, never so large that the week's quality work leaves under 70% of what it swims
    easy (a three-swim build week keeps both its threshold and its interval swim)."""

    SNAP = swim_snapshot(TODAY, [(2400, 2000, 2000)] * 8)

    def _plan(self, swim_days, pool=None):
        snap = self.SNAP if pool is None else swim_snapshot(TODAY, [(2400, 2000, 2000)] * 8, pool_m=pool)
        built = pe.build_plan(
            _swim(D(2028, 3, 5), 1500.0, swim_days=swim_days, long_swim_day=6, pool_length_m=pool),
            snap,
            what_if_runs=False,
        )
        plan = pe.plan_answer(built)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        for w in built["_check"]["ctx"].all_weeks:  # rule 4: at least 70% of every week's metres easy
            self.assertTrue(plan_swim._hard_share_ok(w.sessions, pe.RULES), w.number)
        return plan

    def _build_weeks(self, plan):
        return [
            w
            for w in plan["weeks"]
            if w["kind"] == "normal" and w["phase"] in ("build", "peak") and w["sports"]["swim"]["long"]
        ]

    def test_a_two_swim_build_week_keeps_its_threshold_swim(self):
        plan = self._plan((1, 6))
        weeks = self._build_weeks(plan)
        self.assertGreaterEqual(len(weeks), 4)
        downgraded = {d for x in plan["warnings"] if x["id"] == "swim_quality_downgraded" for d in x["dates"]}
        for w in weeks:
            swims = [s for s in w["sessions"] if s.get("sport") == "swim"]
            self.assertEqual(len(swims), 2, w["week"])
            self.assertLessEqual(max(s["m"] for s in swims), w["sports"]["swim"]["long"], w["week"])
            self.assertIn("threshold", [s["role"] for s in swims], w["week"])
            self.assertFalse({s["date"] for s in swims} & downgraded, w["week"])

    def test_a_three_swim_build_week_keeps_both_quality_swims(self):
        # a 25 yd pool too: its swims round down to whole 100 yd (1600 m is 1554 m), so the bound takes the metres
        # the swims will hold, not the held targets (else the larger threshold set passed 30% of the week and its
        # interval swim became a technique swim; in a triathlon the coordinator then gave the swim's quality
        # turn away for the whole plan)
        for pool in (None, 25 * plan_swim.YARD_M):
            with self.subTest(pool=pool):
                plan = self._plan((1, 3, 6), pool)
                weeks = self._build_weeks(plan)
                self.assertGreaterEqual(len(weeks), 4)
                for w in weeks:
                    roles = sorted(s["role"] for s in w["sessions"] if s.get("sport") == "swim")
                    self.assertEqual(roles, ["intervals", "long", "threshold"], w["week"])


class RuleOneHoldsWeeksWithoutALongSwim(unittest.TestCase):
    """Verifier of final6 (F1): rule 1 capped every swim of a week with a long swim at that long swim, but a week
    with none (week 0, a deload) kept its swims' uncapped sizes. A fictional swimmer of 7000 m a week with three
    swim days and a 1500 m race swam 3 x 1600 m in the build weeks and 3 x 1800 m in the deload after them, 12%
    more than the build weeks, and 2 x 2300 m in week 0. Such a week now stops at the last long swim, at its
    share of that week's target (week 0: at the plan's first long swim), so a deload is never heavier than the
    normal week before it."""

    def test_a_deload_swims_less_than_the_build_week_before_it(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [40] * 8, [4] * 8, [7000] * 8, swim_pace_s=110.0)
        race = pe.monday(D(2026, 11, 25)) + dt.timedelta(days=7 * 16 + 5)
        plan = _plan(_swim(race, 1500.0, swim_days=(1, 3, 6), long_swim_day=6), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = plan["weeks"]
        deloads = 0
        last_long = None
        for before, w in zip(weeks, weeks[1:]):
            swims = [s["m"] for s in w["sessions"] if s.get("sport") == "swim" and s["role"] not in ("race", "b_race")]
            if before["sports"]["swim"]["long"]:
                last_long = before["sports"]["swim"]["long"]
            if w["kind"] == "deload" and before["kind"] == "normal":
                deloads += 1
                self.assertLessEqual(w["sports"]["swim"]["planned"], before["sports"]["swim"]["planned"], w["week"])
                self.assertLessEqual(max(swims), last_long, w["week"])
        self.assertGreaterEqual(deloads, 2)
        week0, week1 = weeks[0], weeks[1]
        self.assertEqual(week0["kind"], "week0")
        self.assertLessEqual(max(s["m"] for s in week0["sessions"]), week1["sports"]["swim"]["long"])
        self.assertLessEqual(week0["sports"]["swim"]["planned"], week1["sports"]["swim"]["planned"])
        # owner's Claude-app test 5.6: a deload whose long swim the factor takes under 1500 m swims a 1500 m long
        # swim when the week holds twice that, so the deloads here have a long swim and the taper week does not
        self.assertEqual(weeks[4]["sports"]["swim"]["long"], 1500)
        taper = next(w for w in weeks if w["kind"] == "taper")
        self.assertIsNone(taper["sports"]["swim"]["long"])
        self.assertLessEqual(max(s["m"] for s in taper["sessions"] if s.get("sport") == "swim"), last_long)
        text = next(
            x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == [taper["start"]]
        )
        self.assertIn(
            "(the week has no long swim of its own, so its swims stop at the last long swim before it, "
            "scaled to this week's metres)",
            text,
        )

    def test_a_plan_with_no_long_swims_keeps_its_sizes(self):
        # a sprint (750 m): no long swim in any week, so week 0 and the deloads keep their swims' sizes
        plan = _plan(_swim(D(2028, 3, 5), 750.0, swim_days=(1, 3, 6)), swim_snapshot(TODAY, [(2400, 2000, 2000)] * 8))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse(any(w["sports"]["swim"]["long"] for w in plan["weeks"]))
        self.assertFalse(any("the week has no long swim" in x["detail"] for x in plan["warnings"]))


class HeldMetresNameTheSwimDaysTaken(unittest.TestCase):
    """Verifier of final6 (F5): volume_capped said the metres the long swim holds back were "not placed: no free
    swim day for another easy swim" when the athlete's swim days were there but taken (a calendar swim, a B
    race, or in a plan of several sports the layout's long run or long ride), so it read as if they had given
    none. It now names the swim days taken."""

    def test_a_calendar_swim_on_a_swim_day_is_named(self):
        snap = dataclasses.replace(
            swim_snapshot(TODAY, [(2400, 2000, 2000)] * 8), fixed=(pe.FixedSession(D(2027, 11, 30), "swim"),)
        )
        plan = _plan(_swim(D(2028, 3, 5), 1500.0, swim_days=(1, 3, 6), long_swim_day=6), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        text = next(
            x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == ["2027-11-29"]
        )
        self.assertTrue(
            text.endswith(
                "are not placed: no other swim day is open for another easy swim (the week's "
                "other sessions, a calendar swim or a B race take 2027-11-30)"
            ),
            text,
        )
        self.assertNotIn("no free swim day", text)


def _plan_ctx(inputs):
    snap = swim_snapshot(TODAY, G11_WEEKS)
    return pe.build_plan(inputs, snap, what_if_runs=False)["_check"]["ctx"]


if __name__ == "__main__":
    unittest.main()
