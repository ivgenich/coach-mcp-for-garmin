"""Plan-engine findings the 1.2.2 review left open (1.2.3), each with a check that fails on the 1.2.2 engine.
Standard library only; every athlete here is fictional (plan_multi's sample numbers)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest
import unittest.mock

import plan_engine as pe
import plan_fitness as pf
import plan_multi as pm
import plan_ride as pr
import plan_swim
import test_plan_fitness as tpf

D = dt.date
TODAY = D(2027, 11, 24)


def build(inputs, snap):
    return pe.build_plan(inputs, snap, what_if_runs=False)


def warnings_of(plan, wid):
    return [x for x in plan["warnings"] if x["id"] == wid]


def run_sessions(plan, week):
    w = next(w for w in pe.plan_answer(plan)["weeks"] if w["week"] == week)
    return [(s["weekday"], s["role"], s["km"]) for s in w["sessions"] if (s.get("sport") or "run") == "run"]


# a half marathon on six run days with the long run on Thursday: from week 5 the quality run is Tuesday's
HALF_THU = pe.PlanInputs(
    race_date=D(2028, 4, 30),
    race_distance="half",
    run_days=(1, 2, 3, 4, 5, 6),
    rest_days=(0,),
    long_run_day=3,
    quality_per_week=1,
)


def half_thu_snapshot():
    return pm.sample_snapshot(TODAY, [30.0] * 8, [], [], lt_pace_s=300.0)


class BlockedQualityDayKeepsTheEasyRuns(unittest.TestCase):
    """Finding a: a blocked date on the quality day moved the quality run onto an easy run's day, and the
    week's other easy runs went too (their km were split over days the week without the block leaves free,
    where rule 11 plans nothing), with no warning."""

    def test_the_quality_run_moves_and_one_easy_run_is_named(self):
        snap = half_thu_snapshot()
        free = build(HALF_THU, snap)
        self.assertEqual(
            run_sessions(free, 5),
            [
                ("tue", "threshold", 8.4),
                ("wed", "easy", 4.1),
                ("thu", "long", 20.0),
                ("sat", "easy", 4.1),
                ("sun", "easy", 4.1),
            ],
        )
        blocked = build(dataclasses.replace(HALF_THU, blocked_dates=(D(2027, 12, 28),)), snap)  # the Tuesday
        self.assertEqual(
            run_sessions(blocked, 5),
            [("wed", "easy", 4.1), ("thu", "long", 20.0), ("sat", "threshold", 8.4), ("sun", "easy", 4.1)],
        )
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual([x["dates"] for x in said], [["2028-01-01"]])
        self.assertEqual(
            said[0]["detail"],
            (
                "1 week(s) lose a run to a blocked date (week 5: the 4.1 km run on 2028-01-01, whose day a session "
                "moved off a blocked date takes): a blocked date drops the run of its day and no other day makes up "
                "its km"
            ),
        )
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])

    def test_a_deload_week_keeps_its_other_easy_run(self):
        snap = half_thu_snapshot()
        blocked = build(dataclasses.replace(HALF_THU, blocked_dates=(D(2028, 1, 18),)), snap)
        self.assertEqual(
            run_sessions(blocked, 8), [("thu", "long", 18.5), ("sat", "threshold", 7.7), ("sun", "easy", 5.4)]
        )
        self.assertEqual(warnings_of(blocked, "blocked_run_dropped")[0]["dates"], ["2028-01-22"])


class BlockedRunWhoseDayAMovedSessionTakes(unittest.TestCase):
    """1.2.3 review (E1): "whose day a session moved off a blocked date takes" named a day whose session came
    from an open day (the threshold run moved from Tuesday to Friday when the long run left the blocked
    Thursday for Wednesday). A day is said so only when the week without blocked dates has its session's role
    on a blocked date, and such a day is named first; a day another session took says so plainly."""

    def test_the_day_the_moved_long_run_takes_is_named(self):
        snap = pm.sample_snapshot(TODAY, [45.0] * 8, [], [], lt_pace_s=300.0)
        blocked = build(dataclasses.replace(HALF_THU, blocked_dates=(D(2027, 12, 30),)), snap)  # week 5's Thursday
        self.assertEqual(
            run_sessions(blocked, 5),
            [
                ("tue", "easy", 6.6),
                ("wed", "long", 24.0),
                ("fri", "threshold", 10.7),
                ("sat", "easy", 6.6),
                ("sun", "easy", 6.6),
            ],
        )
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual([x["dates"] for x in said], [["2027-12-29"]])  # Wednesday, not Friday
        self.assertIn(
            "week 5: the 6.6 km run on 2027-12-29, whose day a session moved off a blocked date takes",
            said[0]["detail"],
        )

    def test_a_day_another_session_takes_says_so(self):
        inputs = pe.PlanInputs(
            race_date=D(2028, 4, 30),
            race_distance="half",
            run_days=(1, 2, 4, 5, 6),
            rest_days=(0, 3),
            long_run_day=5,
            quality_per_week=2,
        )
        snap = pm.sample_snapshot(TODAY, [30.0] * 8, [], [], lt_pace_s=300.0)
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D(2028, 1, 29),)), snap)  # week 9's Saturday
        self.assertEqual(
            run_sessions(blocked, 9),
            [("tue", "threshold", 8.4), ("wed", "easy", 4.5), ("fri", "long", 24.0), ("sun", "mp", 11.0)],
        )
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual(
            said[0]["detail"],
            (
                "1 week(s) lose a run to a blocked date (week 9: the 5.1 km run on 2028-01-28, whose day a session "
                "moved off a blocked date takes; week 9: the 5.1 km run on 2028-01-30, whose day the week's new "
                "layout gives to another session): a blocked date drops the run of its day and no other day makes up "
                "its km"
            ),
        )


class BlockedRunInAPlanOfSeveralSports(unittest.TestCase):
    """1.2.3 review (E4): in a plan with rides the week without blocked dates kept the layout laid out around the
    blocked date, so blocked_run_dropped named the blocked date itself (an easy run there in that week) and not
    the easy run the moved long run took. It now reads the week on a layout searched with no blocked dates."""

    def test_the_run_named_is_the_one_the_moved_long_run_takes(self):
        snap = pm.sample_snapshot(TODAY, [30.0] * 8, [4.0] * 8, [], lt_pace_s=300.0)
        inputs = dataclasses.replace(HALF_THU, plan_sports=("bike", "run"))
        free = build(inputs, snap)
        self.assertIn(("thu", "long", 14.0), run_sessions(free, 1))
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D(2027, 12, 2),)), snap)  # week 1's Thursday
        self.assertIn(("sun", "long", 14.0), run_sessions(blocked, 1))
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual([x["dates"] for x in said], [["2027-12-05"]])
        self.assertIn("week 1: the 4.6 km run on 2027-12-05, whose day", said[0]["detail"])
        # the sessions are the same as before the fix: only the warning reads that week
        self.assertEqual(
            run_sessions(blocked, 1),
            [("tue", "strides", 4.6), ("wed", "easy", 4.6), ("fri", "easy", 4.6), ("sun", "long", 14.0)],
        )
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])


class BlockedRunInATriathlon(unittest.TestCase):
    """1.2.3 review: the week without blocked dates of a plan of several sports was filled on the free layout
    but with the day book of the swims and rides placed on the blocked one, so its runs dodged sessions the free
    week does not have where they are, and blocked_run_dropped named runs that week does not have. The book is
    moved to the free layout for that week only (plan_multi.MultiLayout._book_free_layout)."""

    TRI = pe.PlanInputs(
        race_date=D(2028, 5, 28),
        race_distance="olympic",
        sport="tri",
        tri_preset="olympic",
        run_days=(1, 2, 4, 6),
        rest_days=(0,),
        long_run_day=6,
        quality_per_week=1,
    )
    SBR = pe.PlanInputs(
        race_date=D(2028, 4, 30),
        race_distance="half",
        run_days=(1, 2, 4, 6),
        rest_days=(0,),
        long_run_day=6,
        quality_per_week=1,
        plan_sports=("swim", "bike", "run"),
    )

    def test_the_run_named_is_one_the_free_week_has(self):
        snap = pm.sample_snapshot(TODAY, [30.0] * 8, [5.0] * 8, [3000.0] * 8)
        blocked = build(dataclasses.replace(self.TRI, blocked_dates=(D(2027, 12, 10),)), snap)  # week 2's Friday
        self.assertEqual(
            warnings_of(blocked, "blocked_run_dropped")[0]["detail"],
            (
                "1 week(s) lose a run to a blocked date (week 2: the 7.9 km run on 2027-12-08, whose day the week's "
                "new layout gives to another session): a blocked date drops the run of its day and no other day makes "
                "up its km"
            ),
        )

    def test_a_blocked_rest_day_loses_no_run(self):
        # clearing the week's book instead named "the 5.0 km run on 2027-12-07", a run the plan keeps
        snap = pm.sample_snapshot(TODAY, [25.0] * 8, [4.0] * 8, [2500.0] * 8)
        blocked = build(dataclasses.replace(self.SBR, blocked_dates=(D(2027, 12, 6),)), snap)  # week 2's Monday
        self.assertEqual(warnings_of(blocked, "blocked_run_dropped"), [])

    def test_the_sessions_are_those_of_the_book_left_as_it_was(self):
        """Only the warning reads that week: every plan's sessions are what they were before the fix."""
        multi = pm.sample_snapshot(TODAY, [30.0] * 8, [5.0] * 8, [3000.0] * 8)
        cases = [
            (dataclasses.replace(self.TRI, blocked_dates=(D(2027, 12, 10), D(2028, 1, 4))), multi),
            (
                dataclasses.replace(
                    self.TRI,
                    tri_preset="70.3",
                    race_distance="70.3",
                    run_days=(1, 3, 5, 6),
                    long_run_day=5,
                    blocked_dates=(D(2027, 12, 8), D(2028, 2, 17)),
                ),
                multi,
            ),
            (dataclasses.replace(self.SBR, blocked_dates=(D(2027, 12, 6), D(2027, 12, 14), D(2028, 1, 13))), multi),
            (
                dataclasses.replace(
                    HALF_THU, plan_sports=("bike", "run"), blocked_dates=(D(2027, 12, 2), D(2028, 1, 9))
                ),
                pm.sample_snapshot(TODAY, [30.0] * 8, [4.0] * 8, [], lt_pace_s=300.0),
            ),
            (dataclasses.replace(HALF_THU, blocked_dates=(D(2027, 12, 30), D(2028, 2, 3))), half_thu_snapshot()),
        ]
        for inputs, snap in cases:
            with self.subTest(sports=inputs.plan_sports or inputs.sport, blocked=inputs.blocked_dates):
                fixed = pe.plan_answer(build(inputs, snap))["weeks"]
                with unittest.mock.patch.object(pm.MultiLayout, "_book_free_layout", lambda *_a: None):
                    before = pe.plan_answer(build(inputs, snap))["weeks"]
                self.assertEqual(fixed, before)


