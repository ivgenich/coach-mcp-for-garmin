"""Regressions from the owner's second live test of the 1.2.0 release candidate (multisport plans, overrides and
texts). Every athlete here is fictional: synthetic numbers only."""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
import plan_ride as pr
from test_plan_bike import GOLDEN as BIKE
from test_plan_engine import GOLDEN, TODAY, _snap
from test_plan_multi import GOLDEN as MULTI
from test_plan_swim import GOLDEN as SWIM

D = dt.date


class AmbitiousGoalNamesOnePace(unittest.TestCase):
    """F4: goal_beyond_feasible's ambitious branch printed the prediction check's limit pace beside the corrected
    goal (Garmin's prediction rounded up), two different numbers in one unlabelled clause."""

    def test_one_pace_with_its_time_and_label(self):
        snap = _snap(
            TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 14.0, lt=3.5, predictions=(("10k", 50 * 60), ("5k", 23 * 60 + 50))
        )
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 2, 13), race_distance="10k", goal_time_s=48 * 60), snap, what_if_runs=False
        )
        self.assertEqual(plan["feasibility"]["verdict"], "ambitious")
        text = next(w["detail"] for w in plan["warnings"] if w["id"] == "goal_beyond_feasible")
        # the prediction check passes a goal up to 3% faster than 0:50:00: 0:48:30 (4:51/km)
        self.assertEqual(
            text,
            "goal pace 4:48/km is faster than 4:51/km (0:48:30), the fastest goal feasibility "
            "passes without calling it ambitious; 10K race-pace steps keep the goal pace",
        )
        self.assertNotIn("corrected goal", text)


class ThresholdAnchorWarningNeedsAThresholdSession(unittest.TestCase):
    """F6: threshold_anchor_conflict warned that the threshold band was narrowed in a 5K plan with
    quality_per_week 0, which has no session in that band."""

    SNAP = _snap(
        TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 14.0, lt=4.5, predictions=(("5k", 20 * 60 + 30), ("10k", 43 * 60 + 20))
    )

    def _plan(self, quality):
        inputs = pe.PlanInputs(
            race_date=D(2028, 2, 13),
            race_distance="5k",
            run_days=(0, 1, 3, 5, 6),
            rest_days=(2, 4),
            long_run_day=5,
            quality_per_week=quality,
        )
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
    return pe.build_plan(
        pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset, **kw),
        snap,
        what_if_runs=False,
    )


