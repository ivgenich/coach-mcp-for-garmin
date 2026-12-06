"""D-cal (1.2.0 app test 1.5): the long and hard sessions already on the calendar count in the plan.

A long calendar session of a sport (classified long, or at least 0.8 x that week's long target in its unit) is
that week's long session of the sport: the plan places no other long session of it that week, and none within 2
days of it. A hard calendar session is one of that week's quality sessions of its sport: the plan places one
fewer. Each choice is said (calendar_long, calendar_quality), dated with the calendar's date, and the invariant
calendar_counted checks the plan. Fictional athletes.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_bike as pb
import plan_engine as pe
import plan_multi as pm
import test_plan_swim as tps

D = dt.date
TODAY = D(2027, 11, 24)


def run_plan(fixed=()):
    snap = dataclasses.replace(pe.sample_snapshot(TODAY), fixed=tuple(fixed))
    return pe.build_plan(
        pe.PlanInputs(race_date=D(2028, 3, 10), goal_time_s=3 * 3600 + 45 * 60), snap, what_if_runs=False
    )


def week_of(plan, day):
    return next(w for w in plan["weeks"] if w["start"] <= day.isoformat() <= w["end"])


def sessions(plan, sport=None):
    return [s for w in plan["weeks"] for s in w["sessions"] if sport is None or s.get("sport", "run") == sport]


def warned(plan, wid, day):
    return [w for w in plan["warnings"] if w["id"] == wid and day.isoformat() in w["dates"]]


class RunCalendar(unittest.TestCase):
    def setUp(self):
        self.free = run_plan()
        # a normal week with a long run and a hard quality run, its Wednesday and Thursday off the long-run day
        self.w = next(
            w
            for w in self.free["weeks"]
            if w["kind"] == "normal" and w["long_km"] and any(pe.hard_quality(s["role"]) for s in w["sessions"])
        )
        start = D.fromisoformat(self.w["start"])
        self.wed, self.thu = start + dt.timedelta(days=2), start + dt.timedelta(days=3)

    def test_a_long_and_a_hard_calendar_run_stand_in_for_the_weeks(self):
        cal = (
            pe.FixedSession(self.wed, "run", hard=True, minutes=60.0, km=12.0, basis="steps"),
            pe.FixedSession(self.thu + dt.timedelta(days=2), "run", long=True, minutes=130.0, km=24.0),
        )
        plan = run_plan(cal)
        w = week_of(plan, self.wed)
        self.assertIsNone(w["long_km"])
        self.assertFalse(any(s["role"] == "long" for s in w["sessions"]))
        hard_free = sum(1 for s in self.w["sessions"] if pe.hard_quality(s["role"]))
        self.assertEqual(sum(1 for s in w["sessions"] if pe.hard_quality(s["role"])), hard_free - 1)
        self.assertTrue(warned(plan, "calendar_long", cal[1].date))
        self.assertIn("km of the week's long-run target", warned(plan, "calendar_long", cal[1].date)[0]["detail"])
        self.assertTrue(warned(plan, "calendar_quality", self.wed))
        # no long run of the plan within 2 days of the calendar's, the week after included
        for s in sessions(plan):
            if s["role"] == "long":
                self.assertGreater(abs((D.fromisoformat(s["date"]) - cal[1].date).days), pe.CALENDAR_LONG_GAP_DAYS)
        self.assertIn("calendar_counted", plan["invariants"]["checked"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_a_calendar_run_of_most_of_the_long_target_is_long_too(self):
        long_km = self.w["long_km"]
        cal = (pe.FixedSession(self.wed, "run", minutes=100.0, km=round(0.85 * long_km, 1), basis="steps"),)
        plan = run_plan(cal)
        self.assertIsNone(week_of(plan, self.wed)["long_km"])
        self.assertTrue(warned(plan, "calendar_long", self.wed))
        # under 0.8 x the target: an ordinary calendar run, the plan keeps its long run
        small = run_plan((pe.FixedSession(self.wed, "run", minutes=60.0, km=round(0.5 * long_km, 1)),))
        self.assertIsNotNone(week_of(small, self.wed)["long_km"])
        self.assertFalse(warned(small, "calendar_long", self.wed))

    def test_no_long_run_of_the_plan_within_two_days_of_another_weeks_calendar_long_run(self):
        # the long run on the week's last day; a long calendar run the next Monday
        monday = D.fromisoformat(self.w["end"]) + dt.timedelta(days=1)
        plan = run_plan((pe.FixedSession(monday, "run", long=True, minutes=120.0),))
        for s in sessions(plan):
            if s["role"] == "long":
                self.assertGreater(
                    abs((D.fromisoformat(s["date"]) - monday).days), pe.CALENDAR_LONG_GAP_DAYS, s["date"]
                )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        if week_of(plan, D.fromisoformat(self.w["start"]))["long_km"] is None:
            said = [w for w in plan["warnings"] if w["id"] == "calendar_long" and w["dates"][0] == self.w["start"]]
            self.assertTrue(said and monday.isoformat() in said[0]["detail"])

    def test_a_week_whose_long_run_days_are_all_near_a_calendar_long_run_is_a_calendar_week(self):
        # a half in 5 weeks, runs on Tuesday, Saturday and Sunday, long calendar runs on the Sunday before week 1
        # and the Monday after it: week 1 (the only normal week 21+ days out) has no day for a long run. It is a
        # calendar week (rule 2 and long_cap), so the plan still passes long_cap (the Hypothesis properties found
        # long_cap failing: "no long run in any normal week 21 or more days before the race")
        fixed = (
            pe.FixedSession(D(2027, 11, 28), "run", long=True, minutes=120.0),
            pe.FixedSession(D(2027, 12, 6), "run", long=True, minutes=120.0),
        )
        snap = dataclasses.replace(pe.sample_snapshot(TODAY), fixed=fixed)
        inputs = pe.PlanInputs(
            race_date=D(2027, 12, 26), race_distance="half", run_days=(1, 5, 6), rest_days=(0, 2, 3, 4), long_run_day=6
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        w1 = next(w for w in plan["weeks"] if w["week"] == 1)
        self.assertIsNone(w1["long_km"])
        said = [w for w in plan["warnings"] if w["id"] == "calendar_long" and w["dates"][0] == w1["start"]]
        self.assertIn("within 2 days of the long run on the calendar on 2027-12-06", said[0]["detail"])
        ctx = plan["_check"]["ctx"]
        self.assertTrue(pe.calendar_week(next(w for w in plan["_check"]["weeks"] if w.number == 1), ctx))

    def test_the_invariant_names_a_long_run_beside_a_calendar_long_run(self):
        week = pe.Week(number=3, start=D(2027, 12, 13), phase="base", kind="normal", long_target=pe.Meters(20000.0))
        week.sessions = [
            pe.Session(key="2027-12-19-run", date=D(2027, 12, 19), role="long", distance=pe.Meters(20000.0))
        ]
        cal = [pe.FixedSession(D(2027, 12, 16), "run", minutes=110.0, km=17.0)]
        self.assertEqual(
            pe.calendar_counted_problems([week], cal, lambda w, _s: float(w.long_target)),
            ["week 3: a long run on 2027-12-19 beside the long run on the calendar on 2027-12-16"],
        )
        # without the size rule only a session classified long counts
        self.assertEqual(pe.calendar_counted_problems([week], cal), [])
        near = [pe.FixedSession(D(2027, 12, 21), "run", long=True)]
        self.assertEqual(len(pe.calendar_counted_problems([week], near)), 1)
        self.assertEqual(pe.calendar_counted_problems([week], [dataclasses.replace(near[0], own=True)]), [])


class BikeCalendar(unittest.TestCase):
    INPUTS = pe.PlanInputs(
        race_date=D(2028, 4, 15), sport="bike", race_distance="custom", distance_m=160000.0, plan_sports=("bike",)
    )

    def plan(self, fixed=()):
        snap = pb.sample_snapshot(TODAY, (5.5, 6.0, 5.0, 6.5, 5.8, 6.2, 5.6, 6.4), 3.5, ftp_w=245, fixed=fixed)
        return pe.build_plan(self.INPUTS, snap, what_if_runs=False)

    def test_a_long_and_a_hard_calendar_ride_stand_in_for_the_weeks(self):
        free = self.plan()
        w0 = next(
            w
            for w in free["weeks"]
            if w["kind"] == "normal"
            and any(s["role"] == "long" for s in w["sessions"])
            and any(s["role"] in pb.QUALITY_ROLES for s in w["sessions"])
        )
        start = D.fromisoformat(w0["start"])
        tue, thu = start + dt.timedelta(days=1), start + dt.timedelta(days=3)
        plan = self.plan(
            (
                pe.FixedSession(tue, "bike", hard=True, minutes=75.0, basis="steps"),
                pe.FixedSession(thu, "bike", long=True, minutes=200.0),
            )
        )
        w = week_of(plan, tue)
        self.assertFalse(any(s["role"] == "long" for s in w["sessions"]))
        q_free = sum(1 for s in w0["sessions"] if s["role"] in pb.QUALITY_ROLES)
        self.assertEqual(sum(1 for s in w["sessions"] if s["role"] in pb.QUALITY_ROLES), q_free - 1)
        self.assertTrue(warned(plan, "calendar_long", thu))
        self.assertTrue(warned(plan, "calendar_quality", tue))
        for s in sessions(plan):
            if s["role"] == "long":
                self.assertGreater(abs((D.fromisoformat(s["date"]) - thu).days), pe.CALENDAR_LONG_GAP_DAYS)
        self.assertIn("calendar_counted", plan["invariants"]["checked"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class SwimCalendar(unittest.TestCase):
    def plan(self, fixed=(), **kw):
        snap = dataclasses.replace(tps.swim_snapshot(TODAY, tps.G11_WEEKS), fixed=tuple(fixed))
        return pe.build_plan(
            tps.swim_inputs(D(2028, 3, 19), 3800.0, goal_time_s=3600 + 15 * 60, **kw), snap, what_if_runs=False
        )

    def test_a_long_and_a_hard_calendar_swim_stand_in_for_the_weeks(self):
        free = self.plan()
        w0 = next(
            w
            for w in free["weeks"]
            if w["kind"] == "normal" and w["phase"] == "build" and any(s["role"] == "long" for s in w["sessions"])
        )
        start = D.fromisoformat(w0["start"])
        tue, thu = start + dt.timedelta(days=1), start + dt.timedelta(days=3)
        plan = self.plan(
            (
                pe.FixedSession(tue, "swim", hard=True, minutes=60.0, km=2.5, basis="steps"),
                pe.FixedSession(thu, "swim", long=True, minutes=80.0, km=3.6),
            )
        )
        w = week_of(plan, tue)
        self.assertFalse(any(s["role"] == "long" for s in w["sessions"]))
        quality = ("threshold", "intervals")
        q_free = sum(1 for s in w0["sessions"] if s["role"] in quality)
        self.assertEqual(sum(1 for s in w["sessions"] if s["role"] in quality), max(0, q_free - 1))
        self.assertTrue(warned(plan, "calendar_long", thu))
        if q_free:
            self.assertTrue(warned(plan, "calendar_quality", tue))
        for s in sessions(plan):
            if s["role"] == "long":
                self.assertGreater(abs((D.fromisoformat(s["date"]) - thu).days), pe.CALENDAR_LONG_GAP_DAYS)
        self.assertIn("calendar_counted", plan["invariants"]["checked"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_the_weeks_other_swims_stay_under_its_long_swim_target(self):
        # rule 1 of the swims holds with the calendar's long swim: no other swim of the week takes the long swim's
        # metres (before, one easy swim took them and its time passed the daily report's 75-minute long swim, so
        # cross_engine failed on the owner's calendar in a full-distance triathlon). Two swim days, Thursday the
        # calendar's: the week's one swim of the plan took 4.1 km beside a 3.2 km long-swim target
        free = self.plan(swim_days=(3, 5))
        w0 = next(
            w
            for w in free["weeks"]
            if w["kind"] == "normal" and w["phase"] == "build" and any(s["role"] == "long" for s in w["sessions"])
        )
        long_km = next(s["km"] for s in w0["sessions"] if s["role"] == "long")
        thu = D.fromisoformat(w0["start"]) + dt.timedelta(days=3)
        plan = self.plan((pe.FixedSession(thu, "swim", long=True, minutes=85.0, km=3.6),), swim_days=(3, 5))
        w = week_of(plan, thu)
        self.assertTrue(w["sessions"])
        self.assertLessEqual(max(s["km"] for s in w["sessions"]), long_km)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class SwimCalendarShareIsSaid(unittest.TestCase):
    """r5-text's warning-number checker read "the week ends at 3200 of 7900 m ...; the other 1500 m are not
    placed" as 1500 m short of 7900 - 3200 = 4700, because the clause that the calendar's long swim stands in for
    3200 m of the week came after it (r5-cal) and the checker did not count it (the synthetic fuzz: every one of
    its 378 failures of 4000 plans). The calendar's share now comes before the metres not placed, and the checker
    takes it off as it takes off a blocked date's share."""

    def test_the_calendar_share_comes_before_the_metres_not_placed_and_adds_up(self):
        import test_plan_warning_numbers as twn

        sc = SwimCalendar()
        free = sc.plan(swim_days=(3, 5))
        w0 = next(
            w
            for w in free["weeks"]
            if w["kind"] == "normal" and w["phase"] == "build" and any(s["role"] == "long" for s in w["sessions"])
        )
        thu = D.fromisoformat(w0["start"]) + dt.timedelta(days=3)
        plan = pe.plan_answer(
            sc.plan((pe.FixedSession(thu, "swim", long=True, minutes=85.0, km=3.6),), swim_days=(3, 5))
        )
        text = next(x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == [w0["start"]])
        share = f"; the long swim on the calendar on {thu.isoformat()} stands in for the week's long swim ("
        self.assertIn(share, text)
        self.assertIn("are not placed", text)
        self.assertLess(text.index(share), text.index("are not placed"), text)
        self.assertEqual(twn.problems(plan), [])


