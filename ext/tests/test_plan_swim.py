"""plan_swim (plan rules v4, step C): the swim goldens G11 and G12 (ext/tests/fixtures/plan/), the threshold estimate,
the pool, the sessions, the swim invariants, a rebuilt swim plan, the swim DTO against spike S1's shape and the tool
inputs. Standard library only.

After a deliberate rule change, rewrite the goldens with
`cd ext && PLAN_GOLDEN_WRITE=1 python -m unittest discover -s tests -t tests -p test_plan_swim.py` and review the diff
(the run goldens are test_plan_engine's).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import unittest

import plan_dto
import plan_engine as pe
import plan_multi as pm
import plan_swim
import plan_tools as pt
import status_common as sc

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN_DIR = os.path.join(HERE, "fixtures", "plan")
DTO_DIR = os.path.join(HERE, "fixtures", "dto")
D = dt.date
TODAY = D(2027, 11, 24)


def swim_snapshot(today, weeks, pool_m=25.0, pace_s=115.0, open_water=False, gap=0.03, lpm=0.9):
    """Recorded swims for the full weeks before today's (each week: metres on Tue, Thu and Sun; 0: none) at pace_s
    per 100 m of moving time in a pool of pool_m (open_water: every swim in open water), the activity list's
    loads (lpm per minute, gap None: no training load) and Garmin's acute/chronic on the check days (the model's
    ratio raised by gap x chronic). Fictional test data."""
    swims, acts = [], []
    first = pe.monday(today) - dt.timedelta(days=7 * len(weeks))
    for i, week in enumerate(weeks):
        start = first + dt.timedelta(days=7 * i)
        for off, m in zip((1, 3, 6), week):
            if not m:
                continue
            day = start + dt.timedelta(days=off)
            pool = not open_water
            secs = m / 100.0 * pace_s
            swims.append(pe.SwimActivity(day, float(m), secs, pool, pool_m if pool else None))
            if gap is not None:
                acts.append(
                    pe.ActivityLoad(
                        day, "swim", pe.Seconds(secs * 1.15), round(secs * 1.15 / 60 * lpm, 1), pe.Meters(float(m))
                    )
                )
    garmin = []
    if gap is not None:
        daily = {}
        for a in acts:
            daily[a.date] = daily.get(a.date, 0.0) + a.load
        for back in pe.RULES["acwr"]["check_days_ago"]:
            day = today - dt.timedelta(days=int(back))
            acute = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(7))
            chronic = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(28)) / 4
            if chronic > 0:
                garmin.append(pe.GarminLoad(day, round(acute + gap * chronic, 1), round(chronic, 1)))
    return pe.Snapshot(today=today, swims=tuple(swims), activity_load=tuple(acts), garmin_load=tuple(garmin))


G11_WEEKS = [
    (2200, 2500, 2800),
    (2000, 2600, 3000),
    (2400, 2400, 2800),
    (2200, 2800, 3000),
    (2000, 2500, 2600),
    (2400, 2600, 3200),
    (2200, 2700, 3000),
    (2400, 2800, 3200),
]
G12_WEEKS = [
    (1400, 1500, 1600),
    (1200, 1600, 1500),
    (1500, 1400, 1700),
    (1300, 1600, 1600),
    (1400, 1500, 1500),
    (1600, 1500, 1700),
    (1300, 1700, 1600),
    (1500, 1600, 1800),
]


def swim_inputs(race, distance_m, **kw):
    return pe.PlanInputs(race_date=race, race_distance="custom", distance_m=distance_m, sport="swim", **kw)


GOLDEN = {
    "G11": {
        "note": (
            "A 3.8 km swim (the full-distance triathlon's swim, as an A race on its own) in 16 weeks from about 8 km "
            "a week (three pool swims, longest 3.2 km) in a 25 m pool: the threshold pace estimated from the "
            "recent pool swims (1:52/100 m), technique and threshold in base, threshold and intervals in build "
            "and peak, long swims held at 4.1 km (the race x 1.1), the volume held at the peak ceiling, a "
            "two-week taper. Fictional sample numbers; the load model tracks Garmin, so the ratio is enforced."
        ),
        "inputs": swim_inputs(D(2028, 3, 19), 3800.0, goal_time_s=3600 + 15 * 60),
        "snapshot": swim_snapshot(TODAY, G11_WEEKS),
    },
    "G12": {
        "note": (
            "A 1.5 km swim in 11 weeks from about 4.5 km a week, trained in a 25 yd pool (sets in yards, steps "
            "in metres: multiples of 22.86 m), recent swims all in open water, so no threshold pace (swim_threshold "
            "missing: sessions carry distance, structure and RPE only); one quality swim a week, swim days "
            "mon/wed/fri/sun; no recorded training load, so the planned ratio is only reported. Fictional "
            "sample numbers."
        ),
        "inputs": swim_inputs(
            D(2028, 2, 6),
            1500.0,
            swim_days=(0, 2, 4, 6),
            rest_days=(1, 5),
            run_days=(0, 2, 3, 4, 6),
            swim_quality=1,
            pool_length_m=22.86,
        ),
        "snapshot": swim_snapshot(TODAY, G12_WEEKS, pool_m=22.86, pace_s=128.0, open_water=True, gap=None),
    },
}


def golden_path(name):
    return os.path.join(GOLDEN_DIR, f"{name.lower()}.json")


def build(name):
    case = GOLDEN[name]
    return pe.build_plan(case["inputs"], case["snapshot"])


def _write_golden():
    os.makedirs(GOLDEN_DIR, exist_ok=True)
    for name, case in GOLDEN.items():
        doc = {"name": name, "note": case["note"], "plan": pe.plan_answer(build(name))}
        with open(golden_path(name), "w", encoding="ascii") as fh:
            json.dump(doc, fh, indent=1, sort_keys=True, ensure_ascii=True)
            fh.write("\n")


def setUpModule():  # unittest's name
    """PLAN_GOLDEN_WRITE=1 rewrites this module's own goldens before its tests run. unittest calls this only
    when this module's tests run: a module that only imports this one (for GOLDEN or a helper) writes nothing
    here. Until 1.2.1 the goldens were written at import, so any test run that imported this module rewrote
    them too."""
    if os.environ.get("PLAN_GOLDEN_WRITE") == "1":  # pragma: no cover - a maintainer step
        _write_golden()


def swims(plan):
    return [s for w in plan["weeks"] for s in w["sessions"] if s.get("sport") == "swim" and s["role"] != "race"]


def leaves(steps, times=1):
    for st in steps:
        if st["type"] == "repeat":
            yield from leaves(st["steps"], times * st["times"])
        else:
            yield st, times


class SwimGoldens(unittest.TestCase):
    def test_each_golden_plan_is_rebuilt_byte_for_byte(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                with open(golden_path(name), encoding="ascii") as fh:
                    stored = json.load(fh)
                plan = pe.plan_answer(build(name))
                self.assertEqual(stored["plan"]["content_hash"], plan["content_hash"])
                self.assertEqual(stored["plan"], json.loads(json.dumps(plan)))

    def test_every_golden_plan_passes_every_invariant(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                plan = build(name)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertIn("no_adjacent_hard", plan["invariants"]["checked"])
                self.assertIn("one_session_per_sport_per_day", plan["invariants"]["checked"])

    def test_g11_shape(self):
        plan = pe.plan_answer(build("G11"))
        self.assertEqual(plan["race"]["sport"], "swim")
        self.assertEqual(plan["inputs"]["sport"], "swim")
        self.assertEqual(plan["start"]["swim_threshold_source"], "estimate")
        self.assertEqual(plan["start"]["pool"], {"length": 25.0, "unit": "m"})
        self.assertIn("swim_threshold_estimated", [a["id"] for a in plan["assumptions"]])
        self.assertTrue(plan["acwr"]["enforced"])
        longs = [s for s in swims(plan) if s["role"] == "long"]
        self.assertTrue(longs)
        self.assertLessEqual(max(s["m"] for s in longs), 4180)
        race = D(2028, 3, 19)
        peak = max(s["m"] for s in longs)
        self.assertTrue(all((race - D.fromisoformat(s["date"])).days >= 14 for s in longs if s["m"] == peak))
        roles = {s["role"] for s in swims(plan)}
        self.assertEqual(roles, {"easy", "technique", "threshold", "intervals", "long"})
        for s in swims(plan):
            work = [(st, t) for st, t in leaves(s["steps"]) if st["type"] == "interval" and st.get("speed_mps")]
            if s["role"] == "threshold":
                reps = next(st for st in s["steps"] if st["type"] == "repeat")
                self.assertTrue(8 <= reps["times"] <= 15)
                self.assertEqual(reps["steps"][0]["distance_m"], 100)
                self.assertIn(reps["steps"][1]["time_s"], (10, 15))
                self.assertTrue(work and s["pace_100m"])
                self.assertTrue(s["hard_or_long"])
            elif s["role"] == "intervals":
                reps = next(st for st in s["steps"] if st["type"] == "repeat")
                self.assertTrue(8 <= reps["times"] <= 12)
                self.assertIn(reps["steps"][0]["distance_m"], (50, 100))
            else:
                self.assertEqual(work, [])  # easy, technique and long carry no pace target
                self.assertEqual(s["hard_or_long"], s["role"] == "long")
            self.assertEqual(s["pool"], {"length": 25.0, "unit": "m"})
            self.assertIn("rpe", s)
        weeks = [w for w in plan["weeks"] if w["kind"] != "week0"]
        self.assertEqual([w["phase"] for w in weeks][-2:], ["taper", "race"])
        self.assertEqual(plan["summary"]["peak_m"], max(w["sports"]["swim"]["planned"] for w in weeks))

    def test_g12_shape_yards_and_no_threshold(self):
        plan = pe.plan_answer(build("G12"))
        self.assertIn("swim_threshold", plan["missing"])
        self.assertIsNone(plan["start"]["swim_threshold"])
        self.assertEqual(plan["start"]["pool"], {"length": 25.0, "unit": "yd"})
        self.assertFalse(plan["acwr"]["enforced"])
        for s in swims(plan):
            self.assertIsNone(s["pace_100m"])
            self.assertIn(s["rpe"], ("3-4", "4-5", "7", "8"))
            for st, _t in leaves(s["steps"]):
                self.assertNotIn("speed_mps", st)
                if "distance_m" in st:
                    self.assertAlmostEqual(st["distance_m"] / 22.86, round(st["distance_m"] / 22.86), places=6)
                    self.assertEqual(st["distance_yd"] % 25, 0)
            self.assertIn(" yd ", s["structure"] + " ")
            self.assertNotIn(" m ", s["structure"] + " ")
        quality = [s for s in swims(plan) if s["role"] in ("threshold", "intervals")]
        self.assertTrue(quality)
        days = {D.fromisoformat(s["date"]).weekday() for s in swims(plan)}
        self.assertLessEqual(days, {0, 2, 4, 6})


class Threshold(unittest.TestCase):
    def swim(self, days_ago, meters, pace, pool=True):
        return pe.SwimActivity(
            TODAY - dt.timedelta(days=days_ago), meters, meters / 100 * pace, pool, 25.0 if pool else None
        )

    def test_median_of_the_three_fastest_pool_swims_times_097(self):
        swims_ = [
            self.swim(3, 1500, 120),
            self.swim(5, 2000, 110),
            self.swim(9, 1000, 100),
            self.swim(12, 900, 130),
            self.swim(14, 3000, 105),
            self.swim(20, 500, 80),
            self.swim(22, 2000, 70, pool=False),
            self.swim(70, 2000, 90),
        ]
        pace, used = plan_swim.estimate_threshold(swims_, TODAY)
        # pool swims of 800 m or more in 8 weeks: 120, 110, 100, 130, 105; fastest three 100, 105, 110 -> 105 x 0.97
        self.assertEqual((pace, used), (round(105 * 0.97), 5))

    def test_fewer_than_two_pool_swims_give_none(self):
        self.assertEqual(plan_swim.estimate_threshold([self.swim(3, 1500, 120)], TODAY), (None, 1))
        self.assertEqual(plan_swim.estimate_threshold([self.swim(3, 1500, 120, pool=False)] * 4, TODAY), (None, 0))

    def test_the_input_overrides_the_estimate(self):
        inputs = dataclasses.replace(GOLDEN["G11"]["inputs"], swim_threshold_s=100.0)
        plan = pe.plan_answer(pe.build_plan(inputs, GOLDEN["G11"]["snapshot"], what_if_runs=False))
        self.assertEqual((plan["start"]["swim_threshold"], plan["start"]["swim_threshold_source"]), ("1:40", "input"))
        self.assertNotIn("swim_threshold_estimated", [a["id"] for a in plan["assumptions"]])
        t = next(s for s in swims(plan) if s["role"] == "threshold")
        self.assertEqual(t["pace_100m"], "1:38-1:42")

    def test_common_pool(self):
        s = [
            pe.SwimActivity(TODAY, 1000, 1200, True, 22.9),
            pe.SwimActivity(TODAY, 1000, 1200, True, 22.86),
            pe.SwimActivity(TODAY, 1000, 1200, True, 50.0),
            pe.SwimActivity(TODAY, 1000, 1200, False, None),
        ]
        self.assertEqual(plan_swim.common_pool(s), 22.86)
        self.assertIsNone(plan_swim.common_pool(s[3:]))


class Rules(unittest.TestCase):
    def plan(self, inputs=None, snap=None, **kw):
        inputs = inputs or dataclasses.replace(GOLDEN["G11"]["inputs"], **kw)
        return pe.build_plan(inputs, snap or GOLDEN["G11"]["snapshot"], what_if_runs=False)

    def assert_ok(self, plan):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_a_new_swimmer_starts_at_2000_m_and_grows_500_a_week(self):
        snap = swim_snapshot(TODAY, [(500, 0, 0)] * 8)
        plan = self.plan(snap=snap)
        self.assert_ok(plan)
        self.assertIn("sport_new", [w["id"] for w in plan["warnings"]])
        normal = [w["sports"]["swim"]["target"] for w in plan["weeks"] if w["kind"] == "normal"]
        self.assertEqual(normal[:3], [2500, 3000, 3500])

    def test_the_all_sport_rate_when_no_swim_has_a_load(self):
        snap = GOLDEN["G11"]["snapshot"]
        acts = tuple(dataclasses.replace(a, sport="run") for a in snap.activity_load)
        plan = self.plan(snap=dataclasses.replace(snap, activity_load=acts))
        self.assert_ok(plan)
        self.assertIn("load_rate_fallback", [w["id"] for w in plan["warnings"]])

    def test_hard_swims_space_only_against_swims(self):
        # D5: a fixed hard run on the day before a planned threshold swim does not move it; a fixed hard swim does
        base = pe.plan_answer(self.plan())
        t = next(s for s in swims(base) if s["role"] == "threshold" and s["date"] > "2028-01-01")
        day = D.fromisoformat(t["date"])
        snap = GOLDEN["G11"]["snapshot"]
        run = dataclasses.replace(snap, fixed=(pe.FixedSession(day - dt.timedelta(days=1), "run", True, False, 60.0),))
        plan = pe.plan_answer(self.plan(snap=run))
        self.assertIn(t["date"], [s["date"] for s in swims(plan) if s["role"] == "threshold"])
        swim = dataclasses.replace(
            snap, fixed=(pe.FixedSession(day - dt.timedelta(days=1), "swim", True, False, 60.0),)
        )
        p2 = self.plan(snap=swim)
        self.assert_ok(p2)
        self.assertNotIn(t["date"], [s["date"] for s in swims(pe.plan_answer(p2)) if s["hard_or_long"]])

    def test_blocked_dates_and_b_race(self):
        plan = self.plan(
            blocked_dates=(D(2027, 12, 14), D(2027, 12, 16)), b_races=(pe.BRace(D(2028, 2, 6), "tri_half"),)
        )
        self.assert_ok(plan)
        ans = pe.plan_answer(plan)
        dates = {s["date"] for s in swims(ans)}
        self.assertFalse({"2027-12-14", "2027-12-16", "2028-02-06"} & dates)
        window = {d.isoformat() for w in plan["_check"]["ctx"].windows for d in w.days()}
        self.assertTrue(all(s["role"] in ("easy", "technique") for s in swims(ans) if s["date"] in window))
        self.assertIn(
            "2028-02-06-b".replace("-b", ""),
            [s["date"] for w in ans["weeks"] for s in w["sessions"] if s["role"] == "b_race"],
        )

    def test_a_quality_swim_left_alone_by_a_blocked_day_keeps_the_easy_share(self):
        # Hypothesis found it: a 400 m race, swims Monday and Saturday, one quality swim a week; the taper week's
        # Saturday is blocked, so its threshold swim (800 m of work in 2300 m) would be the week's only swim, 65%
        # easy. It becomes a technique swim instead (warning swim_quality_downgraded). The longest recent swim is
        # 3000 m, so the easy-swim cap (easy_cap_m) leaves the weeks' two 3000 m swims as they were.
        swims_done = tuple(
            pe.SwimActivity(D(2026, 9, 29) + dt.timedelta(days=7 * k + d), m, m * 0.8, True, 25.0)
            for k in range(8)
            for d, m in ((0, 1500.0), (2, 1500.0), (5, 3000.0))
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(),
            week_runs=(),
            longest_run_8w_m=None,
            lt_speed_mps=None,
            vo2max=None,
            prediction_s=(),
            acwr=None,
            swims=swims_done,
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 1, 25),
            sport="swim",
            race_distance="custom",
            distance_m=400.0,
            run_days=(0, 5),
            rest_days=(1, 2, 3, 4, 6),
            swim_days=(0, 5),
            long_swim_day=0,
            swim_quality=1,
            max_long_swim_m=1500.0,
            blocked_dates=(D(2027, 1, 23),),
        )
        plan = self.plan(inputs=inputs, snap=snap)
        self.assert_ok(plan)
        week = next(w for w in pe.plan_answer(plan)["weeks"] if w["start"] == "2027-01-18")
        self.assertEqual([(s["date"], s["role"]) for s in week["sessions"]], [("2027-01-18", "technique")])
        warned = [x for x in plan["warnings"] if x["id"] == "swim_quality_downgraded"]
        self.assertEqual([x["dates"] for x in warned], [["2027-01-18"]])
        self.assertIn("threshold work would be over 30%", warned[0]["detail"])

    def test_no_swim_longer_than_the_long_swim_cap_or_the_longest_recent_swim(self):
        """Review 1.2.0 F2: with few swim days the rest of the week's metres went into one easy swim (4400 m beside a
        1600 m long swim, longer than any recent swim) on the day of the long run. Swims now stop at easy_cap_m (the
        long-swim cap or the longest recent swim, at least 1500 m); the rest is not placed (volume_capped)."""
        import plan_multi as pm

        snap = pm.sample_snapshot(D(2026, 11, 25), [35, 38, 36, 40, 37, 39, 38, 40], [6] * 8, [6000] * 8)
        for preset in ("olympic", "70.3"):
            with self.subTest(preset=preset):
                inputs = pe.PlanInputs(
                    race_date=D(2027, 6, 27),
                    sport="tri",
                    race_distance=preset,
                    tri_preset=preset,
                    rest_days=(1,),
                    run_days=(0, 2, 3, 4, 5, 6),
                )
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assert_ok(plan)
                swims = [s for w in pe.plan_answer(plan)["weeks"] for s in w["sessions"] if s.get("sport") == "swim"]
                longest = max(s["m"] for s in swims if s["role"] == "long")
                others = [s for s in swims if s["role"] not in ("long", "race", "b_race")]
                self.assertLessEqual(max(s["m"] for s in others), max(longest, 3000.0))  # recent swims: 3000 m
                self.assertIn("volume_capped", {x["id"] for x in plan["warnings"]})
        # A first-timer (no swim history) in a sprint: no swim over 1500 m in any week (a deload had one of 2300 m).
        snap = pm.sample_snapshot(D(2026, 11, 25), [25] * 8, [3] * 8, [0] * 8)
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2027, 6, 27),
                sport="tri",
                race_distance="sprint",
                tri_preset="sprint",
                rest_days=(1,),
                run_days=(0, 2, 3, 4, 5, 6),
            ),
            snap,
            what_if_runs=False,
        )
        self.assert_ok(plan)
        swims = [
            s
            for w in pe.plan_answer(plan)["weeks"]
            for s in w["sessions"]
            if s.get("sport") == "swim" and s["role"] not in ("race", "b_race")
        ]
        self.assertLessEqual(max(s["m"] for s in swims), 1500)

    def test_a_short_triathlon_plan_without_swim_history_holds_peak_long_timing(self):
        """Review 1.2.0 F7: a 70.3 seven weeks out, no recorded swims: the long swim laid on a Tuesday 17 days out
        is the peak, and the next 1500 m long swim, 10 days out, failed swim.peak_long_timing (no token): the planner
        judged lateness on the preferred Sunday. It now judges it on the layout's day (planned_long_day)."""
        import plan_multi as pm

        snap = pm.sample_snapshot(D(2026, 11, 25), [25] * 8, [3] * 8, [0] * 8)
        for preset in ("olympic", "70.3", "full"):
            with self.subTest(preset=preset):
                inputs = pe.PlanInputs(race_date=D(2027, 1, 15), sport="tri", race_distance=preset, tri_preset=preset)
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assert_ok(plan)  # swim.peak_long_timing among them

    def test_a_long_swim_moved_off_its_day_is_judged_late_on_the_day_it_is_swum(self):
        """Found at 10x Hypothesis examples (an olympic triathlon, swims Mon/Tue, a B race; 1.2.0's rc): the planner
        judged a long swim's lateness on one day and fill_week swam it on another, so the planned peak and the
        invariant's differed and swim.peak_long_timing failed. The layout case was fixed with F7; a swim plan's long
        swim moved by a blocked day still failed both ways: judged late on Wednesday 13 days out but swum Tuesday 14
        days out (the peak, then a second 1500 m long swim 6 days out), and judged on time on Monday 14 days out
        but swum Tuesday 13 days out at 1600 m. planned_long_day now gives fill_week's own day (free_long_day)."""
        import plan_multi as pm

        snap = pm.sample_snapshot(D(2027, 11, 24), [0] * 8, [0] * 8, [0] * 8, loads=False)
        for race, long_day, blocked in ((D(2028, 1, 18), 6, D(2028, 1, 5)), (D(2028, 1, 24), 0, D(2028, 1, 10))):
            with self.subTest(race=race):
                inputs = pe.PlanInputs(
                    race_date=race,
                    sport="swim",
                    race_distance="custom",
                    distance_m=1500.0,
                    swim_days=(0, 1, 2),
                    rest_days=(),
                    run_days=tuple(range(7)),
                    long_swim_day=long_day,
                    blocked_dates=(blocked,),
                )
                self.assert_ok(pe.build_plan(inputs, snap, what_if_runs=False))
        tri = pe.PlanInputs(
            race_date=D(2028, 1, 17),
            sport="tri",
            race_distance="olympic",
            tri_preset="olympic",
            run_days=tuple(range(7)),
            rest_days=(),
            swim_days=(0, 1),
            b_races=(pe.BRace(D(2027, 12, 2), "tri_sprint"),),
        )
        self.assert_ok(pe.build_plan(tri, snap, what_if_runs=False))  # the Hypothesis example

    def test_the_easy_swim_cap(self):
        ctx = pe.build_plan(GOLDEN["G11"]["inputs"], GOLDEN["G11"]["snapshot"], what_if_runs=False)["_check"]["ctx"]
        cap = plan_swim.long_cap_m(ctx)
        self.assertEqual(plan_swim.easy_cap_m(ctx), max(cap, 1500.0))
        self.assertEqual(plan_swim.easy_cap_m(ctx, cap + 700.0), cap + 700.0)

    def test_every_mutated_invariant_fails(self):
        plan = self.plan()
        weeks = plan["_check"]["weeks"]
        w = next(x for x in weeks if x.kind == "normal" and any(s.role == "threshold" for s in x.sessions))
        t = next(s for s in w.sessions if s.role == "threshold")
        nxt = t.date + dt.timedelta(days=1)
        moved = dataclasses.replace(next(s for s in w.sessions if s.role == "long"), date=nxt, key=t.key + "x")
        w.sessions.append(moved)
        failed = {i["id"] for i in pe.check_invariants(plan) if not i["ok"]}
        self.assertTrue({"no_adjacent_hard", "long_step"} <= failed or "no_adjacent_hard" in failed, failed)
        w.sessions.remove(moved)
        w.sessions.append(dataclasses.replace(t, key=t.key))
        failed = {i["id"] for i in pe.check_invariants(plan) if not i["ok"]}
        self.assertIn("one_session_per_sport_per_day", failed)

    def test_inputs_are_checked(self):
        base = GOLDEN["G11"]["inputs"]
        for kw in (
            {"distance_m": 300.0},
            {"distance_m": 12000.0},
            {"swim_days": (0,), "rest_days": (0,)},
            {"swim_quality": 3},
            {"max_long_swim_m": 5000.0},
            {"swim_threshold_s": 30.0},
            {"pool_length_m": 33.0},
            {"goal_time_s": 60},
            {"easy_band_slowdown": 0.05},
        ):
            with self.subTest(kw=kw):
                with self.assertRaises(pe.PlanError):
                    pe.check_inputs(dataclasses.replace(base, **kw))
        with self.assertRaises(pe.PlanError):
            pe.check_inputs(dataclasses.replace(base, sport="rowing"))

    def test_overrides_apply_to_swim_plans(self):
        # v4 (step E): the move and reduce edits work on a swim plan; an edit for another sport is refused
        plan = self.plan(
            overrides=(
                pe.Override("rest", date=D(2027, 12, 14)),
                pe.Override("rest", date=D(2027, 12, 16), sport="run"),
            )
        )
        self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], ["not_for_sport"])
        self.assertEqual([a["date"] for a in plan["overrides"]["applied"]], ["2027-12-14"])
        self.assertFalse([s for w in plan["weeks"] for s in w["sessions"] if s["date"] == "2027-12-14"])
        self.assert_ok(plan)

    def test_assess(self):
        a = pe.assess(GOLDEN["G11"]["inputs"], GOLDEN["G11"]["snapshot"])
        self.assertEqual(a["kind"], "plan_assessment")
        self.assertEqual(a["avg_m_4w"], 7900)
        self.assertEqual(a["swim_threshold_source"], "estimate")
        plan = pe.plan_answer(build("G11"))
        self.assertEqual(a["projected_peak_m"], plan["summary"]["peak_m"])
        self.assertEqual(a["feasibility"]["verdict"], plan["feasibility"]["verdict"])
        late = dataclasses.replace(GOLDEN["G11"]["inputs"], race_date=TODAY + dt.timedelta(days=2))
        self.assertTrue(any(m.startswith("plan: ") for m in pe.assess(late, GOLDEN["G11"]["snapshot"])["missing"]))

    def test_a_rebuilt_swim_plan_keeps_its_past(self):
        later = TODAY + dt.timedelta(days=17)  # a Friday in week 2
        # (no Garmin load on the check days: the fictional history ends before the first build, so the ratio cap
        # would cut the rebuilt weeks for a missing history, not for the rule tested here)
        snap = dataclasses.replace(GOLDEN["G11"]["snapshot"], today=later, garmin_load=())
        first = pe.build_plan(GOLDEN["G11"]["inputs"], dataclasses.replace(snap, today=TODAY), what_if_runs=False)
        body = pe.plan_answer(first)
        body["basis"] = pe.plan_basis(first)
        again = pt.build_rebuilt(GOLDEN["G11"]["inputs"], snap, body)
        self.assertTrue(again["invariants"]["ok"], again["invariants"]["failed"])
        ans = pe.plan_answer(again)
        old = {w["start"]: w for w in body["weeks"]}
        new = {w["start"]: w for w in ans["weeks"]}
        self.assertEqual(new["2027-11-29"], old["2027-11-29"])  # week 1 ended: kept as stored
        kept = [s for s in old["2027-12-06"]["sessions"] if s["date"] <= later.isoformat()]
        self.assertEqual([s for s in new["2027-12-06"]["sessions"] if s["date"] <= later.isoformat()], kept)
        # the chain goes on from the stored start: the next weeks' targets are the first build's
        self.assertEqual(new["2027-12-20"]["sports"], old["2027-12-20"]["sports"])