class BlockedRunKmWithTheLoadCap(unittest.TestCase):
    """Finding b: blocked_run_dropped quotes the lost run's km as the week without blocked dates is filled,
    before the load cap. Where the cap cuts that run in the plan without the blocked date, the two plans
    showed different km for the same run and nothing said why."""

    INPUTS = pe.PlanInputs(race_date=D(2028, 4, 30), race_distance="half", run_days=(1, 2, 3, 5, 6), rest_days=(0, 4))

    def snapshot(self):  # four small weeks, then four bigger ones: the load cap acts in weeks 2 and 3
        return pm.sample_snapshot(TODAY, [12.0] * 4 + [30.0] * 4, [], [], lt_pace_s=300.0)

    def test_a_run_the_cap_would_cut_says_both_numbers(self):
        free = build(self.INPUTS, self.snapshot())
        self.assertIn(("tue", "strides", 4.0), run_sessions(free, 2))  # 4.7 km before the cap's cut
        self.assertIn("strides run 2027-12-07 4.7 -> 4.0 km", warnings_of(free, "acwr_cut")[0]["detail"])
        blocked = build(dataclasses.replace(self.INPUTS, blocked_dates=(D(2027, 12, 7),)), self.snapshot())
        self.assertEqual(
            warnings_of(blocked, "blocked_run_dropped")[0]["detail"],
            (
                "1 week(s) lose a run to a blocked date (week 2: the 4.7 km strides run on 2027-12-07 (the load cap "
                "would hold it at 4.0 km without the blocked date)): a blocked date drops the run of its day and no "
                "other day makes up its km"
            ),
        )
        self.assertEqual(
            run_sessions(blocked, 2),
            [("wed", "easy", 4.7), ("thu", "easy", 4.7), ("sat", "easy", 4.7), ("sun", "long", 16.0)],
        )
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])

    def test_a_run_the_cap_leaves_alone_keeps_its_text(self):
        blocked = build(dataclasses.replace(self.INPUTS, blocked_dates=(D(2027, 12, 8),)), self.snapshot())
        self.assertEqual(
            warnings_of(blocked, "blocked_run_dropped")[0]["detail"],
            (
                "1 week(s) lose a run to a blocked date (week 2: the 4.7 km run on 2027-12-08): a blocked date drops "
                "the run of its day and no other day makes up its km"
            ),
        )

    def test_the_text_for_a_run_the_cap_would_drop(self):
        week = pe.Week(
            3,
            D(2027, 12, 13),
            "base",
            "normal",
            blocked_lost=[(D(2027, 12, 15), "easy", 5000.0)],
            blocked_capped={D(2027, 12, 15): 0.0},
        )
        self.assertIn(
            "the 5.0 km run on 2027-12-15 (the load cap would drop it without the blocked date)",
            pe.blocked_run_warning([week])[0]["detail"],
        )