class DeloadCalendarLongSwim(unittest.TestCase):
    """5.6 (r5-shape) gives a deload whose long swim the factor takes under 1500 m a 1500 m long swim; D-cal
    (r5-cal) credits a calendar long swim only in a week whose long-swim target is at least 1500 m, and 5.6 ran
    after that check. So a deload with a long calendar swim got the plan's 1500 m long swim beside it
    (calendar_counted, 6 plans of 4000 in the synthetic fuzz). A fictional 7000 m swimmer, three swim days, a
    1500 m race: the deload's long target is 1200 m (its long_ref 1600 m)."""

    def test_the_calendar_long_swim_stands_in_for_the_deloads(self):
        import test_plan_live2_swim as tl2

        snap = pm.sample_snapshot(D(2026, 11, 25), [40] * 8, [4] * 8, [7000] * 8, swim_pace_s=110.0)
        inputs = tl2._swim(
            pe.monday(D(2026, 11, 25)) + dt.timedelta(days=7 * 16 + 5), 1500.0, swim_days=(1, 3, 6), long_swim_day=6
        )
        week4 = next(w for w in tl2._plan(inputs, snap)["weeks"] if w["week"] == 4)
        self.assertEqual((week4["kind"], week4["sports"]["swim"]["long"]), ("deload", 1500))  # 5.6
        wed = D.fromisoformat(week4["start"]) + dt.timedelta(days=2)
        plan = tl2._plan(
            inputs, dataclasses.replace(snap, fixed=(pe.FixedSession(wed, "swim", long=True, minutes=40.0, km=1.5),))
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        w = week_of(plan, wed)
        self.assertFalse(any(s["role"] == "long" for s in w["sessions"]))
        self.assertTrue(warned(plan, "calendar_long", wed))
        self.assertFalse([x for x in plan["warnings"] if x["id"] == "long_swim_dropped" and x["dates"] == [w["start"]]])


class YieldedLongRunsOweLongCapNone(unittest.TestCase):
    """long_cap fails a plan whose normal weeks 14+ days out (a 10K) that could hold a long run hold none. The long
    run's yield (r5-shape) takes a long run whole in a week too small for it and one easy run of the minimum
    (long_run_dropped), and the calendar's weeks (r5-cal) are no such weeks; a fictional 10 km-a-week runner on
    seven run days, a long calendar run on the first Sunday and a B race at Christmas had only yield weeks left,
    so long_cap failed though each week said why (the synthetic fuzz, 1 plan of 4000)."""

    def test_a_plan_whose_only_long_run_weeks_yielded_passes_long_cap(self):
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [10.0, 9.4, 8.9, 8.3, 7.7, 7.1, 6.6, 6.0],
            [0.0] * 8,
            [0.0] * 8,
            lt_pace_s=None,
            fixed=(pe.FixedSession(D(2026, 12, 6), "run", long=True, minutes=100.0, km=15.0),),
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 2, 14),
            run_days=tuple(range(7)),
            rest_days=(),
            long_run_day=0,
            race_distance="10k",
            quality_per_week=1,
            b_races=(pe.BRace(D(2026, 12, 25), "tri_olympic"),),
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        yielded = [x for x in plan["warnings"] if x["id"] == "long_run_dropped"]
        # weeks 7, 8 and 9; week 9, the week before the taper, was a deload until rules v5 (owner's decision 2)
        self.assertEqual(len(yielded), 3)
        early = [
            w
            for w in plan["weeks"]
            if w["kind"] == "normal" and (D(2027, 2, 14) - D.fromisoformat(w["start"])).days >= 14
        ]
        self.assertFalse(any(w["long_km"] for w in early))
        # without the B race the weeks grow past the yield and hold their long runs
        free = pe.build_plan(dataclasses.replace(inputs, b_races=()), snap, what_if_runs=False)
        self.assertTrue(free["invariants"]["ok"], free["invariants"]["failed"])
        self.assertTrue(any(w["long_km"] for w in free["weeks"] if w["kind"] == "normal"))