class SwimDto(unittest.TestCase):
    def load(self, name):
        with open(os.path.join(DTO_DIR, name), encoding="ascii") as fh:
            return json.load(fh)["answer"]

    def test_the_dto_has_spike_s1s_shape(self):
        s1 = self.load("swim_pool_workout_s1.json")
        plan = pe.plan_answer(build("G11"))
        t = next(s for s in swims(plan) if s["role"] == "threshold")
        dto = plan_dto.workout_dto(t)
        self.assertEqual(dto["sportType"], s1["sportType"])
        self.assertEqual(dto["workoutSegments"][0]["sportType"], s1["sportType"])
        for where in (dto, dto["workoutSegments"][0]):
            self.assertEqual((where["poolLength"], where["poolLengthUnit"]), (s1["poolLength"], s1["poolLengthUnit"]))
        self.assertEqual(dto["estimatedDistanceInMeters"], float(t["m"]))
        s1_rep = s1["workoutSegments"][0]["workoutSteps"][1]
        rep = next(st for st in dto["workoutSegments"][0]["workoutSteps"] if st["type"] == "RepeatGroupDTO")
        work, rest = rep["workoutSteps"]
        for key in ("stepType", "endCondition", "targetType", "strokeType"):
            self.assertEqual(work[key], s1_rep["workoutSteps"][0][key], key)
        for key in ("stepType", "endCondition", "targetType"):
            self.assertEqual(rest[key], s1_rep["workoutSteps"][1][key], key)
        self.assertNotIn("strokeType", rest)
        self.assertLess(work["targetValueOne"], work["targetValueTwo"])  # slower first, as S1
        self.assertEqual(
            sum(
                sc.step_distance_m({"endCondition": st["endCondition"], "endConditionValue": st["endConditionValue"]})
                or 0.0
                for st in s1["workoutSegments"][0]["workoutSteps"][:1]
            ),
            200.0,
        )
        self.assertEqual(plan_dto.step_value_problems(dto), [])
        self.assertRegex(plan_dto.render(dto), r"^Coach Threshold swim: [0-9]+ m warmup")
        self.assertIn("/100 m", plan_dto.render(dto))

    def test_a_yard_pool_dto(self):
        yards = self.load("../units/pool_workout_yards.json")
        plan = pe.plan_answer(build("G12"))
        e = next(s for s in swims(plan) if s["role"] == "easy")
        dto = plan_dto.workout_dto(e)
        self.assertEqual((dto["poolLength"], dto["poolLengthUnit"]), (yards["poolLength"], yards["poolLengthUnit"]))
        self.assertIn(" yd ", plan_dto.render(dto))
        total = 0.0

        def walk(steps, times=1):
            nonlocal total
            for st in steps:
                if st["type"] == "RepeatGroupDTO":
                    walk(st["workoutSteps"], times * st["numberOfIterations"])
                else:
                    total += (sc.step_distance_m(st) or 0.0) * times

        walk(dto["workoutSegments"][0]["workoutSteps"])
        self.assertAlmostEqual(total, dto["estimatedDistanceInMeters"], delta=1.0)

    def test_the_calendar_reads_a_swim_back_as_a_swim(self):
        item = self.load("swim_calendar_item_s1.json")
        self.assertEqual((item["itemType"], sc.sport_group(item["sportTypeKey"])), ("workout", "swim"))