class ZeroSwimDeloadIsSaid(unittest.TestCase):
    """Finding c: a fitness plan's deload whose blocked swim day leaves the week's metres under the shortest
    swim planned no swim, and no warning named the week (volume_capped said it of normal weeks only)."""

    def plan(self, blocked):
        snap = pm.sample_snapshot(TODAY, [], [5.0] * 8, [2000.0] * 4 + [0.0] * 4, swim_pace_s=160.0)
        inputs = tpf.make_inputs(
            pf.end_for(TODAY, 5),
            ("bike", "swim"),
            sport_hours=(("bike", 5.0), ("swim", 1.0)),
            run_days=(1, 5, 6),
            rest_days=(0, 2, 3, 4),
            swim_days=(1, 5, 6),
            bike_days=(1, 5, 6),
            long_ride_day=1,
            blocked_dates=blocked,
        )
        return build(inputs, snap)

    def swims(self, plan, week):
        w = next(w for w in pe.plan_answer(plan)["weeks"] if w["week"] == week)
        return w["kind"], w["sports"]["swim"]["target"], w["sports"]["swim"]["planned"]

    def test_the_deload_without_a_swim_says_why(self):
        plan = self.plan((D(2027, 12, 25),))  # the deload's Saturday, one of its three swim days
        self.assertEqual(self.swims(plan, 4), ("deload", 1700, 0))
        said = [
            x["detail"]
            for x in warnings_of(plan, "volume_capped")
            if x["dates"] == ["2027-12-20"] and "swim" in x["detail"]
        ]
        self.assertEqual(
            said,
            [
                "week 4: swims 0 of 1700 m: the blocked date(s) 2027-12-25 take their share (567 m); the 1133 m left "
                "is under the shortest swim (1200 m), so the week ends below its target"
            ],
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_a_deload_with_its_swim_says_nothing_new(self):
        plan = self.plan(())
        self.assertEqual(self.swims(plan, 4)[2], 1500)
        self.assertEqual([x for x in warnings_of(plan, "volume_capped") if "swims 0 of" in x["detail"]], [])


class GivenSupportingCountYieldsToAGivenRaceCount(unittest.TestCase):
    """Finding d: quality_per_week 1 and bike_quality 2 beside a half marathon, both given. Neither count could
    step down, so the first week that did not hold a quality run and two quality rides failed the plan
    (no_week_layout). The supporting sport's given count yields now, and quality_reduced says so."""

    def plan(self, runs, **kw):
        snap = pm.sample_snapshot(TODAY, [40.0] * 8, [4.0] * 8, [], lt_pace_s=300.0)
        inputs = pe.PlanInputs(
            race_date=D(2028, 3, 26),
            race_distance="half",
            plan_sports=("bike", "run"),
            run_days=(1, 2, 3, 5, 6),
            rest_days=(0, 4),
            quality_per_week=runs,
            bike_quality=2,
            **kw,
        )
        return build(inputs, snap)

    def hard(self, plan, week, sport):
        w = next(w for w in pe.plan_answer(plan)["weeks"] if w["week"] == week)
        return [
            s["role"]
            for s in w["sessions"]
            if (s.get("sport") or "run") == sport and s["role"] in ("threshold", "intervals", "sweetspot", "mp")
        ]

    def test_the_plan_builds_with_one_quality_ride_and_says_so(self):
        plan = self.plan(1)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = [x for x in warnings_of(plan, "quality_reduced") if "bike_quality gives" in x["detail"]]
        self.assertEqual(len(said), 1, said)
        self.assertEqual(said[0]["dates"][0], "2027-12-27")
        self.assertEqual(
            said[0]["detail"],
            (
                "9 week(s) plan one bike quality session fewer than the 2 bike_quality gives: the race's own sport "
                "keeps the 1 run quality session a week quality_per_week gives, and no week layout fit 2 quality "
                "rides beside it (one hard session a day and the hard-day spacing)"
            ),
        )
        self.assertEqual((len(self.hard(plan, 5, "run")), len(self.hard(plan, 5, "bike"))), (1, 1))

    def test_the_race_count_quoted_is_what_the_reduced_weeks_hold(self):
        # 1.2.3 review: with quality_per_week 2 the text quoted "keeps the 2 run quality sessions" though two of
        # the reduced weeks (the first two) hold one quality run; the count is now each week's, split when it
        # differs
        plan = self.plan(2, quality_given=("run",))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = [x for x in warnings_of(plan, "quality_reduced") if "bike_quality gives" in x["detail"]]
        self.assertEqual(len(said), 1, said)
        self.assertIn(
            "the race's own sport keeps its run quality sessions (2 a week in 7 of these weeks, 1 in 2), "
            "and no week layout fit 2 quality rides beside them",
            said[0]["detail"],
        )
        weeks = {w["start"]: w for w in pe.plan_answer(plan)["weeks"]}
        held = sorted(
            len(
                [
                    s
                    for s in weeks[d]["sessions"]
                    if (s.get("sport") or "run") == "run" and s["role"] in ("threshold", "intervals", "mp")
                ]
            )
            for d in said[0]["dates"]
        )
        self.assertEqual(held, [1, 1] + [2] * 7)

    def test_a_week_that_holds_both_counts_keeps_them(self):
        plan = self.plan(0)  # no quality run: the two quality rides fit, and nothing is said
        self.assertEqual([x for x in warnings_of(plan, "quality_reduced") if "bike_quality" in x["detail"]], [])
        self.assertEqual(len(self.hard(plan, 5, "bike")), 2)


class BlockedSwimDayBesideTheLongSwim(unittest.TestCase):
    """1.2.3 app test: a 70.3 with three swim days in week 5 (Tuesday's long swim, Thursday, Sunday), the Monday
    rest day and Thursday blocked. The blocked Thursday took a third of the whole 4500 m target (1500 m) though
    the long swim, on an open day, held 2000 m of it: the 1000 m left was under the shortest swim, so the week
    kept its long swim alone, the open Sunday without a swim, and the warning named the rest day too. The share
    is now of what the other swims hold: (4500 - 2000) / 2."""

    SNAP_DAY = D(2026, 12, 3)

    def plan(self, blocked):
        snap = pm.sample_snapshot(self.SNAP_DAY, [30.0] * 8, [5.0] * 8, [4400.0] * 8)
        inputs = pe.PlanInputs(
            race_date=D(2027, 6, 6), race_distance="70.3", sport="tri", tri_preset="70.3", blocked_dates=blocked
        )
        return pe.build_plan(inputs, snap, what_if_runs=False)

    def swims(self, plan, week):
        w = next(w for w in pe.plan_answer(plan)["weeks"] if w["week"] == week)
        return [(s["weekday"], s["role"], s["km"]) for s in w["sessions"] if s.get("sport") == "swim"]

    def test_the_open_sunday_keeps_a_swim(self):
        plan = self.plan((D(2027, 1, 4), D(2027, 1, 7)))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(self.swims(plan, 5), [("tue", "long", 2.0), ("sun", "technique", 1.2)])
        said = [x["detail"] for x in warnings_of(plan, "volume_capped") if x["dates"] == ["2027-01-04"]]
        self.assertEqual(
            said,
            [
                "week 5: swims 3200 of 4500 m: the blocked date(s) 2027-01-07 take their share (1250 m); the week's 2 "
                "open swim day(s) each hold a swim already (one swim a day), so the week ends below its target"
            ],
        )

    def test_the_week_without_blocked_dates_is_as_it_was(self):
        self.assertEqual(
            self.swims(self.plan(()), 5), [("tue", "long", 2.0), ("thu", "technique", 1.2), ("sun", "easy", 1.2)]
        )

    def test_the_weeks_after_grow_as_before(self):
        """The smaller share sizes the blocked week's other swims only: the volume chain still counts the blocked
        day at an even share. A 1500 m swim race on Tuesday, Thursday and Saturday, week 2's Thursday blocked: that
        week keeps its long swim alone either way (the 950 m left is under the shortest swim), and counting 950 m
        instead of 1133 m for Thursday lowered week 3 to 2600 m, which lost its technique swim."""
        snap = pm.sample_snapshot(self.SNAP_DAY, [], [], [3000.0] * 8)
        inputs = pe.PlanInputs(
            race_date=D(2027, 3, 7),
            race_distance="custom",
            distance_m=1500.0,
            sport="swim",
            swim_days=(1, 3, 5),
            long_swim_day=5,
            blocked_dates=(D(2026, 12, 17), D(2026, 12, 23), D(2027, 1, 2)),
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(self.swims(plan, 2), [("sat", "long", 1.5)])
        self.assertEqual(self.swims(plan, 3), [("tue", "technique", 1.3), ("sat", "long", 1.5)])
        self.assertEqual(self.swims(plan, 4), [("tue", "technique", 1.4)])

    def test_the_share_without_a_long_swim_is_even(self):
        self.assertEqual(plan_swim.blocked_share(4500.0, 2000.0, 3, 2), 1250.0)
        self.assertEqual(plan_swim.blocked_share(4500.0, 0.0, 3, 2), 1500.0)
        self.assertEqual(plan_swim.blocked_share(4500.0, 2000.0, 3, 3), 0.0)
        self.assertEqual(plan_swim.blocked_share(1500.0, 2000.0, 2, 1), 0.0)
        self.assertEqual(plan_swim.blocked_share(5800.0, 1600.0, 3, 2), 5800.0 / 3)  # long swim under a third


class BlockedDateThatDropsTheSecondQualityRun(unittest.TestCase):
    """1.2.3 app test: a half marathon on Tuesday to Thursday and the weekend, the threshold Tuesday of week 11
    blocked. The threshold run moved to Wednesday, the mp run of Thursday had no day left without two hard days
    in a row (q2_dropped), and the week lost 11 km; blocked_run_dropped said nothing, since the new Thursday easy
    run stood in for the Wednesday one the threshold run took, and q2_dropped did not name the blocked date."""

    INPUTS = pe.PlanInputs(
        race_date=D(2027, 4, 11), race_distance="half", run_days=(1, 2, 3, 5, 6), rest_days=(0, 4), long_run_day=6
    )

    def snapshot(self):
        return pm.sample_snapshot(D(2026, 12, 3), [45.0] * 8, [], [], lt_pace_s=290.0)

    def test_the_lost_mp_run_is_named(self):
        free = build(self.INPUTS, self.snapshot())
        self.assertEqual(
            run_sessions(free, 11),
            [
                ("tue", "threshold", 10.7),
                ("wed", "easy", 7.6),
                ("thu", "mp", 13.0),
                ("sat", "easy", 7.6),
                ("sun", "long", 24.0),
            ],
        )
        blocked = build(dataclasses.replace(self.INPUTS, blocked_dates=(D(2027, 2, 16),)), self.snapshot())
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])
        # the sessions are those of before the fix: only the warning is new
        self.assertEqual(
            run_sessions(blocked, 11),
            [("wed", "threshold", 10.7), ("thu", "easy", 9.4), ("sat", "easy", 7.6), ("sun", "long", 24.0)],
        )
        self.assertTrue(warnings_of(blocked, "q2_dropped"))
        said = warnings_of(blocked, "blocked_run_dropped")
        self.assertEqual([x["dates"] for x in said], [["2027-02-18"]])
        self.assertEqual(
            said[0]["detail"],
            (
                "1 week(s) lose a run to a blocked date (week 11: the 13.0 km mp run on 2027-02-18, the week's second "
                "quality run: around the blocked date no day holds it without two hard days in a row (the threshold run "
                "moves to Wednesday 2027-02-17, taking that day's 7.6 km easy run, and Thursday holds an easy run of 9.4 "
                "km in place of the mp run)): a blocked date drops the run of its day and no other day makes up its km"
            ),
        )

    def test_the_new_layout_is_said(self):
        """1.2.3 live rerun: the warning named the lost mp run but not the rest of the week's new layout (the
        threshold run on Wednesday in place of its easy run, an easy run on the mp run's Thursday)."""
        mp = pe.Session("thu", D(2027, 2, 18), "mp", pe.Meters(13000.0), ())
        thr = pe.Session("tue", D(2027, 2, 16), "threshold", pe.Meters(10700.0), ())
        wed = pe.Session("wed", D(2027, 2, 17), "easy", pe.Meters(7600.0), ())
        free = pe.Week(11, D(2027, 2, 15), "build", "normal", sessions=[thr, wed, mp])
        week = pe.Week(
            11,
            D(2027, 2, 15),
            "build",
            "normal",
            sessions=[
                dataclasses.replace(thr, key="wed", date=D(2027, 2, 17)),
                pe.Session("thu", D(2027, 2, 18), "easy", pe.Meters(9400.0), ()),
            ],
        )
        week.blocked_lost = [(D(2027, 2, 18), "mp_q2", 13000.0)]
        self.assertEqual(
            pe._quality_moves(week, free, []),
            {
                D(2027, 2, 18): (
                    " (the threshold run moves to Wednesday 2027-02-17, taking that day's 7.6 km easy run, and Thursday "
                    "holds an easy run of 9.4 km in place of the mp run)"
                )
            },
        )
        week.blocked_lost = [(D(2027, 2, 17), "easy_moved", 7600.0), (D(2027, 2, 18), "mp_q2", 13000.0)]
        self.assertEqual(
            pe._quality_moves(week, free, [])[D(2027, 2, 18)],
            (  # the easy run named on its own
                " (the threshold run moves to Wednesday 2027-02-17, and Thursday holds an easy run of 9.4 km in place "
                "of the mp run)"
            ),
        )
        week.blocked_lost = [(D(2027, 2, 17), "easy_moved", 7600.0)]  # no quality run lost: nothing to say
        self.assertEqual(pe._quality_moves(week, free, []), {})

    def test_only_a_quality_run_the_blocked_week_lost_with_q2_dropped(self):
        mp = pe.Session("thu", D(2027, 2, 18), "mp", pe.Meters(13000.0), ())
        free = pe.Week(11, D(2027, 2, 15), "build", "normal", sessions=[mp])
        week = pe.Week(11, D(2027, 2, 15), "build", "normal", sessions=[])
        said = [{"id": "q2_dropped", "dates": ["2027-02-15", "2027-02-21"], "detail": ""}]
        self.assertEqual(pe._quality_displaced(week, free, [], said), [(D(2027, 2, 18), "mp_q2", 13000.0)])
        self.assertEqual(pe._quality_displaced(week, free, [], []), [])  # no q2_dropped in the week: nothing
        week.sessions = [dataclasses.replace(mp, date=D(2027, 2, 19))]  # the mp run kept on another day
        self.assertEqual(pe._quality_displaced(week, free, [], said), [])


