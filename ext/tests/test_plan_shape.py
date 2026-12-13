"""Plan shape and intent checks (round 5 of 1.2.0, the owner's Claude-app test): every long and quality session a
plan's rules or week layout give a sport is planned or said, long sessions build, and hard days never run three
in a row. Standard library only; every athlete here is fictional (synthetic numbers)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import itertools
import json
import unittest

from unittest import mock

import plan_engine as pe
import plan_multi as pm
import plan_tri

D = dt.date
TODAY = D(2027, 11, 24)
SWIM_M = [5000, 5500, 5000, 5500, 5200, 5600, 5400, 5600]


def build(inputs, snap):
    return pe.build_plan(inputs, snap, what_if_runs=False)


def weeks_of(plan, kind=None):
    return [w for w in plan["weeks"] if w["kind"] != "week0" and (kind is None or w["kind"] == kind)]


def warned(plan, wid, week):
    return any(x["id"] == wid and week["start"] in (x.get("dates") or []) for x in plan["warnings"])


def failed(plan):
    return {x["id"] for x in plan["invariants"]["failed"]}


def ten_k_with_swims(swim_m):
    """A 10K with swims Monday, Wednesday and Friday and runs on the other days (no rest day). L2: the supporting
    swims' long-swim cap is 1.1 x the longest recent swim (at least 1500 m, at most 4200 m)."""
    snap = pm.sample_snapshot(TODAY, [30] * 8, [0] * 8, swim_m)
    inputs = pe.PlanInputs(
        race_date=D(2028, 3, 12),
        race_distance="10k",
        plan_sports=("run", "swim"),
        run_days=(1, 3, 5, 6),
        swim_days=(0, 2, 4),
        rest_days=(),
    )
    return build(inputs, snap)


class DeloadLongSession(unittest.TestCase):
    """5.6: a deload whose long session the factor took under the sport's minimum planned none and said nothing
    (a 10K with swims: weeks 4, 8 and 12 without a long swim, while a 70.3 kept one)."""

    def test_a_deload_with_room_swims_a_1500_m_long_swim(self):
        # long swims of 1800-1900 m (L2: 1.1 x the longest recent swim, 1800 m), which the deload factor takes
        # under 1500 m
        plan = ten_k_with_swims([3000, 3500, 3000, 3500, 3200, 3600, 3400, 3600])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        deloads = weeks_of(plan, "deload")
        self.assertEqual(len(deloads), 3)
        for w in deloads:
            with self.subTest(week=w["week"]):
                longs = [s for s in w["sessions"] if s.get("sport") == "swim" and s["role"] == "long"]
                self.assertEqual([s["m"] for s in longs], [1500])

    def test_a_deload_without_room_says_why(self):
        plan = ten_k_with_swims([3000] * 8)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        deloads = weeks_of(plan, "deload")
        # (1.2.2 review: the swims grow past two 1500 m swims now, so the later deloads have room for the long
        # swim; they stayed at 2400 m, each week growing from the two swims the long swim's cap had cut)
        self.assertEqual([w["sports"]["swim"]["target"] for w in deloads], [2800, 3400, 3800])
        for w in deloads[:1]:
            with self.subTest(week=w["week"]):
                self.assertFalse(any(s.get("sport") == "swim" and s["role"] == "long" for s in w["sessions"]))
                text = next(
                    x["detail"] for x in plan["warnings"] if x["id"] == "long_swim_dropped" and w["start"] in x["dates"]
                )
                self.assertIn("under the 1500 m long-swim minimum", text)
        for w in deloads[1:]:
            with self.subTest(week=w["week"]):
                self.assertEqual(
                    [s["m"] for s in w["sessions"] if s.get("sport") == "swim" and s["role"] == "long"], [1500]
                )

    def test_a_supporting_swims_long_swim_cap_comes_from_the_longest_recent_swim(self):
        """L2 (1.2.0 decision): a run race's swims took their long-swim cap from a fixed 1500 m "race" (1650 m:
        1600 m long swims for a swimmer of 1800 m swims). Now it is 1.1 x the longest recent swim (1980 m), at
        least 1500 m and at most 4200 m, and long_held names it so."""
        plan = ten_k_with_swims([3000, 3500, 3000, 3500, 3200, 3600, 3400, 3600])
        longs = [
            s["m"] for w in plan["weeks"] for s in w["sessions"] if s.get("sport") == "swim" and s["role"] == "long"
        ]
        self.assertEqual(max(longs), 1900)
        held = next(x["detail"] for x in plan["warnings"] if x["id"] == "long_held" and "swim" in x["detail"])
        self.assertIn(
            "the long swim's cap (1980 m: 1.1 x your longest swim of the last 8 weeks (1800 m), at least 1500 m", held
        )
        import plan_swim

        self.assertEqual(plan_swim.support_long_cap_m(pe.RULES, 0.0, 4200.0), 1500.0)  # no long swim recently
        self.assertEqual(plan_swim.support_long_cap_m(pe.RULES, 5000.0, 4200.0), 4200.0)
        self.assertEqual(plan_swim.support_long_cap_m(pe.RULES, 2000.0, 1800.0), 1800.0)  # max_long_swim_m

    def test_a_small_riders_deloads_say_why_they_have_no_long_ride(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [0] * 8, [1.0] * 8, [0] * 8)
        plan = build(
            pe.PlanInputs(race_date=D(2027, 3, 14), sport="bike", race_distance="custom", distance_m=40000.0), snap
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        for w in weeks_of(plan, "deload"):
            with self.subTest(week=w["week"]):
                self.assertTrue(any(s["role"] == "long" for s in w["sessions"]) or warned(plan, "long_ride_dropped", w))

    def test_a_small_runners_deloads_say_why_they_have_no_long_run(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [10.0, 9.4, 8.9, 8.3, 7.7, 7.1, 6.6, 6.0], [0] * 8, [0] * 8)
        plan = build(
            pe.PlanInputs(race_date=D(2027, 5, 15), race_distance="marathon", run_days=tuple(range(7)), rest_days=()),
            snap,
        )
        self.assertNotIn("long_said", failed(plan))
        deloads = weeks_of(plan, "deload")
        self.assertTrue(deloads)
        self.assertTrue(warned(plan, "long_run_dropped", deloads[0]))
        for w in deloads:
            with self.subTest(week=w["week"]):
                self.assertTrue(any(s["role"] == "long" for s in w["sessions"]) or warned(plan, "long_run_dropped", w))


class DeloadLower(unittest.TestCase):
    """L1 (1.2.0 decision): a deload week places less than the normal week before it, in every sport. A swim's
    deload had more free swim days than the capped week before it and swam more (418 fuzz plans of final6); the
    chain now holds each sport's deload target under the week before as placed, and the check deload_lower fails a
    deload that places more."""

    def test_every_deload_is_lower_and_a_bigger_one_fails(self):
        plan = ten_k_with_swims(SWIM_M)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("swim.deload_lower", plan["invariants"]["checked"])
        weeks = [w for w in plan["weeks"] if w["kind"] != "week0"]
        for prev, w in zip(weeks, weeks[1:]):
            if prev["kind"] == "normal" and w["kind"] == "deload":
                for sport in ("run", "swim"):
                    with self.subTest(week=w["week"], sport=sport):
                        self.assertLess(
                            sum(pr_amount(s, sport) for s in w["sessions"]),
                            sum(pr_amount(s, sport) for s in prev["sessions"]),
                        )
        merged = plan["_check"]["weeks"]
        dl = next(w for w in merged if w.kind == "deload")
        swim = next(s for s in dl.sessions if s.sport == "swim")
        dl.sessions.append(dataclasses.replace(swim, key=swim.key + "x", distance=pe.Meters(9000.0)))
        ctx = plan["_check"]["multi"].planners["swim"].ctx
        problems = pe.deload_lower_problems(
            merged,
            ctx,
            "swim",
            lambda x: sum(float(s.distance) for s in x.sessions if s.sport == "swim"),
            lambda x: 0.0,
            lambda x: 100.0,
            lambda v: f"{int(v)} m",
        )
        self.assertTrue(any(f"week {dl.number}: the deload places" in p for p in problems), problems)


def pr_amount(s, sport):
    if (s.get("sport") or "run") != sport or s["role"] in ("race", "b_race"):
        return 0.0
    return float((s.get("km") if sport == "run" else s.get("m")) or 0.0)


class BrickStructureText(unittest.TestCase):
    """C13: a brick run's structure read "2700 s easy at ..."; whole minutes of 10 or more are said in minutes."""

    def test_time_steps_read_in_minutes(self):
        paces = pe.Paces(None, None, pe.RULES)
        brick = pe.Session(
            "20271211-brick",
            D(2027, 12, 11),
            "easy",
            pe.Meters(0.0),
            (pe.Step("interval", "time", 2700.0, "easy"),),
            sport="run",
        )
        self.assertEqual(pe.structure_text(brick, paces), "45 min easy")
        strides = pe.Session(
            "x",
            D(2027, 12, 11),
            "strides",
            pe.Meters(0.0),
            (pe.Step("interval", "time", 20.0, "strides"),),
            sport="run",
        )
        self.assertEqual(pe.structure_text(strides, paces), "20 s strides")


class BrickPeakStep(unittest.TestCase):
    """V2-F5: a short 70.3's build bricks of 15 and 20 min jumped to 35 in its peak week (the peak started from
    at least 30); brick_held says "+5 ... each peak week". The peak now steps 5 from the build's last brick."""

    def test_the_peak_steps_from_the_builds_last_brick(self):
        import plan_tri

        self.assertEqual([plan_tri.brick_run("peak", "70.3", k, build_weeks=2) for k in range(3)], [25, 30, 35])
        self.assertEqual(plan_tri.brick_run("peak", "full", 0, build_weeks=0), 15)
        self.assertEqual(plan_tri.brick_run("peak", "70.3", 0, build_weeks=12), 45)


class LongSaid(unittest.TestCase):
    """long_said fails a normal or deload week whose long session is gone with no warning, and passes it once a
    warning dated in the week says why."""

    def test_a_silent_missing_long_swim_fails_and_a_warning_passes(self):
        plan = ten_k_with_swims(SWIM_M)
        mp = plan["_check"]["multi"]
        merged = plan["_check"]["weeks"]
        week = next(w for w in merged if w.kind == "deload")
        week.sessions = [s for s in week.sessions if not (s.sport == "swim" and s.role == "long")]
        res = pm.multi_long_said(mp, merged, plan["warnings"])
        self.assertFalse(res["ok"])
        self.assertIn(f"week {week.number} (deload): no long swim", res["detail"])
        said = list(plan["warnings"]) + [
            {"id": "long_swim_dropped", "dates": [week.start.isoformat()], "detail": "a reason"}
        ]
        self.assertTrue(pm.multi_long_said(mp, merged, said)["ok"])

    def test_a_long_dropped_naming_another_sport_says_nothing(self):
        self.assertFalse(
            pe.says_long_gone({"id": "long_dropped", "detail": "2 week(s) without a long bike session"}, "swim")
        )
        self.assertTrue(
            pe.says_long_gone({"id": "long_dropped", "detail": "2 week(s) without a long swim session"}, "swim")
        )
        self.assertTrue(pe.says_long_gone({"id": "long_dropped", "detail": pe._FALLBACK_TEXT["long_dropped"]}, "run"))

    def test_an_acwr_cut_says_only_its_own_sports_long_session_is_gone(self):
        """Verifier of final7 (V2-F7): any acwr_cut excused any sport's missing long session, a ride's cut a
        missing long run and the other way round. It now counts only when it names the sport's long session."""
        ride_cut = {
            "id": "acwr_cut",
            "detail": "week 3: bike easy 2026-12-15 60 -> 30 min: the planned acute:chronic "
            "ratio reached 1.6 on 2026-12-15 (limit 1.5)",
        }
        self.assertFalse(pe.says_long_gone(ride_cut, "run"))
        self.assertFalse(pe.says_long_gone(ride_cut, "bike"))
        long_ride = dict(ride_cut, detail="week 3: bike long 2026-12-19 180 -> 120 min: the planned ratio ...")
        self.assertTrue(pe.says_long_gone(long_ride, "bike"))
        self.assertFalse(pe.says_long_gone(long_ride, "swim"))
        run = {"id": "acwr_cut", "detail": "run km cut from 40.0 to 30.0 km (long run 2026-12-20 dropped): ..."}
        self.assertTrue(pe.says_long_gone(run, "run"))
        self.assertFalse(pe.says_long_gone(run, "bike"))
        ride = {"id": "acwr_cut", "detail": "ride time cut from 300 to 200 min (long ride 2026-12-19 dropped): ..."}
        self.assertTrue(pe.says_long_gone(ride, "bike"))
        self.assertFalse(pe.says_long_gone(ride, "run"))
        swim = {"id": "acwr_cut", "detail": "swim metres cut from 6000 to 4000 m (long 2026-12-20 dropped): ..."}
        self.assertTrue(pe.says_long_gone(swim, "swim"))
        self.assertFalse(pe.says_long_gone(swim, "run"))

    def test_the_check_is_listed_in_every_kind_of_plan(self):
        swim = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 3, 12), sport="swim", race_distance="custom", distance_m=3800.0),
            pm.sample_snapshot(TODAY, [0] * 8, [0] * 8, SWIM_M),
            what_if_runs=False,
        )
        bike = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 3, 12), sport="bike", race_distance="custom", distance_m=90000.0),
            pm.sample_snapshot(TODAY, [0] * 8, [4.0] * 8, [0] * 8),
            what_if_runs=False,
        )
        run = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half"),
            pm.sample_snapshot(TODAY, [30] * 8, [0] * 8, [0] * 8),
            what_if_runs=False,
        )
        for name, plan in (("multi", ten_k_with_swims(SWIM_M)), ("swim", swim), ("bike", bike), ("run", run)):
            with self.subTest(plan=name):
                self.assertIn("long_said", plan["invariants"]["checked"])
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