class BrickRunRefusalNamesThePlan(unittest.TestCase):
    """N4: a long_run_day edit onto a brick day of a 70.3 was refused one_run_per_day with the calendar's words, "a
    run is already on the calendar", while the run there is the plan's own brick run."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, [4000] * 8)

    def test_the_refusal_says_it_is_the_brick_run(self):
        race = D(2028, 6, 4)
        plan = pe.plan_answer(_tri("70.3", race, self.SNAP))
        brick = next(
            s for w in plan["weeks"] if w["kind"] == "normal" for s in w["sessions"] if s["key"].endswith("-brick")
        )
        day = D.fromisoformat(brick["date"])
        start = day - dt.timedelta(days=day.weekday())
        edit = pe.Override("long_run_day", week_start=start, weekday=day.weekday())
        refused = _tri("70.3", race, self.SNAP, overrides=(edit,))["overrides"]["refused"]
        self.assertEqual(
            [(r["rule"], r["value"], r["limit"]) for r in refused],
            [
                (
                    "one_run_per_day",
                    brick["date"],
                    "the plan already has a run that day (the brick run after the long ride)",
                )
            ],
        )

    def test_a_calendar_run_keeps_the_calendar_words(self):
        snap = _snap(TODAY, RUN_KM, 16.0, lt=3.6, fixed=(pe.FixedSession(D(2028, 1, 8)),))  # a Saturday
        edit = pe.Override("long_run_day", week_start=D(2028, 1, 3), weekday=5)
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 3, 19), race_distance="half", overrides=(edit,)), snap, what_if_runs=False
        )
        self.assertEqual(
            [(r["rule"], r["limit"]) for r in plan["overrides"]["refused"]],
            [("one_run_per_day", "a run is already on the calendar")],
        )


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
                    short = [
                        x
                        for x in plan["warnings"]
                        if x["id"] == "long_short_of_race" and x["detail"].startswith("the plan's longest bike session")
                    ]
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

    SNAP = dataclasses.replace(
        pm.sample_snapshot(TODAY, RUN_KM, [4.0] * 8, [4000] * 8), longest_ride_8w_s=pe.Seconds(3.5 * 3600)
    )
    WEEKS = ["2028-01-03", "2028-01-10", "2028-01-24", "2028-01-31"]

    def _plan(self):
        return _tri(
            "70.3",
            D(2028, 6, 4),
            self.SNAP,
            brick_day=2,
            bike_days=(1, 2, 3, 5, 6),
            bike_quality=2,
            quality_given=("bike",),
        )

    def test_the_run_gets_its_quality_session_on_the_freed_day(self):
        plan = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = {w["start"]: w for w in pe.plan_answer(plan)["weeks"]}
        for start in self.WEEKS:
            sessions = weeks[start]["sessions"]
            run_q = [s for s in sessions if (s.get("sport") or "run") == "run" and s["role"] in pe.QUALITY_ROLES]
            ride_q = [
                s for s in sessions if s.get("sport") == "bike" and s["role"] in ("sweetspot", "threshold", "intervals")
            ]
            self.assertEqual((len(run_q), len(ride_q)), (1, 1), start)
            self.assertGreaterEqual(weeks[start]["sports"]["bike"]["long"], 195, start)  # 155 before
        reduced = [x for x in plan["warnings"] if x["id"] == "quality_reduced" and " run " in x["detail"]]
        self.assertFalse(set(self.WEEKS) & {d for x in reduced for d in x["dates"]})

    def test_the_warnings_say_the_ride_count_given_is_not_kept(self):
        warnings = self._plan()["warnings"]
        held = next(x for x in warnings if x["id"] == "quality_too_small" and "layout first gave" in x["detail"])
        self.assertEqual(held["dates"], self.WEEKS)
        kept = next(x for x in warnings if x["id"] == "quality_not_kept")
        self.assertTrue(set(self.WEEKS) <= set(kept["dates"]), kept)

    def test_the_quality_left_out_names_the_rides_given(self):
        # re-review of N1: with the brick on Wednesday the build and peak weeks hold the two quality rides given
        # and no run quality (brick_run_quality) or quality swim (quality_reduced), and nothing tied that to the
        # bike_quality given; they now say so and name the what-if that shows one quality ride
        plan = self._plan()
        weeks = {
            w.start.isoformat(): q
            for w, q in (
                (w, plan["_check"]["multi"].layout.week_quality.get(w.start, {})) for w in plan["_check"]["multi"].grid
            )
        }
        for wid, sport in (("brick_run_quality", "run"), ("quality_reduced", "swim")):
            x = next(x for x in plan["warnings"] if x["id"] == wid and f" {sport} " in f" {x['detail']} ")
            n = sum(1 for d in x["dates"] if weeks.get(d, {}).get("bike", 0) >= 2)
            self.assertGreater(n, 0, wid)
            self.assertIn(
                f"; {n} of them hold the 2 quality rides bike_quality gives, each on a hard day of its own "
                f"(the what_if variant bike_quality_1 plans one)",
                x["detail"],
            )
        variants = [
            v["variant"]
            for v in pe.build_plan(dataclasses.replace(self._plan()["_check"]["multi"].inputs), self.SNAP)["what_if"]
        ]
        self.assertIn("bike_quality_1", variants)


class RideCapKeepsALayoutThatHeld(unittest.TestCase):
    """Fuzz after N1: a ride cap or a slot given back moves a week's hard days, and so the hard-day spacing the
    next week starts from. An olympic with bike_quality 2 and swims on mon, sat and sun had its 2027-01-11 week
    given back its second quality ride after the week before had moved its long swim onto Sunday: that week then
    had no layout, and a plan the first layout fit failed no_week_layout."""

    def test_the_plan_builds_with_the_caps_of_the_last_layout_that_held(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [60] * 8, [0] * 8, [0] * 8)
        inputs = pe.PlanInputs(
            race_date=D(2027, 3, 27),
            sport="tri",
            race_distance="olympic",
            tri_preset="olympic",
            bike_quality=2,
            rest_days=(2, 4),
            run_days=(0, 1, 3, 5, 6),
            swim_days=(0, 5, 6),
            long_swim_day=5,
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        capped = next(
            w for w in plan["warnings"] if w["id"] == "quality_too_small" and "first gave them" in w["detail"]
        )
        # the weeks keep their caps: given back, a week had no layout. D-hard (owner's Claude-app test) lays its
        # weeks out with the long swim Monday after the weekend pair (warning hard_days_relaxed), so the capped
        # weeks are others than 2027-01-11
        self.assertEqual(capped["dates"], ["2026-12-28", "2027-01-04"])


class RideCapNeverCostsTheRides(unittest.TestCase):
    """Re-review of N1: capping a quality-ride slot the bike planner could not fill took the rides' only spare day.
    A 70.3 riding Wednesday (the long ride) and Sunday, Sunday also the long swim's and the long run's day: the
    capped Sunday went to the run's threshold session, so the day had no room for the easy ride, the week planned
    60 of 68 minutes, and since each week grows from what was planned the bike build stalled at its long ride
    (1820 minutes of rides in all became 955). The cap is kept only when it costs the week no ride time."""

    def _plan(self):
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [80.0] * 8,
            [2.0, 1.9, 1.8, 1.7, 1.5, 1.4, 1.3, 1.2],
            [7000.0] * 8,
            lt_pace_s=340,
            ftp_w=280,
            swim_pace_s=160,
            loads=True,
            garmin_gap=0.03,
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 3, 28),
            rest_days=(4, 5),
            run_days=(0, 1, 2, 3, 6),
            long_run_day=6,
            sport="tri",
            race_distance="70.3",
            tri_preset="70.3",
            long_ride_day=2,
            bike_days=(2, 6),
            swim_days=(1, 3, 6),
            pool_length_m=22.86,
        )
        return pe.build_plan(inputs, snap, what_if_runs=False)

    def test_the_easy_ride_keeps_its_day(self):
        plan = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = pe.plan_answer(plan)["weeks"]
        for w in weeks:
            if w["kind"] != "normal" or w["week"] < 5:
                continue
            bike = w["sports"]["bike"]
            rides = [s for s in w["sessions"] if s.get("sport") == "bike"]
            self.assertGreaterEqual(len(rides), 2, w["start"])
            self.assertGreaterEqual(bike["planned"], bike["target"] - 5, w["start"])
        by_week = {w["week"]: w["sports"]["bike"] for w in weeks}
        self.assertGreater(by_week[15]["target"], by_week[5]["target"] + 30)  # the build grows
        capped = [x for x in plan["warnings"] if x["id"] == "quality_too_small" and "first gave" in x["detail"]]
        for x in capped:
            for d in x["dates"]:
                w = next(w for w in weeks if w["start"] == d)
                self.assertGreaterEqual(w["sports"]["bike"]["planned"], w["sports"]["bike"]["target"] - 5, d)


class RideCapNeverCostsAnotherSport(unittest.TestCase):
    """Re-review of N1: a cap moves the week's hard days, and another sport's planner can lose volume on the new
    layout. A 90 km bike race with runs and swims (runs 10 km a week, run quality given): with the caps the run's
    long run took Monday, the rest of the week's km fell under the easy minimum, and as each week grows from what
    was planned the runs fell from about 310 km in all to 116. The caps stay only when they cost no sport its
    volume (pm._caps_cost_volume)."""

    def _plan(self, **kw):
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [10.0] * 6 + [2.0, 4.0],
            [1.0, 0.9, 0.9, 0.8, 0.8, 0.7, 0.7, 0.6],
            [1000.0] * 6 + [400.0, 0.0],
            lt_pace_s=None,
            ftp_w=280,
            swim_pace_s=160,
            loads=True,
            garmin_gap=0.1,
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 5, 15),
            rest_days=(1, 6),
            run_days=(0, 2, 3, 4, 5),
            long_run_day=0,
            sport="bike",
            race_distance="custom",
            distance_m=90000.0,
            plan_sports=("bike", "run", "swim"),
            long_ride_day=3,
            swim_days=(2, 5),
            long_swim_day=2,
            pool_length_m=50.0,
            quality_per_week=2,
            quality_given=("run",),
        )
        pe.check_inputs(inputs)
        return pm.build_combined(inputs, snap, **kw)

    def test_no_sport_plans_less_than_without_the_caps(self):
        plan, plain = self._plan(), self._plan(ride_caps=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse(pm._caps_cost_volume(plan, plain))
        self.assertGreater(pm._planned_totals(plan)["run"], 250)

    def test_what_costs_volume(self):
        plain = {"weeks": [{"planned_km": 100.0, "sports": {"swim": {"planned": 10000}, "bike": {"planned": 600}}}]}

        def capped(run, swim, bike):
            return {"weeks": [{"planned_km": run, "sports": {"swim": {"planned": swim}, "bike": {"planned": bike}}}]}

        self.assertFalse(pm._caps_cost_volume(capped(99.5, 10000, 600), plain))  # under 1%
        self.assertTrue(pm._caps_cost_volume(capped(95.0, 10000, 600), plain))  # a loss, nothing gained
        self.assertFalse(pm._caps_cost_volume(capped(93.0, 12000, 600), plain))  # the swim gains more
        self.assertTrue(pm._caps_cost_volume(capped(85.0, 14000, 600), plain))  # over 10% lost


class FloorHeldLongRideGivesWay(unittest.TestCase):
    """N2: a custom-leg triathlon (0.8, 65, 15 km) with bike_quality 0 held its long ride at the longest recent ride
    (under twice the leg, so never cut) and rode that one ride every normal week, well under its target: the
    leftover was under one 45-minute easy ride. In a week with no quality ride the long ride now gives way so one
    easy ride fits, down to what the leg needs; a long ride the leg still needs is kept, and said. A week with a
    quality ride keeps its long ride as before (test_plan_live_tri: a 70.3 builds to the floor and keeps it)."""

    SNAP = dataclasses.replace(
        pm.sample_snapshot(TODAY, RUN_KM, [4.0] * 8, [4000] * 8), longest_ride_8w_s=pe.Seconds(3.5 * 3600)
    )

    def test_one_easy_ride_fits_beside_the_long_ride(self):
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2028, 6, 4),
                sport="tri",
                race_distance="custom",
                legs_m=(800.0, 65000.0, 15000.0),
                swim_days=(1, 2, 3, 6),
                bike_quality=0,
            ),
            self.SNAP,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        bp = plan["_check"]["multi"].planners["bike"].bp
        need = min(bp.event_s, bp.cap) / 60.0  # the leg's estimated duration, at most the preset's longest ride
        normal = [w for w in pe.plan_answer(plan)["weeks"] if w["kind"] == "normal"]
        self.assertTrue(normal)
        for w in normal:
            bike = w["sports"]["bike"]
            rides = [s for s in w["sessions"] if s.get("sport") == "bike"]
            self.assertGreaterEqual(len(rides), 2, w["start"])  # one ride a week before
            self.assertGreaterEqual(bike["planned"], 0.95 * bike["target"], w["start"])
            self.assertGreaterEqual(bike["long"], need, w["start"])
        said = next(x for x in plan["warnings"] if x["id"] == "long_ride_shortened")
        self.assertIn("it gives way so one 45-minute easy ride fits beside it", said["detail"])

    def test_the_easy_ride_leaves_the_runs_their_days(self):
        # re-review of N2: the easy ride the long ride gives way to took Wednesday, which held the quality swim, so
        # the run lost its Wednesday easy run every normal week (its easy runs stopped at the easy cap, 11 weeks of
        # volume_capped) while Sunday held the long run only; it now rides on a day that leaves the runs room
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2028, 6, 4),
                sport="tri",
                race_distance="custom",
                legs_m=(800.0, 65000.0, 15000.0),
                swim_days=(1, 2, 3, 6),
                bike_quality=0,
            ),
            self.SNAP,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse([x for x in plan["warnings"] if x["id"] == "volume_capped" and "easy cap" in x["detail"]])
        for w in pe.plan_answer(plan)["weeks"]:
            if w["kind"] != "normal":
                continue
            by_day: dict = {}
            for s in w["sessions"]:
                by_day.setdefault(s["date"], []).append((s.get("sport") or "run", s["role"]))
            for day, held in by_day.items():
                sports = {sport for sport, _role in held}
                if ("bike", "easy") in held and "swim" in sports and "run" not in sports:
                    self.fail(f"{day}: an easy ride beside a swim takes the run's day ({held})")
            self.assertGreaterEqual(w["planned_km"], w["target_km"] - 0.3, w["start"])

    def test_a_long_ride_under_the_need_names_the_floor(self):
        # re-review of N2: a long ride already under the leg's need is held by the longest recent ride, not by the
        # need ("kept: an easy ride beside it would take it under the 200 min" of a 60-minute ride)
        plan = RideCapNeverCostsTheRides()._plan()
        bp = plan["_check"]["multi"].planners["bike"].bp
        need = pr.pb.minutes(pr.tri_leg_need_s(bp))
        texts = [
            x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and "the rides stop" in x["detail"]
        ]
        self.assertTrue(texts)
        weeks = {w["start"]: w for w in pe.plan_answer(plan)["weeks"]}
        for x in plan["warnings"]:
            if x["id"] != "volume_capped" or "the rides stop" not in x["detail"]:
                continue
            long_min = weeks[x["dates"][0]]["sports"]["bike"]["long"]
            if long_min is not None and long_min < need:
                self.assertNotIn("an easy ride beside it would take it under", x["detail"])
                self.assertIn(
                    f"kept: your longest ride of the last 8 weeks ({pm.pb.minutes(bp.longest)} min), under "
                    f"the {need} min the race's bike leg needs",
                    x["detail"],
                )

    def test_a_long_ride_the_leg_needs_is_kept_and_said(self):
        plan = _tri(
            "full", D(2028, 7, 2), dataclasses.replace(self.SNAP, bike_week_s=(3.8 * 3600,) * 8), bike_quality=0
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        held = [x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and "kept:" in x["detail"]]
        self.assertTrue(held)
        self.assertIn("the 360 min the race's bike leg needs", held[0])
        longest = self.SNAP.longest_ride_8w_s / 60.0
        weeks = {w["start"]: w for w in pe.plan_answer(plan)["weeks"]}
        for x in plan["warnings"]:
            if x["id"] == "volume_capped" and "kept:" in x["detail"]:
                self.assertGreaterEqual(weeks[x["dates"][0]]["sports"]["bike"]["long"], int(longest // 5 * 5))


class RelaxedNamesTheEditThatCausedIt(unittest.TestCase):
    """N3: override_relaxed gave each problem to the latest edited week whose weeks reached it, so a rest the
    week after a cap_week_km carried the long ride's cap and step and the week's growth that the cap had made
    (the limits counted from the capped week), and the cap had no entry for them."""

    def _relaxed(self, case, *overrides):
        plan = pe.build_plan(
            dataclasses.replace(case["inputs"], overrides=overrides), case["snapshot"], what_if_runs=False
        )
        self.assertEqual(len(plan["overrides"]["applied"]), len(overrides), plan["overrides"]["refused"])
        return {x["dates"][0]: x["detail"] for x in plan["warnings"] if x["id"] == "override_relaxed"}

    def _week(self, case, number):
        plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
        return next(w for w in plan["weeks"] if w["week"] == number)

    def _cap_then_rest(self, case, number, sport=None):
        capped, after = self._week(case, number), self._week(case, number + 1)
        minutes = sum(s.get("minutes") or 0 for s in capped["sessions"] if s.get("sport") == (sport or "bike"))
        rest = [s for s in after["sessions"] if s.get("sport") == (sport or "bike") and s["role"] != "long"][-1]
        return (
            capped,
            after,
            (
                pe.Override(
                    "cap_week_km",
                    week_start=D.fromisoformat(capped["start"]),
                    sport=sport,
                    minutes=round(minutes * 0.6),
                ),
                pe.Override("rest", date=D.fromisoformat(rest["date"]), sport=sport),
            ),
        )

    def test_a_ride_plan_gives_the_next_weeks_breaks_to_the_cap(self):
        capped, after, edits = self._cap_then_rest(BIKE["G9"], 2)
        relaxed = self._relaxed(BIKE["G9"], *edits)
        self.assertEqual(list(relaxed), [capped["start"]], relaxed)  # the rest made none of them
        for rule in ("long_cap: week 3: ", "long_step: week 3: ", "growth_cap: week 3: "):
            self.assertIn(rule, relaxed[capped["start"]])

    def test_a_multisport_plan_gives_the_next_weeks_growth_to_the_cap(self):
        capped, after, edits = self._cap_then_rest(MULTI["G16"], 5, sport="bike")
        relaxed = self._relaxed(MULTI["G16"], *edits)
        self.assertEqual(list(relaxed), [capped["start"]], relaxed)
        self.assertIn("growth_cap: week 6: ", relaxed[capped["start"]])
        self.assertTrue(relaxed[capped["start"]].startswith("cap_week_km below the plan's rules"))


class EveryDayOverTheRatioIsSaid(unittest.TestCase):
    """F2: acwr.days_over counts the plan as it is, but the cap counts the sessions a reduce-only edit changed or
    removed as they were built; resting a long run lowers the chronic load of the days after it, so their ratio
    passed 1.3 on days the cap saw under it: neither held nor acwr_unplanned, and no warning said why."""

    def _check(self, case, sessions):
        plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
        week = next(w for w in plan["weeks"] if w["week"] == 1)
        long_day = next(s["date"] for s in week["sessions"] if s["role"] == "long")
        plan = pe.build_plan(
            dataclasses.replace(case["inputs"], overrides=(pe.Override("rest", date=D.fromisoformat(long_day)),)),
            case["snapshot"],
            what_if_runs=False,
        )
        self.assertEqual(len(plan["overrides"]["applied"]), 1)
        a = plan["acwr"]
        self.assertTrue(a["enforced"])
        said = {x["id"]: set(x["dates"]) for x in plan["warnings"] if x["id"] in ("acwr_unplanned", "acwr_edited")}
        held = {h["date"] for h in a["held"]}
        self.assertIn("acwr_edited", said)
        self.assertGreater(a["days_over"], len(held) + len(said.get("acwr_unplanned", ())))
        self.assertGreaterEqual(len(held | said.get("acwr_unplanned", set()) | said["acwr_edited"]), a["days_over"])
        self.assertIn(a["planned_max"]["date"], said["acwr_edited"] | held)
        self.assertEqual(said["acwr_edited"] & held, set())
        text = next(x["detail"] for x in plan["warnings"] if x["id"] == "acwr_edited")
        self.assertIn(
            f"only after your edits that ease or rest {sessions}s: the cap counts those {sessions}s as they were built",
            text,
        )
        self.assertIn(" as built)", text)

    def test_a_run_plan(self):
        self._check(GOLDEN["G1"], "run")

    def test_a_ride_plan(self):
        self._check(BIKE["G9"], "ride")

    def test_a_swim_plan(self):
        self._check(SWIM["G11"], "swim")

    def test_no_edit_no_warning(self):
        for case in (GOLDEN["G1"], BIKE["G9"], SWIM["G11"]):
            plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
            self.assertNotIn("acwr_edited", [x["id"] for x in plan["warnings"]])


class FloorBoundIsNotTheLongRidesCap(unittest.TestCase):
    """N9: long_ride_shortened said "the 20 km bike leg takes about 44 min, so the long ride needs at most 2 x that
    (89 min)" beside long rides of 100 min (G13). The 2 x leg bound limits the long ride's floor (instead of the
    longest recent ride), and the long ride still takes its share of the week: the text says that, with the long
    rides of the weeks it lists."""

    def test_the_text_matches_the_long_rides(self):
        case = MULTI["G13"]
        plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
        text = next(w for w in plan["warnings"] if w["id"] == "long_ride_shortened")
        longs = [
            s["minutes"]
            for w in plan["weeks"]
            for s in w["sessions"]
            if s["role"] == "long" and s.get("sport") == "bike" and w["start"] in text["dates"]
        ]
        self.assertTrue(longs)
        self.assertNotIn("needs at most", text["detail"])
        self.assertIn("so the long ride's floor is at most 2 x that (89 min), not your longest ride", text["detail"])
        self.assertGreater(min(longs), 89)
        lo, hi = min(longs), max(longs)
        self.assertTrue(
            text["detail"].endswith(
                f"the long ride then takes its share of the week ({lo} min)"
                if lo == hi
                else f"the long ride then takes its share of the week ({lo}-{hi} min)"
            ),
            text["detail"],
        )


class LongRideMovedSaysWhy(unittest.TestCase):
    """Final5 open 2: a bike plan's long_moved always said "the long ride moved one day to keep hard days apart",
    also when its Saturday was blocked or held a ride on the Garmin calendar, the run's old wording (fixed for
    the run in the second live test). It now gives the real reason, and the day the long ride went to."""

    def _moved(self, inputs=None, snap=None):
        case = BIKE["G9"]
        plan = pe.build_plan(inputs or case["inputs"], snap or case["snapshot"], what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        return [(w["dates"], w["detail"]) for w in plan["warnings"] if w["id"] == "long_moved"]

    def test_a_blocked_saturday(self):
        inputs = dataclasses.replace(BIKE["G9"]["inputs"], blocked_dates=(D(2028, 1, 8),))
        self.assertEqual(
            self._moved(inputs=inputs),
            [(["2028-01-03", "2028-01-09"], "the long ride moved off its day to 2028-01-09: 2028-01-08 is blocked")],
        )

    def test_a_calendar_ride_on_saturday(self):
        snap = dataclasses.replace(BIKE["G9"]["snapshot"], fixed=(pe.FixedSession(D(2028, 1, 15), "bike"),))
        self.assertEqual(
            self._moved(snap=snap),
            [
                (
                    ["2028-01-10", "2028-01-16"],
                    "the long ride moved off its day to 2028-01-16: 2028-01-15 is not open for a ride",
                )
            ],
        )

    def test_the_spacing(self):
        snap = dataclasses.replace(BIKE["G9"]["snapshot"], fixed=(pe.FixedSession(D(2028, 1, 14), "bike", hard=True),))
        self.assertEqual(
            self._moved(snap=snap),
            [
                (
                    ["2028-01-10", "2028-01-16"],
                    "the long ride moved off its day (2028-01-15) to 2028-01-16 to keep hard days apart",
                )
            ],
        )


class UnplannedDaysAreNoFloor(unittest.TestCase):
    """F8: the combined load cap of a plan of several sports held every day over the limit it could not cut,
    also a day with no planned session in its 7-day window (a 5K with swims whose first session was 4 days
    after the held day), and said acwr_floor "nothing left to cut (easy sessions at their floors ...)", while a
    plan of one sport says acwr_unplanned for such a day; nor did the text say that the cap never cuts a strides
    run. Such a day is acwr_unplanned now (not held, not checked by acwr_cap, as in a plan of one sport), and the
    floor text names what the combined cap never cuts."""

    def test_a_calendar_ride_before_the_first_planned_session(self):
        snap = pm.sample_snapshot(
            D(2027, 11, 24),
            [20] * 8,
            [0] * 8,
            [3000] * 8,
            fixed=(pe.FixedSession(D(2027, 11, 25), "bike", hard=True, minutes=240.0),),
        )
        inputs = pe.PlanInputs(
            race_date=D(2028, 3, 5),
            race_distance="5k",
            plan_sports=("run", "swim"),
            run_days=(5, 6),
            swim_days=(5, 6),
            rest_days=(0, 1, 2, 3, 4),
            long_run_day=6,
            long_swim_day=5,
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        first = min(s["date"] for w in plan["weeks"] for s in w["sessions"])
        self.assertEqual(first, "2027-11-27")
        warn = {w["id"]: w for w in plan["warnings"]}
        self.assertEqual(warn["acwr_unplanned"]["dates"], ["2027-11-25", "2027-11-26"])
        self.assertIn("with no planned session in the 7 days ending on them", warn["acwr_unplanned"]["detail"])
        held = [h["date"] for h in plan["acwr"]["held"]]
        self.assertTrue(held)
        self.assertFalse({"2027-11-25", "2027-11-26"} & set(held + warn["acwr_floor"]["dates"]))
        self.assertIn("never cuts a quality swim or a normal week's long session", warn["acwr_floor"]["detail"])
        # every day over the limit is held or unplanned
        self.assertEqual(plan["acwr"]["days_over"], len(held) + len(warn["acwr_unplanned"]["dates"]))


class EasyRidesLeaveTheRunsTheirDay(unittest.TestCase):
    """Open 1 of the final review: a week whose rides needed more 45-minute easy rides than it had days that
    leave the runs room put the last ones on a run's day, and the runs lost that day's easy run (G15: 14 normal
    weeks of "easy runs stop at the easy cap", 37.0-41.5 km for targets of about 41 km). Such a week now rides
    fewer, longer easy rides (up to 90 min, the same minutes) on the days that leave the runs room; each keeps
    the floor of the 45-minute rides it stands for, so the combined load cap cuts no more of the rides than
    before."""

    def test_g15_keeps_its_easy_runs_and_its_rides(self):
        case = MULTI["G15"]
        plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse(
            [w for w in plan["warnings"] if w["id"] == "volume_capped" and "easy runs stop" in w["detail"]]
        )
        answer = pe.plan_answer(plan)
        week = next(w for w in answer["weeks"] if w["start"] == "2028-02-21")  # week 13
        self.assertGreaterEqual(week["planned_km"], week["target_km"] - 0.5)
        easy = [
            (s["date"], s.get("sport", "run"), s["minutes"])
            for s in week["sessions"]
            if s["role"] == "easy" and s.get("sport", "run") in ("run", "bike")
        ]
        # D-hard (owner's Claude-app test): Thursday's threshold run, after Tuesday's quality ride and Wednesday's
        # long swim, was a third hard day in a row: an easy run now, so three easy runs of 45 min
        self.assertEqual(
            easy,
            [
                ("2028-02-22", "run", 45),
                ("2028-02-23", "bike", 70),
                ("2028-02-24", "run", 45),
                ("2028-02-24", "bike", 70),
                ("2028-02-25", "run", 45),
                ("2028-02-26", "run", 15),
            ],
        )
        # the rides keep their minutes: as built before (12178 min over the plan) or more
        self.assertGreaterEqual(sum(w["sports"]["bike"]["planned"] for w in answer["weeks"]), 12178)
        # the two 70-minute rides stand for three 45-minute ones: the cap never takes them under 70 min
        planner = plan["_check"]["multi"].planners["bike"]
        rides = [
            s
            for w in planner.weeks
            for s in w.sessions
            if s.role == "easy" and s.date.isoformat() in ("2028-02-23", "2028-02-24")
        ]
        self.assertEqual([planner.easy_floor(s) for s in rides], [4200.0, 4200.0])
        self.assertEqual(planner.easy_floor(), 2700.0)


if __name__ == "__main__":
    unittest.main()