class SeveralCalendarLongs(unittest.TestCase):
    def test_one_warning_names_every_long_calendar_run_of_the_week(self):
        free = run_plan()
        w0 = next(w for w in free["weeks"] if w["kind"] == "normal" and w["long_km"])
        start = D.fromisoformat(w0["start"])
        days = [start, start + dt.timedelta(days=2), start + dt.timedelta(days=4)]
        plan = run_plan(tuple(pe.FixedSession(d, "run", long=True, minutes=95.0) for d in days))
        said = [w for w in plan["warnings"] if w["id"] == "calendar_long" and w["dates"][0] == days[0].isoformat()]
        self.assertEqual(said[0]["dates"], [d.isoformat() for d in days])
        self.assertIn(
            f"the long runs on the calendar on {days[0].isoformat()}, {days[1].isoformat()} and "
            f"{days[2].isoformat()} stand in for this week's long run",
            said[0]["detail"],
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class CalendarLongIsSaid(unittest.TestCase):
    """long_said and slot_unused (r5-shape) read calendar_long (r5-cal): a calendar session get_daily_status does
    not call long but at least 0.8 x the week's long target stands in for the week's long session, and its week
    has no long session of the plan's. Both checks exempted only a calendar session classified long or hard, so
    such a week failed them though calendar_long said why (the synthetic fuzz: 724 plans of 4000 failed long_said
    and 557 slot_unused, every one with a calendar)."""

    def test_says_long_gone_reads_calendar_long_of_its_sport(self):
        x = pe.calendar_long_warning("run", [pe.FixedSession(D(2027, 12, 16), "run", km=17.0)], 20000.0)
        self.assertTrue(pe.says_long_gone(x, "run"))
        self.assertFalse(pe.says_long_gone(x, "bike"))
        ride = pe.calendar_long_warning("bike", [pe.FixedSession(D(2027, 12, 16), "bike", minutes=150.0)])
        self.assertTrue(pe.says_long_gone(ride, "bike"))
        self.assertFalse(pe.says_long_gone(ride, "swim"))

    def test_a_run_plan_with_a_sized_calendar_long_run_passes_long_said(self):
        free = run_plan()
        w = next(w for w in free["weeks"] if w["kind"] == "normal" and w["long_km"])
        wed = D.fromisoformat(w["start"]) + dt.timedelta(days=2)
        plan = run_plan((pe.FixedSession(wed, "run", minutes=100.0, km=round(0.85 * w["long_km"], 1)),))
        self.assertIsNone(week_of(plan, wed)["long_km"])
        self.assertIn("long_said", plan["invariants"]["checked"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_a_multisport_plan_with_a_sized_calendar_long_run_passes_long_said_and_slot_unused(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [40.0] * 8, [4.0] * 8, [0.0] * 8)
        inputs = pe.PlanInputs(race_date=D(2027, 4, 11), race_distance="half", plan_sports=("run", "bike"))
        free = pe.build_plan(inputs, snap, what_if_runs=False)
        w = next(w for w in free["weeks"] if w["kind"] == "normal" and w["long_km"])
        wed = D.fromisoformat(w["start"]) + dt.timedelta(days=2)
        fixed = (pe.FixedSession(wed, "run", minutes=110.0, km=round(0.9 * w["long_km"], 1)),)
        plan = pe.build_plan(inputs, dataclasses.replace(snap, fixed=fixed), what_if_runs=False)
        self.assertFalse(
            any(s["role"] == "long" and s.get("sport", "run") == "run" for s in week_of(plan, wed)["sessions"])
        )
        self.assertTrue(warned(plan, "calendar_long", wed))
        self.assertTrue({"long_said", "slot_unused"} <= set(plan["invariants"]["checked"]))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class MultiCalendar(unittest.TestCase):
    """A fictional runner who rides: a long calendar run and a hard calendar ride in one week."""

    def plan(self, fixed=()):
        snap = pm.sample_snapshot(D(2026, 11, 25), [40.0] * 8, [4.0] * 8, [0.0] * 8, fixed=fixed)
        inputs = pe.PlanInputs(
            race_date=D(2027, 4, 11), race_distance="half", plan_sports=("run", "bike"), bike_quality=1
        )
        return pe.build_plan(inputs, snap, what_if_runs=False)

    def test_the_layout_and_the_planners_count_the_calendar(self):
        free = self.plan()
        w0 = next(
            w
            for w in free["weeks"]
            if w["kind"] == "normal"
            and any(s["role"] == "long" and s.get("sport", "run") == "run" for s in w["sessions"])
            and any(s.get("sport") == "bike" and s["role"] in pb.QUALITY_ROLES for s in w["sessions"])
        )
        start = D.fromisoformat(w0["start"])
        tue, wed = start + dt.timedelta(days=1), start + dt.timedelta(days=2)
        plan = self.plan(
            (
                pe.FixedSession(tue, "bike", hard=True, minutes=70.0, basis="steps"),
                pe.FixedSession(wed, "run", long=True, minutes=110.0, km=20.0),
            )
        )
        w = week_of(plan, tue)
        self.assertFalse(any(s["role"] == "long" and s.get("sport", "run") == "run" for s in w["sessions"]))
        q_free = sum(1 for s in w0["sessions"] if s.get("sport") == "bike" and s["role"] in pb.QUALITY_ROLES)
        self.assertEqual(
            sum(1 for s in w["sessions"] if s.get("sport") == "bike" and s["role"] in pb.QUALITY_ROLES), q_free - 1
        )
        self.assertTrue(warned(plan, "calendar_long", wed))
        self.assertTrue(warned(plan, "calendar_quality", tue))
        self.assertIn("calendar_counted", plan["invariants"]["checked"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class CalendarVolumeCounts(unittest.TestCase):
    """C1 (coach review of D-cal, "a calendar session counts toward the week"): only a long calendar run's share
    of the week stayed off the plan's runs, so a fictional 10K week of 43 km beside 65 km of calendar runs got
    17 km more of the plan's. Every calendar session's km (or minutes, or metres) now counts toward the week;
    the plan's own sessions take what is left (calendar_volume), and acwr_floor names the calendar sessions."""

    def build(self, sports=None):
        import plan_multi as pm

        F = pe.FixedSession
        fixed = (
            F(D(2026, 11, 30), "run", False, True, 120.0, km=22.0),
            F(D(2026, 12, 2), "run", True, False, 110.0, km=20.0),
            F(D(2026, 12, 4), "run", False, True, 120.0, km=23.0),
        )
        snap = pm.sample_snapshot(D(2026, 11, 25), [40.0] * 8, [3.0] * 8, [4000.0] * 8, fixed=fixed)
        kw = dict(race_date=D(2027, 2, 28), race_distance="10k")
        if sports:
            kw["plan_sports"] = sports
        return pe.build_plan(pe.PlanInputs(**kw), snap, what_if_runs=False)

    def test_a_week_the_calendar_fills_places_no_run_of_the_plan(self):
        for sports in (None, ("run", "swim")):
            with self.subTest(sports=sports):
                plan = self.build(sports)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                week1 = next(w for w in plan["weeks"] if w["week"] == 1)
                runs = [s for s in week1["sessions"] if (s.get("sport") or "run") == "run" and s["role"] != "race"]
                self.assertEqual(runs, [])
                said = next(x["detail"] for x in plan["warnings"] if x["id"] == "calendar_volume")
                self.assertIn("count toward this week's", said)
                self.assertIn("(65.0 km)", said)


if __name__ == "__main__":
    unittest.main()