CAL = (
    pe.FixedSession(D(2027, 11, 25), "run", False, True, 120.0),
    pe.FixedSession(D(2027, 11, 27), "run", False, True, 150.0),
    pe.FixedSession(D(2027, 11, 30), "bike", False, False, 60.0),
    pe.FixedSession(D(2027, 11, 30), "swim", False, False, 45.0),
)


def ten_k_beside(sports, run_km=25, run_days=(1, 3, 6), rest_days=(0, 2, 4, 5)):
    """A 10K (runs Tuesday, Thursday, Sunday) with two long calendar runs before week 1 and a calendar ride and
    swim on week 1's Tuesday, recorded loads: the load cap binds in week 1."""
    snap = pm.sample_snapshot(TODAY, [run_km] * 8, [3.0] * 8, [3000] * 8, loads=True, fixed=CAL)
    return build(
        pe.PlanInputs(
            race_date=D(2028, 3, 12), race_distance="10k", plan_sports=sports, run_days=run_days, rest_days=rest_days
        ),
        snap,
    )


def week1_run_km(plan):
    return next(w for w in plan["weeks"] if w["week"] == 1)["planned_km"]


def week1_parity_problem(plan, alone_km):
    """Why the run's week 1 beside another sport breaks parity with the same runner's plan of runs (`alone_km`, its
    week 1), or None: more than a tenth over it with no word of the load cap, or (verifier of final7, V2-F8) with
    the cap's "nothing left to cut" (acwr_floor) beside a run it could still cut: an easy or strides run over the
    easy minimum in a held day's 7 days. That escape alone was the symptom of the bug the check was written for
    (the cap never cut a strides run), so the check passed on the code that had it."""
    km1 = week1_run_km(plan)
    if km1 <= alone_km + 0.05:
        return None
    said = {x["id"] for x in plan["warnings"]} & {"acwr_floor", "acwr_unplanned"}
    if not said:  # the cap is silent: a tenth over is the two plans' own rounding and load mix
        return (
            None
            if km1 <= 1.10 * alone_km + 0.05
            else f"week 1 runs {km1} km against {alone_km} km alone and the load cap says nothing"
        )
    for h in plan["acwr"]["held"]:
        day = D.fromisoformat(h["date"])
        # the held day's own week: the cap cuts the sessions of the week that owns the day
        uncut = [
            s
            for w in plan["weeks"]
            if w["week"] == 1
            for s in w["sessions"]
            if s["role"] in ("easy", "strides")
            and not s.get("sport")
            and 0 <= (day - D.fromisoformat(s["date"])).days < 7
            and s["km"] > 4.05
        ]
        if uncut:
            return (
                f"week 1 runs {km1} km against {alone_km} km alone, held on {h['date']} with "
                f"{uncut[0]['role']} run {uncut[0]['date']} ({uncut[0]['km']} km) uncut"
            )
    return None