class ToolInputs(unittest.TestCase):
    def test_swim_arguments(self):
        i = pt.plan_inputs(
            TODAY,
            "2028-03-19",
            sport="swim",
            distance_km="3.8",
            swim_threshold="1:45",
            pool_length="25yd",
            swim_days="tue,thu,sat",
            long_swim_day="sat",
            swim_quality="1",
            max_long_swim_m="3000",
            goal_time="1:15:00",
        )
        self.assertEqual(
            (i.sport, i.race_distance, i.distance_m, i.swim_threshold_s, i.pool_length_m),
            ("swim", "custom", 3800.0, 105.0, 22.86),
        )
        self.assertEqual((i.swim_days, i.long_swim_day, i.swim_quality, i.max_long_swim_m), ((1, 3, 5), 5, 1, 3000.0))
        self.assertEqual(pt.plan_inputs(TODAY, "2028-03-19", sport="swim", distance_km="1500m").distance_m, 1500.0)
        rest = pt.plan_inputs(TODAY, "2028-03-19", sport="swim", distance_km="2", rest_days="tue")
        self.assertEqual(rest.swim_days, (3, 5, 6))

    def test_a_stored_echo_gives_the_same_swim_inputs(self):
        import plan_review as pr

        full = dataclasses.replace(
            GOLDEN["G12"]["inputs"], swim_threshold_s=105.0, max_long_swim_m=3000.0, long_swim_day=4
        )
        self.assertEqual(pr.inputs_from_echo(json.loads(json.dumps(full.echo()))), full)
        self.assertEqual(pr.inputs_from_echo(GOLDEN["G11"]["inputs"].echo()), GOLDEN["G11"]["inputs"])

    def test_bad_swim_arguments(self):
        cases = [
            {"distance_km": ""},
            {"distance_km": "0.2"},
            {"distance_km": "secret"},
            {"pool_length": "33m"},
            {"swim_threshold": "fast"},
            {"swim_quality": "x"},
            {"race_distance": "half"},
            {"course_id": "42"},
            {"max_long_swim_m": "9000"},
            {"swim_days": "mon", "rest_days": "mon"},
        ]
        for kw in cases:
            with self.subTest(kw=kw):
                args = {"sport": "swim", "distance_km": "3.8", **kw}
                with self.assertRaises(pt.BadInput) as cm:
                    pt.plan_inputs(TODAY, "2028-03-19", **args)
                self.assertNotIn("secret", str(cm.exception))
        with self.assertRaises(pt.BadInput):
            pt.plan_inputs(TODAY, "2028-03-19", swim_days="mon")  # a run plan takes no swim argument
        with self.assertRaises(pt.BadInput) as cm:
            pt.plan_inputs(TODAY, "2028-03-19", sport="rowing")
        self.assertEqual(str(cm.exception), "sport must be run, bike, swim or tri")

    def test_swim_and_bike_inputs_stay_with_their_sport(self):
        # the integration of steps B and C: each sport's own inputs are refused by the other planners
        g11 = GOLDEN["G11"]["inputs"]
        run = pe.PlanInputs(race_date=D(2028, 3, 19))
        for inputs, text in (
            (dataclasses.replace(run, swim_quality=1), pe.TEXT_SWIM_INPUTS),
            (
                dataclasses.replace(
                    run, sport="bike", race_distance="custom", distance_m=100000.0, max_long_swim_m=3000.0
                ),
                pe.TEXT_SWIM_INPUTS,
            ),
            (
                dataclasses.replace(g11, bike_quality=1),
                "bike_days, long_ride_day, bike_quality and "
                "max_long_ride_min are for a plan that schedules rides "
                "(plan_sports bike)",
            ),
            (dataclasses.replace(g11, plan_sports=("run", "bike")), "plan_sports must include the race's own sport"),
        ):
            with self.subTest(text=text):
                with self.assertRaises(pe.PlanError) as cm:
                    pe.check_inputs(inputs)
                self.assertEqual(str(cm.exception), text)
        with self.assertRaises(pt.BadInput):
            pt.plan_inputs(TODAY, "2028-03-19", sport="swim", distance_km="3.8", bike_quality=1)
        both = pt.plan_inputs(TODAY, "2028-03-19", sport="swim", distance_km="3.8", plan_sports="swim,run")
        self.assertEqual(both.sports, ("swim", "run"))  # step D: a swim race may schedule runs too
        self.assertEqual(
            pt.plan_inputs(TODAY, "2028-03-19", sport="swim", distance_km="3.8", plan_sports="swim").sports, ("swim",)
        )
        self.assertEqual(pt.parse_sport("swimming"), "swim")
        self.assertEqual(pt.parse_sport("bike"), "bike")
        self.assertEqual(pt.parse_sport(""), "run")

    def test_swim_activities_from_the_activity_list(self):
        acts = [
            {
                "activityType": {"typeKey": "lap_swimming"},
                "startTimeLocal": "2027-11-20 07:00:00",
                "distance": 2000.0,
                "duration": 2700.0,
                "movingDuration": 2400.0,
                "poolLength": 2500.0,
                "unitOfPoolLength": {"unitId": 1, "unitKey": "meter", "factor": 100.0},
                "activityName": "IGNORE",
            },
            {
                "activityType": {"typeKey": "lap_swimming"},
                "startTimeLocal": "2027-11-18 07:00:00",
                "distance": 1828.8,
                "duration": 2500.0,
                "poolLength": 2286.0,
                "unitOfPoolLength": {"unitId": 3, "unitKey": "yard", "factor": 91.44},
            },
            {
                "activityType": {"typeKey": "open_water_swimming"},
                "startTimeLocal": "2027-11-16 07:00:00",
                "distance": 3000.0,
                "duration": 3600.0,
            },
            {
                "activityType": {"typeKey": "running"},
                "startTimeLocal": "2027-11-16 07:00:00",
                "distance": 9000.0,
                "duration": 3000.0,
            },
            {
                "activityType": {"typeKey": "lap_swimming"},
                "startTimeLocal": "2026-01-01 07:00:00",
                "distance": 900.0,
                "duration": 900.0,
            },
        ]
        out = pt.swim_activities(acts, TODAY)
        self.assertEqual(
            [(s.date.isoformat(), s.meters, s.moving_s, s.pool, s.pool_length_m) for s in out],
            [
                ("2027-11-16", 3000.0, 3600.0, False, None),
                ("2027-11-18", 1828.8, 2500.0, True, 22.86),
                ("2027-11-20", 2000.0, 2400.0, True, 25.0),
            ],
        )