class GivenReducedCountsTheRidesPlaced(unittest.TestCase):
    """1.2.3 app test: with about 2 h of riding a week the bike planner makes a quality ride too small for the
    week an easy ride (quality_too_small), and quality_reduced, counting the week layout's slots, said "one
    fewer" of weeks that hold no quality ride. It counts the rides placed now."""

    def plan(self, runs=None):
        snap = pm.sample_snapshot(D(2026, 12, 3), [45.0] * 8, [2.0] * 8, [], lt_pace_s=290.0)
        kw = {} if runs is None else {"quality_per_week": runs, "quality_given": ("run", "bike")}
        inputs = pe.PlanInputs(
            race_date=D(2027, 4, 11),
            race_distance="half",
            plan_sports=("run", "bike"),
            run_days=(1, 2, 3, 5, 6),
            rest_days=(0, 4),
            long_run_day=6,
            bike_quality=2,
            **({"quality_given": ("bike",)} | kw),
        )
        return build(inputs, snap)

    def check(self, plan):
        said = [x for x in warnings_of(plan, "quality_reduced") if "bike_quality gives" in x["detail"]]
        self.assertEqual(len(said), 1, said)
        weeks = {w["start"]: w for w in pe.plan_answer(plan)["weeks"]}
        held = [
            sum(1 for s in weeks[d]["sessions"] if s.get("sport") == "bike" and s["role"] in pm.QUALITY_OF["bike"])
            for d in said[0]["dates"]
        ]
        return said[0], held

    def test_the_race_count_defaulted(self):
        said, held = self.check(self.plan())
        self.assertEqual(sorted(held), [0, 0] + [1] * 7)
        self.assertTrue(
            said["detail"].startswith(
                "9 week(s) plan fewer bike quality sessions (7 of them one fewer, 2 none of the 2 asked) than the 2 "
                "bike_quality gives: the race's own sport keeps one quality session a week, and no week layout fit 2 "
                "quality rides beside it"
            ),
            said["detail"],
        )

    def test_both_counts_given(self):
        said, held = self.check(self.plan(2))
        self.assertEqual(held, [0] * 10)
        self.assertTrue(
            said["detail"].startswith(
                "10 week(s) plan fewer bike quality sessions (10 none of the 2 asked) than the 2 bike_quality gives"
            ),
            said["detail"],
        )