class StridesRunCut(unittest.TestCase):
    """4: the combined load cap never cut a strides run, though its body is easy km and a plan of runs only cuts
    it. With the calendar taking a run day, the week's easy km went into one strides run the cap could not touch
    and the days after it stayed over the limit (acwr_floor, "nothing left to cut")."""

    def test_no_held_day_has_an_uncut_strides_run_in_its_window(self):
        for sports in (("run", "bike"), ("run", "swim")):
            plan = ten_k_beside(sports)
            with self.subTest(sports=sports):
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                for h in plan["acwr"]["held"]:
                    day = D.fromisoformat(h["date"])
                    strides = [
                        s
                        for w in plan["weeks"]
                        for s in w["sessions"]
                        if s["role"] == "strides"
                        and 0 <= (day - D.fromisoformat(s["date"])).days < 7
                        and s["km"] > 4.05
                    ]
                    self.assertEqual(strides, [], h)

    def test_week1_runs_beside_another_sport_stay_near_the_runs_only_plan(self):
        # parity (owner's Claude-app test, 4): the run's week 1 after the cap beside swims or rides is at most a
        # tenth over the same runner's plan of runs only, unless the load cap says why (a day it could not cut)
        for run_km in (20, 25, 30):
            for days, rest in (((1, 3, 6), (0, 2, 4, 5)), ((1, 3, 5, 6), (0, 2, 4))):
                alone = week1_run_km(ten_k_beside((), run_km, days, rest))
                for sports in (("run", "bike"), ("run", "swim")):
                    plan = ten_k_beside(sports, run_km, days, rest)
                    with self.subTest(run_km=run_km, days=days, sports=sports):
                        self.assertIsNone(week1_parity_problem(plan, alone))

    def test_the_parity_check_fails_on_the_bug_it_was_written_for(self):
        # V2-F8: the symptom of item 4 as an answer: week 1 well over the runs-only plan, the cap's acwr_floor
        # ("nothing left to cut") on a day whose window holds a 12.6 km strides run
        def answer(strides_km, warnings):
            return {
                "weeks": [
                    {
                        "week": 1,
                        "planned_km": 30.0,
                        "sessions": [
                            {"date": "2027-12-02", "role": "strides", "km": strides_km},
                            {"date": "2027-12-05", "role": "long", "km": 17.4},
                        ],
                    }
                ],
                "warnings": [{"id": x} for x in warnings],
                "acwr": {"held": [{"date": "2027-12-03", "ratio": 1.35}]},
            }

        self.assertIn(
            "strides run 2027-12-02 (12.6 km) uncut", week1_parity_problem(answer(12.6, ["acwr_floor"]), 20.0)
        )
        self.assertIn("the load cap says nothing", week1_parity_problem(answer(12.6, []), 20.0))
        self.assertIsNone(week1_parity_problem(answer(4.0, ["acwr_floor"]), 20.0))  # truly nothing left to cut
        self.assertIsNone(week1_parity_problem(answer(12.6, []), 28.0))  # within a tenth, the cap silent
        self.assertIsNone(week1_parity_problem(answer(12.6, ["acwr_floor"]), 30.0))  # no more than alone


LONG_CHECK_SPORT = {"long_run_km": "run", "long_ride_min": "bike", "long_swim_m": "swim"}


def long_checks_disagree(plan):
    """The triathlon legs whose feasibility long check and long_short_of_race disagree: a failed check with no
    warning naming the sport, or the warning with a passed check (5d). [] when they agree, and for a plan that is
    no triathlon (its race sport's own checks, no long_short_of_race)."""
    mp = plan["_check"].get("multi")
    if mp is None or mp.preset is None:
        return []
    said = {
        sp
        for x in plan["warnings"]
        if x["id"] == "long_short_of_race"
        for sp in ("run", "bike", "swim")
        if x["detail"].startswith(f"the plan's longest {sp} session")
    }
    return [
        (c["id"], c["ok"], c["value"], c["limit"])
        for c in plan["feasibility"]["checks"]
        if c["id"] in LONG_CHECK_SPORT and (not c["ok"]) != (LONG_CHECK_SPORT[c["id"]] in said)
    ]


class LongCheckAndWarningAgree(unittest.TestCase):
    """5d: a triathlon's run had two bases for its longest run: the feasibility's long_run_km (the leg distance's
    smallest long run: 16 km for a 70.3, 28 km for a full) and long_short_of_race (0.8 x the leg, at most the
    longest run: 16.9 km, 25.6 km). A fictional full's 27.5 km longest run failed the check with no warning; a 70.3's 16 km
    passed it while the warning said it was short."""

    def test_every_leg_has_one_basis(self):
        for preset, race in (("full", D(2028, 7, 2)), ("70.3", D(2028, 6, 4)), ("olympic", D(2028, 5, 14))):
            for run_km in (25, 40, 55):
                for hours in (4, 8):
                    snap = pm.sample_snapshot(TODAY, [run_km] * 8, [hours] * 8, [4000] * 8)
                    plan = build(
                        pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset), snap
                    )
                    with self.subTest(preset=preset, run_km=run_km, hours=hours):
                        self.assertEqual(long_checks_disagree(plan), [])

    def test_a_70_3_run_held_at_16_km_is_short_in_both(self):
        snap = pm.sample_snapshot(TODAY, [25] * 8, [6] * 8, [4000] * 8)
        plan = build(pe.PlanInputs(race_date=D(2028, 6, 4), sport="tri", race_distance="70.3", tri_preset="70.3"), snap)
        check = next(c for c in plan["feasibility"]["checks"] if c["id"] == "long_run_km")
        self.assertEqual((check["ok"], check["value"], check["limit"]), (False, 16.0, 16.9))
        self.assertIn("0.8 x what the race's run leg needs (21.1 km)", check["detail"])