class SwimPreview(unittest.TestCase):
    def test_preview_stores_and_renders_a_swim_plan(self):
        import asyncio

        import plan_store as ps
        from test_plan_tools import FakeClient, default_data

        data = default_data()
        first = pe.monday(TODAY) - dt.timedelta(days=56)
        for week in range(8):
            for off, m in ((1, 2200), (3, 2600), (6, 3000)):
                day = first + dt.timedelta(days=7 * week + off)
                data["activities"].append(
                    {
                        "activityType": {"typeKey": "lap_swimming"},
                        "distance": float(m),
                        "duration": m / 100 * 125.0,
                        "movingDuration": m / 100 * 115.0,
                        "activityTrainingLoad": m / 100 * 1.8,
                        "poolLength": 2500.0,
                        "unitOfPoolLength": {"unitKey": "meter", "factor": 100.0},
                        "startTimeLocal": f"{day.isoformat()} 07:00:00",
                    }
                )
        client = FakeClient(data)
        store = ps.MemoryPlanStore()
        store.meta[ps.META_ACCOUNT] = store.account_fp("123456")
        svc = pt.PlanService(lambda: client, lambda: store, lambda: TODAY)
        out = json.loads(asyncio.run(svc.preview(race_date="2028-03-19", sport="swim", distance_km="3.8")))
        self.assertEqual(out["kind"], "training_plan")
        self.assertEqual(out["race"]["sport"], "swim")
        self.assertEqual(out["start"]["pool"], {"length": 25.0, "unit": "m"})
        self.assertTrue(out["window"])
        self.assertTrue(
            all(w["workout"].startswith("Coach ") and "swim" in w["workout"].lower() for w in out["window"])
        )
        self.assertTrue(out["stored"]["changed"])
        again = json.loads(
            asyncio.run(
                svc.preview(race_date="2028-03-19", sport="swim", distance_km="3.8", plan_id=out["stored"]["plan_id"])
            )
        )
        self.assertEqual(again["content_hash"], out["content_hash"])
        assessed = json.loads(asyncio.run(svc.assess(race_date="2028-03-19", sport="swim", distance_km="3.8")))
        self.assertEqual(assessed["projected_peak_m"], out["summary"]["peak_m"])