class SupportingLongDayMovedIsSaid(unittest.TestCase):
    """1.2.3 app test: in a half marathon with rides the long ride is on Tuesday or Thursday, as a race plan keeps
    its long sessions a day apart and Saturday is next to Sunday's long run, and nothing said so
    (long_day_moved spoke only for a triathlon)."""

    def plan(self, **kw):
        snap = pm.sample_snapshot(D(2026, 12, 3), [45.0] * 8, [4.0] * 8, [3000.0] * 8, lt_pace_s=290.0)
        inputs = pe.PlanInputs(
            race_date=D(2027, 4, 11),
            race_distance="half",
            run_days=(1, 2, 3, 5, 6),
            rest_days=(0, 4),
            long_run_day=6,
            **kw,
        )
        return build(inputs, snap)

    def test_the_long_ride_off_saturday_says_why(self):
        plan = self.plan(plan_sports=("run", "bike"))
        weeks = {w["start"]: w for w in pe.plan_answer(plan)["weeks"]}
        moved = sorted(
            d
            for d, w in weeks.items()
            for s in w["sessions"]
            if s.get("sport") == "bike" and s["role"] == "long" and s["weekday"] != "sat"
        )
        self.assertGreater(len(moved), 0)
        said = warnings_of(plan, "long_day_moved")
        self.assertEqual(
            said,
            [
                {
                    "id": "long_day_moved",
                    "dates": moved,
                    "detail": (
                        f"{len(moved)} week(s) have the long ride on another day than its usual one (sat): a race plan keeps "
                        f"its long sessions a day apart, and that day is next to the week's long run"
                    ),
                }
            ],
        )

    def test_the_sessions_do_not_change(self):
        plan = self.plan(plan_sports=("run", "bike"))
        with unittest.mock.patch.object(pm.answers, "_support_long_day_moved", return_value=[]):
            bare = self.plan(plan_sports=("run", "bike"))
        self.assertEqual(pe.plan_answer(plan)["weeks"], pe.plan_answer(bare)["weeks"])

    def test_a_long_swim_whose_usual_day_is_the_long_runs_says_nothing(self):
        # Sunday is the long run's: the long swim never takes it
        self.assertEqual(warnings_of(self.plan(plan_sports=("run", "swim")), "long_day_moved"), [])