class LongRunYields(unittest.TestCase):
    """A long run that left the week's other km under one easy run, with a run day free, planned the long run and
    nothing on that day: a half's deload on three run days ended 22% under its target with no word, and a run
    beside other sports with a 7 km week planned a 4 km long run and nothing else, so each week, growing from
    what was planned, fell. The long run is now shorter by what one easy run needs, else easy runs instead
    (long_run_dropped); a leftover within a tenth of the week keeps the long run, as the rides do."""

    def _plan(self):
        snap = pm.sample_snapshot(TODAY, [16, 18, 17, 19, 18, 17, 19, 18], [0] * 8, [0] * 8)
        return build(
            pe.PlanInputs(
                race_date=D(2028, 3, 19),
                race_distance="half",
                run_days=(1, 3, 6),
                rest_days=(0, 2, 4, 5),
                quality_per_week=1,
            ),
            snap,
        )

    def test_a_deload_long_run_leaves_room_for_an_easy_run(self):
        plan = self._plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = weeks_of(plan, "deload")[0]
        self.assertGreaterEqual(week["planned_km"], week["target_km"] - 0.5)
        # the first deload is in base, after base weeks of strides: it runs strides too (rules v7)
        self.assertEqual(sorted(s["role"] for s in week["sessions"]), ["easy", "long", "strides"])

    def test_a_long_run_that_cannot_yield_enough_goes_and_says_so(self):
        snap = pm.sample_snapshot(TODAY, [7, 8, 7, 8, 7, 8, 7, 8], [0] * 8, [0] * 8)
        plan = build(
            pe.PlanInputs(
                race_date=D(2028, 3, 19),
                race_distance="half",
                run_days=(1, 3, 6),
                rest_days=(0, 2, 4, 5),
                quality_per_week=1,
            ),
            snap,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        texts = [x["detail"] for x in plan["warnings"] if x["id"] == "long_run_dropped" and "leaves" in x["detail"]]
        self.assertTrue(texts)
        self.assertIn("under one 4.0 km easy run, and shorter by that it would be under the easy minimum", texts[0])

    def test_blocking_the_easy_run_day_never_makes_the_long_run_longer(self):
        # a blocked date kept the long run from yielding at all: blocking the day of the week's easy run gave back
        # the long run's yield (4.6 -> 4.7 km), raising another day (the Hypothesis property's case)
        inputs = pe.PlanInputs(
            race_date=D(2026, 12, 7),
            race_distance="marathon",
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 8,
            week_runs=(4,) * 8,
            longest_run_8w_m=5875.0,
            lt_speed_mps=None,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        base = build(inputs, snap)
        easy = next(s for w in base["weeks"] for s in w["sessions"] if s["role"] == "easy")
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D.fromisoformat(easy["date"]),)), snap)
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])
        old = {s["date"]: s["km"] for w in base["weeks"] for s in w["sessions"]}
        for w in blocked["weeks"]:
            for s in w["sessions"]:
                self.assertLessEqual(s["km"], old.get(s["date"], 0.0), s["date"])
        self.assertNotIn(easy["date"], {s["date"] for w in blocked["weeks"] for s in w["sessions"]})

    def test_a_gap_week_never_frees_rule_7s_cut_of_a_later_b_race_week(self):
        # CI 1.2.0 final7 (the Hypothesis property's case, fictional numbers): blocking 1 Dec made week 1 a gap
        # week (rule 3), so week 2's long run got no step (5.0 km, not 5.2) and the B race week's long run, 0.77 x
        # it, fell under the 4.0 km minimum: no long run, so rule 7 cut nothing and the week placed 8.0 km
        # against 7.6 km without the block (rule 7 held its 4.0 km long run to 3.6 km, dropped, 0.4 km cut)
        inputs = pe.PlanInputs(
            race_date=D(2026, 12, 28),
            race_distance="marathon",
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
            b_races=(pe.BRace(D(2026, 12, 21), "tri_full"),),
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 30),
            week_m=(8000.0,) * 7 + (11666.0,),
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
            fixed=(pe.FixedSession(D(2026, 11, 30), "bike", False, True, None),),
        )
        base = build(inputs, snap)
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D(2026, 12, 1),)), snap)
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])
        for wa, wb in zip(base["weeks"], blocked["weeks"]):
            self.assertLessEqual(wb["planned_km"], wa["planned_km"] + 0.05, wb["start"])
        b_week = next(w for w in blocked["weeks"] if w["start"] == "2026-12-14")
        self.assertLessEqual(b_week["planned_km"], 7.6)

    def _never_raised(self, inputs, snap, day):
        base = build(inputs, snap)
        blocked = build(dataclasses.replace(inputs, blocked_dates=(day,)), snap)
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])
        for wa, wb in zip(base["weeks"], blocked["weeks"]):
            self.assertLessEqual(wb["planned_km"], wa["planned_km"] + 0.05, wb["start"])

    def test_a_gap_week_never_frees_a_calendar_long_runs_share(self):
        # extra Hypothesis seed after CI 1.2.0 r5-ci (fictional numbers): the calendar's long run of the week after
        # a gap week stood in for the long-run target the gap lowered (5.0 km, not 5.2), so the week's easy run
        # took 0.2 km more (5.4 km against 5.2 km without the block)
        inputs = pe.PlanInputs(
            race_date=D(2026, 12, 28),
            race_distance="marathon",
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 30),
            week_m=(8000.0,) * 7 + (11666.0,),
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
            fixed=(
                pe.FixedSession(D(2026, 12, 7), "run", False, True, None),
                pe.FixedSession(D(2026, 11, 30), "bike", True, False, None),
            ),
        )
        self._never_raised(inputs, snap, D(2026, 12, 1))

    def test_a_week_with_a_calendar_long_run_is_no_gap(self):
        # extra Hypothesis seed after CI 1.2.0 r5-ci (fictional numbers): a blocked day in the week whose long run
        # is the calendar's made it a gap week (rule 3: no long run of the plan and a blocked run day), so the next
        # long run got no step (12.7 km, not 14.7) and the late week's easy runs took what that lowered
        inputs = pe.PlanInputs(
            race_date=D(2027, 2, 15),
            race_distance="marathon",
            run_days=tuple(range(7)),
            rest_days=(),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 7 + (45371.0,),
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
            fixed=(pe.FixedSession(D(2027, 1, 11), "run", False, True, None),),
        )
        base = build(inputs, snap)
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D(2027, 1, 13),)), snap)
        longs = [[s["km"] for s in w["sessions"] if s["role"] == "long"] for w in base["weeks"]]
        self.assertEqual(longs, [[s["km"] for s in w["sessions"] if s["role"] == "long"] for w in blocked["weeks"]])

    def test_a_calendar_long_run_on_a_blocked_day_leaves_a_gap(self):
        # test_properties_plan_engine's gap property after the change above (fictional numbers): a travel week,
        # every day blocked, with the calendar's long run on its blocked Monday, is still rule 3's gap
        from test_plan_engine import long_step_problems

        inputs = pe.PlanInputs(
            race_date=D(2027, 2, 1),
            race_distance="marathon",
            run_days=tuple(range(7)),
            rest_days=(),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
            blocked_dates=tuple(D(2027, 1, 4) + dt.timedelta(days=i) for i in range(7)),
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 8,
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
            fixed=(pe.FixedSession(D(2027, 1, 4), "run", False, True, None),),
        )
        plan = build(inputs, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(long_step_problems(pe.plan_answer(plan)), [])

    def test_a_quality_slot_turned_easy_never_moves_km_to_a_free_day(self):
        # extra Hypothesis seed after CI 1.2.0 r5-ci (fictional numbers): rule 4 turned the week's second quality
        # session into a 7.0 km easy run on Friday; blocking Friday moved the slot to Saturday, a day the week
        # without the block leaves free, and the easy run kept its 7.0 km (16.1 km both ways)
        inputs = pe.PlanInputs(
            race_date=D(2027, 3, 1),
            race_distance="marathon",
            run_days=tuple(range(7)),
            rest_days=(),
            long_run_day=0,
            quality_per_week=2,
            max_long_km=24.0,
            long_share=0.5,
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 7 + (8317.0,),
            week_runs=(4,) * 8,
            longest_run_8w_m=9800.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        base = build(inputs, snap)
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D(2027, 2, 12),)), snap)
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])
        old = {s["date"]: s["km"] for w in base["weeks"] for s in w["sessions"]}
        for w in blocked["weeks"]:
            for s in w["sessions"]:
                self.assertLessEqual(s["km"] or 0.0, old.get(s["date"], 0.0) + 0.05, s["date"])

    def test_rule_11s_cut_of_an_easy_run_keeps_80_percent_easy(self):
        # test_properties_plan_engine's pace property after the cut above (fictional numbers): capping an easy run
        # by the week without the blocked dates took week 1 to 73% easy; rule 4 runs again after the cut
        inputs = pe.PlanInputs(
            race_date=D(2026, 12, 8),
            race_distance="marathon",
            run_days=tuple(range(7)),
            rest_days=(),
            long_run_day=0,
            quality_per_week=2,
            max_long_km=24.0,
            long_share=0.5,
            blocked_dates=(D(2026, 11, 30), D(2026, 12, 2)),
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(8000.0,) * 7 + (50075.0,),
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            lt_speed_mps=3.0,
            prediction_s=(("5k", 1667),),
            fixed=(pe.FixedSession(D(2026, 11, 30), "run", False, True, None),),
        )
        plan = build(inputs, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_a_gap_week_never_frees_the_late_limit_of_a_later_week(self):
        # CI 1.2.0 r5-ci (the Hypothesis property's case, fictional numbers): the gap lowered the peak long run
        # (5.0 km, not 5.5), and rule 3's late limit, 0.80 x it, lowered the long run 7 days before the race to
        # 4.0 km (4.4 without the block). Rule 7 cut from that lower long run, so the week placed 11.0 km against
        # 10.8 km without the block
        inputs = pe.PlanInputs(
            race_date=D(2027, 1, 11),
            race_distance="marathon",
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
            b_races=(pe.BRace(D(2026, 12, 21), "tri_full"),),
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 30),
            week_m=(8000.0,) * 7 + (14104.0,),
            week_runs=(4,) * 8,
            longest_run_8w_m=5000.0,
            prediction_s=(("marathon", 13200), ("half", 6300)),
            fixed=(pe.FixedSession(D(2026, 11, 30), "bike", False, True, None),),
        )
        base = build(inputs, snap)
        blocked = build(dataclasses.replace(inputs, blocked_dates=(D(2026, 12, 1),)), snap)
        self.assertTrue(blocked["invariants"]["ok"], blocked["invariants"]["failed"])
        for wa, wb in zip(base["weeks"], blocked["weeks"]):
            self.assertLessEqual(wb["planned_km"], wa["planned_km"] + 0.05, wb["start"])