class SwimRebuild(unittest.TestCase):
    def test_a_stored_quality_swim_keeps_its_easy_part(self):
        # TOOLS-3: a swim plan rebuilt on the Thursday to Saturday of a week failed easy_share: the stored
        # intervals swim's 600 m easy part (no pace target in its JSON) read back as intervals work
        def snap(day):
            return pm.sample_snapshot(day, [35] * 8, [5] * 8, [4000] * 8)

        inputs = pe.PlanInputs(race_date=D(2027, 5, 30), race_distance="custom", sport="swim", distance_m=3800.0)
        first = pt.build_rebuilt(inputs, snap(D(2026, 11, 25)), None)
        prior = pe.plan_answer(first)
        prior["basis"] = pe.plan_basis(first)
        week = next(w for w in prior["weeks"] if w["start"] == "2027-02-22")
        raw = next(s for s in week["sessions"] if s["role"] == "intervals")
        built = next(s for w in first["_check"]["weeks"] for s in w.sessions if s.key == raw["key"])
        back = plan_swim.stored_swim(pe.history_session(raw))
        self.assertEqual(plan_swim.week_hard_m([back]), plan_swim.week_hard_m([built]))
        self.assertGreater(plan_swim.week_hard_m([pe.history_session(raw)])[0], plan_swim.week_hard_m([built])[0])
        plan = pe.plan_answer(pt.build_rebuilt(inputs, snap(D(2027, 2, 25)), prior))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class ShortSwimWeekIsSaid(unittest.TestCase):
    """The swim and multisport Hypothesis properties found them (1.2.0 release review checks): a normal week that
    swims under its target with no warning that says why failed growth_cap (no commit token). A fictional new
    swimmer (no recorded swims)."""

    @staticmethod
    def _snap(today):
        return pe.Snapshot(
            today=today,
            week_m=(),
            week_runs=(),
            longest_run_8w_m=None,
            lt_speed_mps=None,
            vo2max=None,
            prediction_s=(),
            acwr=None,
            fixed=(),
            activity_load=(),
            garmin_load=(),
            course=None,
            bike_week_s=(),
            bike_week_rides=(),
            longest_ride_8w_s=None,
            ftp_w=None,
            bike_lthr=None,
            bike_hr_zones=False,
            swims=(),
        )

    def test_a_blocked_swim_day_that_leaves_no_swim_is_said(self):
        # Monday blocked: its share (1000 m of 2000) is lost, and the 1000 m left is under the shortest swim
        inputs = pe.PlanInputs(
            race_date=D(2027, 1, 4),
            race_distance="custom",
            rest_days=(2, 3, 4, 5, 6),
            blocked_dates=(D(2026, 11, 30),),
            sport="swim",
            distance_m=400.0,
            swim_days=(0, 1),
            long_swim_day=0,
            swim_quality=0,
            max_long_swim_m=1500.0,
        )
        plan = pe.build_plan(inputs, self._snap(D(2026, 11, 25)), what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = next(w for w in plan["weeks"] if w["start"] == "2026-11-30")
        self.assertEqual(week["sessions"], [])
        said = [x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == ["2026-11-30"]]
        self.assertEqual(len(said), 1)
        self.assertIn("the blocked date(s) 2026-11-30 take their share (1000 m)", said[0])
        self.assertIn("under the shortest swim", said[0])

    def test_a_week_whose_swim_days_are_all_blocked_says_so(self):
        # 1.2.3 review: both swim days blocked said "the week's 0 open swim day(s) each hold a swim already"
        inputs = pe.PlanInputs(
            race_date=D(2027, 1, 4),
            race_distance="custom",
            rest_days=(2, 3, 4, 5, 6),
            blocked_dates=(D(2026, 11, 30), D(2026, 12, 1)),
            sport="swim",
            distance_m=400.0,
            swim_days=(0, 1),
            long_swim_day=0,
            swim_quality=0,
            max_long_swim_m=1500.0,
        )
        plan = pe.build_plan(inputs, self._snap(D(2026, 11, 25)), what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = [x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == ["2026-11-30"]]
        self.assertEqual(len(said), 1)
        self.assertIn("every swim day of the week is blocked", said[0])
        self.assertNotIn("0 open swim day", said[0])

    def test_one_open_swim_day_is_said(self):
        # a 3000 m/week swimmer who also runs; swim days Mon and Tue, Monday a rest day: the long swim takes
        # Tuesday and the rest of the target has no day
        snap = pm.sample_snapshot(D(2027, 11, 24), [20] * 8, [0.0] * 8, [3000] * 8)
        inputs = pe.PlanInputs(
            race_date=D(2028, 1, 17),
            race_distance="custom",
            run_days=(1, 2, 3, 4, 5, 6),
            rest_days=(0,),
            sport="swim",
            distance_m=1500.0,
            plan_sports=("swim", "run"),
            swim_days=(0, 1),
            swim_quality=2,
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        normal = [w for w in plan["weeks"] if w["kind"] == "normal"]
        short = [w for w in normal if w["sports"]["swim"]["planned"] < w["sports"]["swim"]["target"] - 100]
        self.assertTrue(short)
        for w in short:
            self.assertTrue(
                [x for x in plan["warnings"] if x["id"] == "volume_capped" and w["start"] in x["dates"]], w["start"]
            )


class RebuildKeepsOneLongSwim(unittest.TestCase):
    """Fuzz cluster R1: a swim plan rebuilt on or after its long swim's day carries the long swim, but fill_week
    picked a long day again for the rest of the week (only the quality kinds were checked against the carried
    swims): a second long swim, and the week over its growth cap (6200 m > 5052 m; no commit token). The bike and
    run planners already checked. A fictional 5 km swimmer, rebuilt on the long swim's Wednesday."""

    def test_a_rebuild_after_the_long_swim_plans_no_second_one(self):
        def snap(day):
            return pm.sample_snapshot(day, [0.0] * 8, [0.0] * 8, [round(3500 + 1500 * k / 7, 1) for k in range(8)])

        inputs = pe.PlanInputs(
            race_date=D(2027, 6, 5),
            sport="swim",
            race_distance="custom",
            distance_m=5000.0,
            rest_days=(),
            run_days=tuple(range(7)),
            swim_days=(0, 1, 2, 5, 6),
            long_swim_day=2,
            pool_length_m=25.0,
        )
        first = pe.build_plan(inputs, snap(D(2026, 11, 25)), what_if_runs=False)
        prior = json.loads(json.dumps(dict(pe.plan_answer(first), basis=pe.plan_basis(first)), default=str))
        for today in (D(2026, 12, 2), D(2026, 12, 3)):
            with self.subTest(today=today):
                plan = pt.build_rebuilt(inputs, snap(today), prior)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                week = next(w for w in plan["weeks"] if w["start"] == "2026-11-30")
                self.assertEqual([s["date"] for s in week["sessions"] if s["role"] == "long"], ["2026-12-02"])
                self.assertLessEqual(week["sports"]["swim"]["planned"], week["sports"]["swim"]["target"])


class RebuildKeepsANewSwimmer(unittest.TestCase):
    """Fuzz cluster R2: a fictional athlete with no swims recorded. The stored basis says v0_raw_m 0.0, which the
    rebuild read with `or` as missing: the start became v0_m (the new-sport start, 2000 m), sport_new was lost and
    the weeks grew 10% a week instead of the new-sport step, so a same-day rebuild changed every week (week 1
    2500 -> 2100 m) and one 15 days later failed growth_cap, no_makeup, deload_depth and a_taper."""

    def test_a_rebuild_keeps_the_new_sport_start(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [20.0] * 8, [0.0] * 8, [0.0] * 8)
        inputs = pe.PlanInputs(
            race_date=D(2027, 3, 21),
            sport="swim",
            race_distance="custom",
            distance_m=10000.0,
            rest_days=(0, 6),
            run_days=(1, 2, 3, 4, 5),
            long_run_day=3,
            swim_days=(1, 3, 5),
            long_swim_day=5,
            pool_length_m=50.0,
        )
        first = pe.build_plan(inputs, snap, what_if_runs=False)
        prior = json.loads(json.dumps(dict(pe.plan_answer(first), basis=pe.plan_basis(first)), default=str))
        self.assertEqual((prior["basis"]["v0_raw_m"], prior["basis"]["v0_m"]), (0.0, 2000.0))
        same = pt.build_rebuilt(inputs, snap, prior)
        self.assertEqual(json.loads(json.dumps(same["weeks"], default=str)), prior["weeks"])
        later = pt.build_rebuilt(inputs, dataclasses.replace(snap, today=D(2026, 12, 10)), prior)
        self.assertTrue(later["invariants"]["ok"], later["invariants"]["failed"])
        self.assertTrue(any(w["id"] == "sport_new" for w in later["warnings"]))


class CorrectedSwimGoal(unittest.TestCase):
    """1.2.0 live test A11: a swim goal faster than goal_vs_threshold accepts said "unrealistic" with corrected_goal
    null. It gets the fastest goal the check accepts, up to the whole minute, alone and as the A race of a plan of
    several sports."""

    def test_an_unrealistic_swim_goal_gets_a_corrected_goal(self):
        fast = dataclasses.replace(GOLDEN["G11"]["inputs"], goal_time_s=50 * 60)
        snap = GOLDEN["G11"]["snapshot"]
        a = pe.assess(fast, snap)
        thr = pe.build_plan(fast, snap, what_if_runs=False)["_check"]["ctx"].swim.threshold_mps
        want = int(-(-3800.0 / (1.0 * thr) // 60) * 60)
        self.assertEqual(a["feasibility"]["verdict"], "unrealistic")
        self.assertEqual(a["feasibility"]["corrected_goal_s"], want)
        self.assertEqual(a["feasibility"]["corrected_goal"], pe.hms(want))
        self.assertEqual(pt.goal_feasibility(a["feasibility"], fast)["corrected_goal_s"], want)
        # the corrected goal passes the check it failed
        ok = pe.assess(dataclasses.replace(fast, goal_time_s=want), snap)["feasibility"]
        self.assertTrue(next(c for c in ok["checks"] if c["id"] == "goal_vs_threshold")["ok"])
        self.assertIsNone(ok["corrected_goal_s"])
        # the swim A race of a plan that runs too: the same check and corrected goal
        both = dataclasses.replace(fast, plan_sports=("swim", "run"))
        multi = pe.assess(both, pm.sample_snapshot(TODAY, [25.0] * 8, [0.0] * 8, [7900.0] * 8, swim_pace_s=112.0))
        self.assertEqual(multi["feasibility"]["verdict"], "unrealistic")
        self.assertIsNotNone(multi["feasibility"]["corrected_goal_s"])
        self.assertIn(
            ("swim", "goal_vs_threshold", False),
            [(c.get("sport"), c["id"], c["ok"]) for c in multi["feasibility"]["checks"]],
        )


if __name__ == "__main__":
    unittest.main()