class DeloadSmallLeftoverIsSaid(unittest.TestCase):
    """1.2.3 app test: a fitness deload whose long ride takes the week with no day left for an easy ride (one ride
    day) ended under its target and nothing said so: volume_capped's small leftover spoke of normal weeks only."""

    def plan(self):
        snap = pm.sample_snapshot(TODAY, [30.0] * 8, [4.0] * 8, [])
        return build(tpf.make_inputs(pf.end_for(TODAY, 12), ("run", "bike"), 5.0, bike_days=(5,)), snap)

    def test_the_deload_says_it(self):
        plan = self.plan()
        deloads = [w for w in pe.plan_answer(plan)["weeks"] if w["kind"] == "deload"]
        self.assertTrue(deloads)
        for w in deloads:
            rides = [s["role"] for s in w["sessions"] if s.get("sport") == "bike"]
            self.assertEqual(rides, ["long"])
            b = w["sports"]["bike"]
            said = [x["detail"] for x in warnings_of(plan, "volume_capped") if x["dates"] == [w["start"]]]
            self.assertEqual(
                said,
                [
                    f"week {w['week']}: the rides stop at {b['planned']} of {b['target']} min: the long ride "
                    f"({b['long']} min) leave {b['target'] - b['planned']} min, under one 45-minute easy ride, so the "
                    f"deload has no easy ride"
                ],
            )

    def test_the_sessions_do_not_change(self):
        plan = self.plan()
        with unittest.mock.patch.object(pr.fill, "_say_small_leftover"):
            bare = self.plan()
        self.assertEqual(pe.plan_answer(plan)["weeks"], pe.plan_answer(bare)["weeks"])


if __name__ == "__main__":
    unittest.main()