def counterfactual_slots(plan):
    """Each long or quality slot a multisport plan's week layout dropped (a sport's long session missing from the
    layout, or fewer quality slots than the week's count) that fits beside what the sports' planners actually
    planned: the week's search re-run (its brick and the Sunday before's hard sessions as the layout had them,
    the long sessions it kept on their days, a dropped one's day searched unless the athlete asked for one, the long swim beside a land session as
    the layout's own retry) with each sport's quality slots cut to the quality sessions it placed (all of them
    when a warning says why one is empty: the week too small for the session), plus the dropped one. [] when
    every drop was needed."""
    mp = plan["_check"]["multi"]
    lay = mp.layout
    out = []
    # a week the athlete edited (G16's rested Tuesday took its quality ride and long swim) planned what the edit
    # left, not what fit
    edited = {d for o in mp.applied_overrides for d in (o.date, o.date_b, o.week_start) if d is not None}
    for w in plan["_check"]["weeks"]:
        layout = lay.layouts.get(w.start)
        if (
            layout is None
            or w.history
            or w.start <= lay.opens_after
            or w.start not in lay.searched
            or any(lay.week_of(sp, w).kind not in ("normal", "deload") for sp in lay.sports)
            or any(w.start <= d <= w.end for d in edited)
        ):
            continue
        brick, prev_hard = lay.searched[w.start]
        want = lay._counts(w, brick)
        placed = {sp: sum(1 for x in w.sessions if x.sport == sp and pm._hard_quality_of(x)) for sp in lay.sports}
        longs = set(lay._spec(w, want, brick, prev_hard, {}).long_sports or ())
        gone = sorted(longs - set(layout.long_days))
        items = [("long", sp) for sp in gone] + [
            ("quality", sp) for sp in lay.sports if len(layout.quality_days.get(sp, ())) < want.get(sp, 0)
        ]
        days = {d.isoformat() for d in w.days()}
        said = {
            x
            for x in lay.sports
            if any(pm._says_quality_gone(y, x) and days & set(y.get("dates") or []) for y in plan["warnings"])
        }
        for what, sp in items:
            # a slot left empty for a reason a warning gives (a week too small for the ride) was laid in good faith
            q = {
                x: len(layout.quality_days.get(x, ()))
                if x in said
                else min(placed[x], len(layout.quality_days.get(x, ())))
                for x in lay.sports
            }
            drop = tuple(x for x in gone if not (what == "long" and x == sp))
            if what == "quality":
                q[sp] = len(layout.quality_days.get(sp, ())) + 1
            spec = lay._spec(w, q, brick, prev_hard, {}, drop)
            # the long sessions the layout kept stay on their days (it keeps a long day before a quality session)
            # (and a day the athlete asked for, as the layout's attempt without a pin keeps it)
            spec = dataclasses.replace(
                spec,
                long_day={
                    **spec.long_day,
                    **{x: d for x, d in layout.long_days.items() if x in (spec.long_sports or ())},
                },
            )
            res = plan_tri.week_layout_candidates(spec)
            if res.layout is None and "swim" in (spec.long_sports or ()):
                res = plan_tri.week_layout_candidates(dataclasses.replace(spec, swim_share=True))
            if res.layout is not None:
                out.append(f"week {w.number}: the {what} {sp} slot fits beside what was planned")
    return out


def half_with_rides(today=TODAY):
    """A half marathon with rides (the default days: Sunday's long run, Monday and Friday rest): its base weeks'
    run kinds are strides and one threshold run."""
    snap = pm.sample_snapshot(
        today, [40, 42, 38, 44, 41, 43, 40, 45], [4.0, 4.5, 4.0, 5.0, 4.5, 5.0, 4.0, 5.0], [0] * 8
    )
    inputs = pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", plan_sports=("run", "bike"))
    return inputs, snap


class SlotUnused(unittest.TestCase):
    """5.1: a sport's layout slot its planner never fills took the day another sport's long or quality session
    needed (a half with rides: two hard run days in a base week of one threshold run, no long ride and the second
    day an easy run). The layout now gives each sport no more slots than its own kinds hold, and slot_unused
    fails a slot left empty with no word."""

    def test_a_half_with_rides_keeps_its_long_ride_beside_a_one_threshold_week(self):
        plan = build(*half_with_rides())
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("slot_unused", plan["invariants"]["checked"])
        self.assertEqual(counterfactual_slots(plan), [])
        lay = plan["_check"]["multi"].layout
        for w in weeks_of(plan, "normal"):
            start = D.fromisoformat(w["start"])
            runs_q = [
                x
                for x in w["sessions"]
                if x.get("sport", "run") == "run" and x["role"] in pe.QUALITY_ROLES and pe.hard_quality(x["role"])
            ]
            with self.subTest(week=w["week"]):
                self.assertLessEqual(len(lay.layouts[start].quality_days.get("run", ())), len(runs_q))

    def test_without_the_kinds_cap_the_counterfactual_finds_the_dropped_slot(self):
        # the layout as before the fix (every count the default 2): the long ride's drop was not needed
        with mock.patch.object(pm.build, "_run_hard_counts", lambda *a, **k: {}):
            plan = build(*half_with_rides())
        found = counterfactual_slots(plan)
        self.assertTrue(found)
        self.assertTrue(any("long bike" in x or "quality bike" in x for x in found), found)

    def test_an_empty_slot_with_no_word_fails(self):
        plan = build(*half_with_rides())
        mp, merged = plan["_check"]["multi"], plan["_check"]["weeks"]
        week = next(
            w
            for w in merged
            if w.kind == "normal" and any(x.sport == "run" and pm._hard_quality_of(x) for x in w.sessions)
        )
        week.sessions = [
            dataclasses.replace(x, role="easy") if x.sport == "run" and pm._hard_quality_of(x) else x
            for x in week.sessions
        ]
        res = pm.slot_unused(mp, merged, plan["warnings"])
        self.assertFalse(res["ok"])
        self.assertIn(f"week {week.number}: 1 of the layout's", res["detail"])

    def test_no_dropped_slot_fits_in_the_goldens(self):
        import test_plan_multi as tm

        for name in ("G13", "G14", "G15", "G16"):
            with self.subTest(plan=name):
                g = tm.GOLDEN[name]
                plan = pe.build_plan(g["inputs"], g["snapshot"], what_if_runs=False)
                self.assertEqual(counterfactual_slots(plan), [])


def day_sessions(plan, *days):
    """{date: sorted (sport, role, km or m)} of the plan's sessions on `days`."""
    out = {}
    for w in plan["weeks"]:
        for s in w["sessions"]:
            if s["date"] in days:
                out.setdefault(s["date"], []).append((s.get("sport", "run"), s["role"], s.get("km") or s.get("m")))
    return {d: sorted(v) for d, v in out.items()}


class SwapCountsOnlyItsOwnPairs(unittest.TestCase):
    """3b: a swap with no sport (every sport's sessions on both days) was refused by the run planner's adjacency
    check, which counted every pair of hard days in the week, those already there included, and every sport's hard
    day (the swims too) with no D5 groups: two easy runs beside a long swim and a quality swim could not swap,
    while the swims alone could. A triathlon's weekend pair (the long ride, then the long run) is such a pair in
    every week, so no swap with no sport of two days with a run went through."""

    def test_a_no_sport_swap_is_the_swim_swap_when_the_runs_are_alike(self):
        import test_plan_multi as tm

        g = tm.GOLDEN["G15"]
        a, b = D(2028, 7, 5), D(2028, 7, 7)  # the race week: each an easy run and a swim (technique; easy)
        plans = {}
        for sport in (None, "swim"):
            plans[sport] = pe.build_plan(
                dataclasses.replace(g["inputs"], overrides=(pe.Override(kind="swap", date=a, date_b=b, sport=sport),)),
                g["snapshot"],
                what_if_runs=False,
            )
            with self.subTest(sport=sport):
                self.assertEqual(plans[sport]["overrides"]["refused"], [])
                self.assertTrue(plans[sport]["invariants"]["ok"], plans[sport]["invariants"]["failed"])
        days = (a.isoformat(), b.isoformat())
        self.assertEqual(day_sessions(plans[None], *days), day_sessions(plans["swim"], *days))
        self.assertEqual(day_sessions(plans[None], *days)[days[1]][1][1], "technique")  # the swims swapped

    def test_a_run_plan_swap_fails_only_a_pair_it_makes(self):
        snap = pm.sample_snapshot(TODAY, [40, 42, 38, 44, 41, 43, 40, 45], [0] * 8, [0] * 8)
        inputs = pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half")
        plan = build(inputs, snap)
        weeks, ctx = plan["_check"]["weeks"], plan["_check"]["ctx"]

        def beside_hard(w, s):
            return any(x.hard_or_long and abs((x.date - s.date).days) == 1 for x in w.sessions)

        week = next(
            w
            for w in weeks
            if w.kind == "normal"
            and sum(s.role == "easy" for s in w.sessions) >= 3
            and any(s.role == "easy" and beside_hard(w, s) for s in w.sessions)
        )
        # a pair already there: an easy run beside a hard day made a threshold run
        first = next(s for s in week.sessions if s.role == "easy" and beside_hard(week, s))
        easy = [first] + [s for s in week.sessions if s.role == "easy" and s is not first]
        week.sessions[week.sessions.index(first)] = pe.make_session(
            first.key,
            first.date,
            "threshold",
            pe.Meters(0.0),
            ctx.paces,
            ctx.rules,
            pe.quality_work("threshold", week.target, ctx.rules),
        )
        other = [s for s in easy[1:] if s.date not in {first.date + dt.timedelta(days=k) for k in (-1, 1)}]
        swap = pe.Override(kind="swap", date=other[0].date, date_b=other[1].date)
        ctx.inputs = dataclasses.replace(ctx.inputs, overrides=(swap,))
        applied, refused = pe.apply_overrides(weeks, ctx)
        self.assertEqual([r["rule"] for r in refused if r["rule"] == "no_adjacent_hard"], [])


def third_hard_days(plan):
    """[(first, last)] of each run of more than 2 days in a row holding a hard or long session of any sport (the
    plan's, a brick, the race, a B race, a hard calendar session) with one of the plan's in it, that the layout
    did not say it relaxed (hard_days_relaxed)."""
    mp = plan["_check"]["multi"]
    mine = {
        s.date
        for w in plan["_check"]["weeks"]
        for s in w.sessions
        if not s.history and s.role not in ("race", "b_race") and (s.hard_or_long or s.key.endswith("-brick"))
    }
    hard = (
        mine
        | {f.date for f in mp.snap.fixed if not f.own and (f.hard or f.long)}
        | {mp.inputs.race_date}
        | {bw.race.date for bw in mp.windows}
    )
    said = {d for x in plan["warnings"] if x["id"] == "hard_days_relaxed" for d in x["dates"]}
    out, days = [], sorted(hard)
    i = 0
    while i < len(days):
        j = i
        while j + 1 < len(days) and days[j + 1] - days[j] == dt.timedelta(days=1):
            j += 1
        run = days[i : j + 1]
        if len(run) > 2 and set(run) & mine and not all(d.isoformat() in said for d in run):
            out.append((run[0].isoformat(), run[-1].isoformat()))
        i = j + 1
    return out


class HardDaysInARow(unittest.TestCase):
    """D-hard (owner's Claude-app test, 3): D5 keeps hard run and bike days apart and hard swims apart, so a land
    day and a water day could alternate: a full's Tuesday quality ride, Wednesday long swim and Thursday threshold
    run, then the weekend's long ride and long run (five hard days, three in a row). No more than 2 days in a row
    now hold a hard or long session of any sport; the weekend pair is two, so the days around it hold none. A week
    no layout fits so is laid out without the limit and a warning names the days, never no_week_layout."""

    def test_no_third_hard_day_in_a_row_in_the_goldens(self):
        import test_plan_multi as tm

        for name in ("G13", "G14", "G15", "G16"):
            with self.subTest(plan=name):
                g = tm.GOLDEN[name]
                plan = pe.build_plan(g["inputs"], g["snapshot"], what_if_runs=False)
                self.assertIn("hard_days_in_a_row", plan["invariants"]["checked"])
                self.assertEqual(third_hard_days(plan), [])
                self.assertNotIn("hard_days_relaxed", {x["id"] for x in plan["warnings"]})

    def test_the_layout_keeps_a_third_hard_day_out(self):
        mon = D(2028, 1, 3)
        fixed = (
            plan_tri.FixedSession(mon - dt.timedelta(days=1), "swim", True),  # the Sunday before
            plan_tri.FixedSession(mon, "bike", True),
        )
        spec = plan_tri.WeekSpec(
            week_start=mon,
            sports=("run", "bike", "swim"),
            quality={"swim": 1},
            long_sports=(),
            rest_days=(),
            fixed=fixed,
            max_hard_run=2,
        )
        layout = plan_tri.week_layout_candidates(spec).layout
        self.assertIsNotNone(layout)
        self.assertNotEqual(layout.quality_days["swim"], (1,))  # Tuesday: the third day in a row
        self.assertEqual(plan_tri.layout_problems(spec, layout), [])
        tuesday = dataclasses.replace(layout, quality_days={"swim": (1,)})
        self.assertIn("days -1 to 1: more than 2 hard days in a row", plan_tri.layout_problems(spec, tuesday))
        # without the limit Tuesday is the first day that fits (a swim beside two land days, D5 holds)
        free = plan_tri.week_layout_candidates(dataclasses.replace(spec, max_hard_run=0)).layout
        self.assertEqual(free.quality_days["swim"], (1,))
        # the two days before the week count too: Saturday and Sunday hard, Monday may hold none
        spec2 = dataclasses.replace(
            spec,
            fixed=(
                plan_tri.FixedSession(mon - dt.timedelta(days=2), "bike", True),
                plan_tri.FixedSession(mon - dt.timedelta(days=1), "run", True),
            ),
        )
        self.assertNotEqual(plan_tri.week_layout_candidates(spec2).layout.quality_days["swim"], (0,))

    def test_a_week_no_layout_fits_so_is_relaxed_and_said(self):
        # an olympic swimming on Monday, Saturday and Sunday with the long swim on Saturday: the weekend's long
        # ride and long run take Saturday and Sunday, so the long swim's day is Monday after them or Saturday
        # beside them, a third hard day in a row either way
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
        said = [x for x in plan["warnings"] if x["id"] == "hard_days_relaxed"]
        self.assertEqual(len(said), 1)
        self.assertIn("more than 2 days in a row hold a hard or long session", said[0]["detail"])
        self.assertTrue(said[0]["dates"])
        self.assertEqual(third_hard_days(plan), [])

    def test_an_edit_that_makes_a_third_hard_day_is_refused(self):
        import test_plan_multi as tm

        g = tm.GOLDEN["G15"]
        # week 1: Wednesday's long swim to Friday, the day before the weekend's long ride and long run
        plan = pe.build_plan(
            dataclasses.replace(
                g["inputs"],
                overrides=(pe.Override(kind="swap", date=D(2027, 12, 1), date_b=D(2027, 12, 3), sport="swim"),),
            ),
            g["snapshot"],
            what_if_runs=False,
        )
        self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], ["hard_days_in_a_row"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_the_check_finds_a_third_hard_day(self):
        import test_plan_multi as tm

        g = tm.GOLDEN["G16"]
        plan = pe.build_plan(g["inputs"], g["snapshot"], what_if_runs=False)
        mp, merged = plan["_check"]["multi"], plan["_check"]["weeks"]
        self.assertTrue(pm.hard_days_in_a_row(mp, merged)["ok"])
        # the Friday before a weekend pair made a threshold run
        week = next(
            w
            for w in merged
            if w.kind == "normal"
            and any(x.sport == "run" and x.role == "easy" and x.date.weekday() == 4 for x in w.sessions)
            and {x.date.weekday() for x in w.sessions if x.role == "long" and x.sport in ("run", "bike")} == {5, 6}
        )
        week.sessions = [
            dataclasses.replace(x, role="threshold")
            if x.sport == "run" and x.role == "easy" and x.date.weekday() == 4
            else x
            for x in week.sessions
        ]
        res = pm.hard_days_in_a_row(mp, merged)
        self.assertFalse(res["ok"])
        self.assertRegex(res["detail"], r"hard days in a row")


def _long_of(s):
    """A long session's size as the answer shows it: km, minutes or metres."""
    return (
        s.get("km") if s.get("sport", "run") == "run" else s.get("minutes") if s.get("sport") == "bike" else s.get("m")
    )


def flat_long_unsaid(plan, least=6):
    """[(sport, first week, last week)] of each run of `least` or more normal weeks in a row whose long session of
    a sport is the same, with a week no long_held warning dates (a deload, taper or B week between them neither
    breaks nor counts; a normal week without one does). A multisport plan reads each sport's own grid."""
    mp = plan["_check"].get("multi")
    sports = sorted({s.get("sport", "run") for w in plan["weeks"] for s in w["sessions"]} - {"tri"})
    said = {d for x in plan["warnings"] if x["id"] == "long_held" for d in x["dates"]}
    out = []
    for sport in sports:
        if mp is not None and sport in mp.planners:
            kinds = {w.start.isoformat(): w.kind for w in pm._planner_weeks(mp.planners[sport])}
        else:
            kinds = {w["start"]: w["kind"] for w in plan["weeks"]}
        run, cur = [], []
        for w in plan["weeks"]:
            if kinds.get(w["start"], w["kind"]) != "normal":
                continue
            longs = [_long_of(s) for s in w["sessions"] if s.get("sport", "run") == sport and s["role"] == "long"]
            v = longs[0] if longs else None
            if v is not None and cur and cur[-1][1] == v:
                cur.append((w["start"], v, w["week"]))
                continue
            if len(cur) >= least:
                run.append(cur)
            cur = [(w["start"], v, w["week"])] if v is not None else []
        if len(cur) >= least:
            run.append(cur)
        out += [(sport, r[0][2], r[-1][2]) for r in run if not all(d in said for d, _v, _n in r)]
    return out


def long_share_unsaid(plan, most=0.55):
    """[(week, share)] of the normal weeks of a triathlon whose long run is over `most` of the week's run km, with
    no warning dated in the week that names its long run."""
    if plan["inputs"].get("sport") != "tri":
        return []
    out = []
    for w in plan["weeks"]:
        if w["kind"] != "normal":
            continue
        runs = [s for s in w["sessions"] if s.get("sport", "run") == "run" and s["role"] not in ("race", "b_race")]
        longs = [s["km"] for s in runs if s["role"] == "long"]
        total = sum(s["km"] for s in runs)
        if not longs or not total or longs[0] <= most * total + 0.3:  # the cap reads the target; each run
            # placed rounds to 0.1 km
            continue
        days = {w["start"]} | {s["date"] for s in w["sessions"]}
        if not any("long run" in x["detail"] and days & set(x.get("dates") or []) for x in plan["warnings"]):
            out.append((w["week"], round(longs[0] / total, 2)))
    return out


def brick_short_unsaid(plan):
    """D-brick (2d): [the longest brick run in minutes] of a triathlon with rides and runs whose brick run never
    reaches its distance's peak (45 min for a 70.3 and a full, else 30) and that has no brick_held warning."""
    mp = plan["_check"].get("multi")
    if mp is None or mp.preset is None or not {"bike", "run"} <= set(mp.planners):
        return []
    peak = 45 if mp.preset in ("70.3", "full") else 30
    reached = max(
        (s["minutes"] for w in plan["weeks"] for s in w["sessions"] if s["key"].endswith("-brick")), default=0
    )
    if reached >= peak or any(x["id"] == "brick_held" for x in plan["warnings"]):
        return []
    return [reached]


class BricksBuild(unittest.TestCase):
    """D-brick (owner's Claude-app test, 2d): a 70.3's brick run held at 30 min for its 10 build weeks and
    reached 40 min, under the 45-minute peak, in its two peak weeks, with no word. The build now grows it every
    other week after 30 to 45, a peak week never runs less, and a plan whose brick run never reaches its peak
    says so (brick_held)."""

    def test_the_goldens_reach_the_peak_or_say_so(self):
        import test_plan_multi as tm

        for name, g in sorted(tm.GOLDEN.items()):
            with self.subTest(plan=name):
                plan = pe.build_plan(g["inputs"], g["snapshot"], what_if_runs=False)
                self.assertEqual(brick_short_unsaid(plan), [])

    def test_g15_reaches_45_in_its_build(self):
        import test_plan_multi as tm

        g = tm.GOLDEN["G15"]
        plan = pe.build_plan(g["inputs"], g["snapshot"], what_if_runs=False)
        bricks = [
            (w["phase"], s["minutes"]) for w in plan["weeks"] for s in w["sessions"] if s["key"].endswith("-brick")
        ]
        self.assertIn(("build", 45), bricks)
        self.assertEqual([m for _p, m in bricks], sorted(m for _p, m in bricks))  # never shorter again

    def test_a_short_plan_says_its_brick_is_short(self):
        import test_plan_multi as tm

        g = tm.GOLDEN["G16"]
        plan = pe.build_plan(
            dataclasses.replace(g["inputs"], race_date=g["inputs"].race_date - dt.timedelta(weeks=8)),
            g["snapshot"],
            what_if_runs=False,
        )
        bricks = [s["minutes"] for w in plan["weeks"] for s in w["sessions"] if s["key"].endswith("-brick")]
        self.assertEqual(max(bricks), 40)  # 6 build weeks with a brick, then 1 peak week
        held = [x for x in plan["warnings"] if x["id"] == "brick_held"]
        self.assertEqual(len(held), 1, plan["warnings"])
        self.assertIn("not the 45 min of a 70.3's peak", held[0]["detail"])
        self.assertEqual(brick_short_unsaid(plan), [])


def tri_with_a_long_history(dist="70.3", race=None):
    """A fictional triathlete whose longest recent run (26.5 km) is well over a 70.3's 21.1 km leg, with 28-35 km
    run weeks."""
    snap = pm.sample_snapshot(TODAY, [30, 32, 28, 34, 31, 33, 30, 35], [5.0] * 8, [5000] * 8)
    snap = dataclasses.replace(snap, longest_run_8w_m=26500.0)
    return pe.PlanInputs(race_date=race or D(2028, 5, 21), sport="tri", race_distance=dist, tri_preset=dist), snap


class LongSessionsBuild(unittest.TestCase):
    """D-long (owner's Claude-app test, 2a and 2c): a 70.3 triathlete whose longest recent run was over the race's
    run leg ran that long run, 24 km (the half's cap), in every normal week of the plan, at up to 0.76 of the
    week's run km, with no word. A triathlon's long run now steps from the lower of that floor and 0.55 x the
    week toward what the race needs (the leg, at least its distance's smallest long run, at most the long-run
    caps) and is never over 0.55 of its week; a long session of any plan unchanged for 6 or more normal weeks has
    the warning long_held, naming what holds it."""

    def test_a_triathlon_long_run_builds_to_what_the_race_needs(self):
        inputs, snap = tri_with_a_long_history()
        plan = build(inputs, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        longs = [
            [s["km"] for s in w["sessions"] if s.get("sport") is None and s["role"] == "long"]
            for w in weeks_of(plan, "normal")
        ]
        longs = [x[0] for x in longs if x]
        self.assertLess(longs[0], longs[-2] - 2.0)  # it builds
        self.assertLessEqual(max(longs), 21.1)  # the half's 21.1 km leg, not the 26.5 km floor
        self.assertEqual(long_share_unsaid(plan), [])
        self.assertEqual(flat_long_unsaid(plan), [])
        self.assertFalse([x for x in plan["warnings"] if x["id"] == "long_held" and "long run" in x["detail"]])

    def test_a_full_builds_too(self):
        inputs, snap = tri_with_a_long_history("full", D(2028, 7, 9))
        plan = build(inputs, snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        longs = [
            x
            for w in weeks_of(plan, "normal")
            for x in [s["km"] for s in w["sessions"] if s.get("sport") is None and s["role"] == "long"]
        ]
        self.assertLess(longs[0], max(longs) - 2.0)
        self.assertEqual(long_share_unsaid(plan), [])

    def test_every_flat_long_session_is_said_in_the_goldens(self):
        import test_plan_bike as tb
        import test_plan_engine as te
        import test_plan_multi as tm
        import test_plan_swim as ts

        for golden in (te.GOLDEN, tb.GOLDEN, ts.GOLDEN, tm.GOLDEN):
            for name, g in sorted(golden.items()):
                with self.subTest(plan=name):
                    plan = pe.build_plan(g["inputs"], g["snapshot"], what_if_runs=False)
                    self.assertEqual(flat_long_unsaid(plan), [])
                    self.assertEqual(long_share_unsaid(plan), [])

    def test_long_held_names_what_holds_it(self):
        import test_plan_engine as te
        import test_plan_multi as tm

        plan = pe.build_plan(te.GOLDEN["G7"]["inputs"], te.GOLDEN["G7"]["snapshot"], what_if_runs=False)
        held = [x for x in plan["warnings"] if x["id"] == "long_held"]
        self.assertEqual(len(held), 1)
        self.assertIn("the long run's 1:45 cap at the long-run pace", held[0]["detail"])
        plan = pe.build_plan(tm.GOLDEN["G15"]["inputs"], tm.GOLDEN["G15"]["snapshot"], what_if_runs=False)
        details = " ".join(x["detail"] for x in plan["warnings"] if x["id"] == "long_held")
        self.assertIn("the long ride holds at", details)
        self.assertIn("your longest ride of the last 8 weeks", details)

    def test_the_check_finds_a_flat_long_run_with_no_word(self):
        import test_plan_engine as te

        plan = pe.build_plan(te.GOLDEN["G7"]["inputs"], te.GOLDEN["G7"]["snapshot"], what_if_runs=False)
        plan["warnings"] = [x for x in plan["warnings"] if x["id"] != "long_held"]
        self.assertEqual(flat_long_unsaid(plan), [("run", 1, 7)])


def run_longs(plan):
    """{week: [km of its long runs]} of a plan's weeks after week 0."""
    return {
        w["week"]: [s["km"] for s in w["sessions"] if s.get("sport", "run") == "run" and s["role"] == "long"]
        for w in plan["weeks"]
        if w["kind"] != "week0"
    }


def placed_quality(plan):
    """{(sport, week): the quality sessions placed} of the plan's normal weeks (hard and not long, no race)."""
    out = {}
    for w in plan["weeks"]:
        if w["kind"] == "normal":
            for s in w["sessions"]:
                if s.get("hard_or_long") and s["role"] not in ("long", "race", "b_race"):
                    key = (s.get("sport", "run"), w["week"])
                    out[key] = out.get(key, 0) + 1
    return out


class Parity(unittest.TestCase):
    """Parity checks (owner's Claude-app test, process gaps): the same athlete and race give the same answer
    however the request is put. The week-1 load cap beside swims or rides is StridesRunCut's."""

    def test_a_run_race_beside_rides_or_swims_keeps_the_runs_only_long_runs(self):
        # D-long changes a triathlon's long run, never a run race's: the rides or swims beside it take no km
        for dist, race in (("10k", D(2028, 3, 12)), ("half", D(2028, 4, 9))):
            for run_km, longest in ((25, None), (55, 26000.0)):
                snap = pm.sample_snapshot(TODAY, [run_km] * 8, [3.0] * 8, [3000] * 8)
                snap = dataclasses.replace(snap, longest_run_8w_m=longest)
                alone = run_longs(
                    build(
                        pe.PlanInputs(race_date=race, race_distance=dist, run_days=(1, 3, 5, 6), rest_days=(0,)), snap
                    )
                )
                for sports in (("run", "bike"), ("run", "swim")):
                    with self.subTest(dist=dist, run_km=run_km, sports=sports):
                        self.assertEqual(
                            run_longs(
                                build(
                                    pe.PlanInputs(
                                        race_date=race,
                                        race_distance=dist,
                                        plan_sports=sports,
                                        run_days=(1, 3, 5, 6),
                                        rest_days=(0,),
                                    ),
                                    snap,
                                )
                            ),
                            alone,
                        )

    def test_a_no_sport_swap_goes_through_when_the_swaps_of_each_sport_do(self):
        # 3b: a swap with no sport moves every sport's sessions at once; whenever the swap of each sport, one
        # after the other, goes through, so does it, to the same days (the reverse need not hold: one sport
        # moved first can leave a day 3 sessions or 2 hard ones for a moment, max_sessions_per_day)
        import test_plan_multi as tm

        tried = 0
        for name, week in (("G14", 4), ("G14", 5), ("G16", 4)):
            g = tm.GOLDEN[name]
            base = build(g["inputs"], g["snapshot"])
            sports = sorted({s.get("sport", "run") for w in base["weeks"] for s in w["sessions"]} - {"tri"})
            start = D.fromisoformat(next(w["start"] for w in base["weeks"] if w["week"] == week))
            for i, j in itertools.combinations(range(7), 2):
                a, b = start + dt.timedelta(days=i), start + dt.timedelta(days=j)

                def swapped(*sports_, a=a, b=b, g=g):
                    return build(
                        dataclasses.replace(
                            g["inputs"],
                            overrides=tuple(g["inputs"].overrides)
                            + tuple(pe.Override(kind="swap", date=a, date_b=b, sport=x) for x in sports_),
                        ),
                        g["snapshot"],
                    )

                per = swapped(*sports)
                if [r for r in per["overrides"]["refused"] if r["rule"] != "nothing_to_swap"]:
                    continue
                tried += 1
                none = swapped(None)
                days = (a.isoformat(), b.isoformat())
                with self.subTest(plan=name, days=days):
                    self.assertEqual(
                        [r["rule"] for r in none["overrides"]["refused"] if r["rule"] != "nothing_to_swap"], []
                    )
                    self.assertTrue(none["invariants"]["ok"], none["invariants"]["failed"])
                    self.assertEqual(day_sessions(none, *days), day_sessions(per, *days))
        self.assertGreater(tried, 20)

    def test_the_stored_inputs_build_the_plan_and_the_counts_it_resolved(self):
        # 7: a 70.3 stores quality_per_week 2 and plans one quality run a week (the preset's count, as the
        # athlete did not give it): what is stored rebuilds the same plan and resolves the same counts, and no
        # normal week places more quality sessions of a sport than its resolved count
        import plan_review as pr
        import test_plan_multi as tm

        for name, g in sorted(tm.GOLDEN.items()):
            with self.subTest(plan=name):
                plan = build(g["inputs"], g["snapshot"])
                stored = pr.inputs_from_echo(json.loads(json.dumps(plan["inputs"])))
                preset = plan["_check"]["multi"].preset
                quality = pm.resolved_quality(g["inputs"], preset)
                self.assertEqual(pm.resolved_quality(stored, preset), quality)
                self.assertEqual(build(stored, g["snapshot"])["content_hash"], plan["content_hash"])
                over = {k: n for k, n in placed_quality(plan).items() if n > quality.get(k[0], 0)}
                self.assertEqual(over, {})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
