"""Rules v4 step D: multisport plans (plan_multi's coordinator): a triathlon A race and plans that schedule more
than one sport. Standard library only.

The golden plans G13 (a sprint, all three sports), G14 (a 70.3 with plan_sports run,bike: the swims stay on the
Garmin calendar as fixed sessions), G15 (a full distance) and G16 (a 70.3 with an olympic B race and an override,
1.2) are fictional athletes. Rewrite them with
`cd ext && PLAN_GOLDEN_WRITE=1 python -m unittest discover -s tests -t tests -p test_plan_multi.py` and review the
diff.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import unittest
import unittest.mock

import plan_bike as pb
import plan_engine as pe
import plan_fitness as pf
import plan_multi as pm
import plan_ride as pr
import plan_swim
import plan_tools as pt
import plan_tri
import test_plan_fitness as tpf
from test_plan_engine import base_deload_new_kinds

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN_DIR = os.path.join(HERE, "fixtures", "plan")
D = dt.date
TODAY = D(2027, 11, 24)
RUN_KM = [25, 28, 26, 30, 27, 29, 28, 30]
BIKE_H = [3, 3.5, 3, 4, 3.5, 4, 3.5, 4]
SWIM_M = [3000, 3500, 3000, 3500, 3200, 3600, 3400, 3600]


def _calendar_swims():
    """G14's swims: a club's sessions on the Garmin calendar, Monday and Thursday, the next three weeks (one hard)."""
    out = []
    first = pe.week1_start(TODAY)
    for week in range(3):
        mon = first + dt.timedelta(days=7 * week)
        out.append(pe.FixedSession(mon, "swim", hard=False, minutes=60.0))
        out.append(pe.FixedSession(mon + dt.timedelta(days=3), "swim", hard=week == 1, minutes=60.0))
    return tuple(out)


GOLDEN = {
    "G13": {
        "note": "Rules v4 step D: a fictional triathlete, a sprint triathlon in 16 weeks, all three sports planned "
        "(about 28 km of running, 3.5 h of riding and 3.4 km of swimming a week), recorded loads (the "
        "load cap enforced).",
        "inputs": pe.PlanInputs(race_date=D(2028, 3, 12), sport="tri", race_distance="sprint", tri_preset="sprint"),
        "snapshot": pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M),
    },
    "G14": {
        "note": "Rules v4 step D: a 70.3 with plan_sports run,bike: the swims are a club's sessions on the Garmin "
        "calendar (fixed sessions the plan plans around); training days Tuesday to Sunday.",
        "inputs": pe.PlanInputs(
            race_date=D(2028, 6, 4),
            sport="tri",
            race_distance="70.3",
            tri_preset="70.3",
            plan_sports=("bike", "run"),
            run_days=(1, 2, 3, 4, 5, 6),
            rest_days=(0,),
        ),
        "snapshot": pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M, fixed=_calendar_swims()),
    },
    "G15": {
        "note": "Rules v4 step D: a full-distance triathlon in 33 weeks, all three sports, swims Monday, Wednesday, "
        "Friday and Sunday, no recorded training load (the load cap only reported).",
        "inputs": pe.PlanInputs(
            race_date=D(2028, 7, 9),
            sport="tri",
            race_distance="full",
            tri_preset="full",
            run_days=(1, 2, 3, 4, 5, 6),
            rest_days=(0,),
            swim_days=(0, 2, 4, 6),
        ),
        "snapshot": pm.sample_snapshot(
            TODAY,
            [35, 38, 36, 40, 37, 39, 38, 40],
            [5, 5.5, 5, 6, 5.5, 6, 5.5, 6],
            [5000, 5500, 5000, 5500, 5200, 5600, 5400, 5600],
            loads=False,
        ),
    },
    "G16": {
        "note": "Rules v4 (1.2): a 70.3 in 28 weeks, all three sports, training days Tuesday to Sunday, an olympic "
        "triathlon B race six weeks out (planned around by every sport) and one override: rest on Tuesday "
        "2028-04-04, given without a sport, rests every sport that day (an easy run and the long swim).",
        "inputs": pe.PlanInputs(
            race_date=D(2028, 6, 4),
            sport="tri",
            race_distance="70.3",
            tri_preset="70.3",
            run_days=(1, 2, 3, 4, 5, 6),
            rest_days=(0,),
            b_races=(pe.BRace(D(2028, 4, 23), "tri_olympic"),),
            overrides=(pe.Override("rest", date=D(2028, 4, 4)),),
        ),
        "snapshot": pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M),
    },
}


def golden_path(name):
    return os.path.join(GOLDEN_DIR, f"{name.lower()}.json")


def build(name, **kw):
    case = GOLDEN[name]
    return pe.build_plan(case["inputs"], case["snapshot"], **kw)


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


def sessions(plan, week0=True):
    return [s for w in plan["weeks"] if week0 or w["kind"] != "week0" for s in w["sessions"]]


class GoldenMultisportPlans(unittest.TestCase):
    def test_each_golden_plan_is_rebuilt_byte_for_byte(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                with open(golden_path(name), encoding="ascii") as fh:
                    stored = json.load(fh)
                plan = pe.plan_answer(build(name))
                self.assertEqual(stored["plan"]["content_hash"], plan["content_hash"])
                self.assertEqual(stored["plan"], json.loads(json.dumps(plan)))

    def test_every_invariant_holds(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                plan = build(name)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                ids = set(plan["invariants"]["checked"])
                for rule in (
                    "one_session_per_sport_per_day",
                    "max_sessions_per_day",
                    "one_hard_per_day",
                    "brick_shape",
                    "one_run_per_day",
                    "no_adjacent_hard",
                    "hard_days_in_a_row",
                    "slot_matches_sport",
                    "run.growth_cap",
                    "bike.growth_cap",
                    "run.easy_share",
                    "bike.long_cap",
                ):
                    self.assertIn(rule, ids)
                self.assertEqual(plan["invariants"]["failed"], pe.plan_answer(plan)["invariants"]["failed"])
                self.assertTrue(all(x["ok"] for x in pe.check_invariants(plan)))

    def test_no_base_deload_brings_in_a_new_run_kind(self):
        # rules v7 (1.2.4): G13's run took its first threshold run in base week 4, a deload, after three weeks
        # of strides (pe.assign_quality, which the run planner of a plan of several sports runs too)
        for name in GOLDEN:
            with self.subTest(plan=name):
                self.assertEqual(base_deload_new_kinds(build(name)), [])

    def test_g14_plans_no_swim_and_plans_around_the_calendar_swims(self):
        plan = build("G14")
        self.assertFalse(any(s.get("sport") == "swim" for s in sessions(plan)))
        self.assertEqual(plan["race"]["plan_sports"], ["run", "bike"])
        self.assertNotIn("swim", plan["summary"]["by_sport"])
        for f in GOLDEN["G14"]["snapshot"].fixed:
            same_day = [s for s in sessions(plan) if s["date"] == f.date.isoformat() and s["role"] != "race"]
            self.assertLessEqual(len(same_day), 1, f.date)  # at most 2 a day with the calendar's swim
            if f.hard:
                self.assertFalse(any(s["hard_or_long"] for s in same_day))

    def test_weeks_and_summary_carry_every_sport(self):
        plan = build("G13")
        for w in plan["weeks"]:
            self.assertEqual(set(w["sports"]), {"bike", "swim"})
            self.assertEqual(w["sports"]["bike"]["unit"], "min")
            self.assertEqual(set(w["sports"]["swim"]), {"unit", "target", "planned", "long"})
        by = plan["summary"]["by_sport"]
        self.assertEqual(set(by), {"run", "bike", "swim", "brick"})
        self.assertEqual(
            by["run"]["sessions"],
            sum(
                1
                for s in sessions(plan, False)
                if s.get("sport", "run") == "run" and s["role"] != "race" and not s["key"].endswith("-brick")
            ),
        )
        self.assertEqual(by["brick"]["sessions"], sum(1 for s in sessions(plan, False) if s["key"].endswith("-brick")))

    def test_bricks_in_build_and_peak_weeks_only(self):
        for name in ("G13", "G15"):
            plan = build(name)
            for w in plan["weeks"]:
                bricks = [s for s in w["sessions"] if s["key"].endswith("-brick")]
                if w["phase"] not in ("build", "peak") or w["kind"] != "normal":
                    self.assertEqual(bricks, [], (name, w["week"]))
                for b in bricks:
                    ride = [s for s in w["sessions"] if s["date"] == b["date"] and s["key"].endswith("-bike")]
                    self.assertEqual(len(ride), 1)
                    self.assertTrue(b["brick"])
                    self.assertLessEqual(b["minutes"], 45)
        full = build("G15")
        peak = [
            s["minutes"]
            for w in full["weeks"]
            if w["phase"] == "peak"
            for s in w["sessions"]
            if s["key"].endswith("-brick")
        ]
        self.assertTrue(peak)
        self.assertGreater(max(peak), 30)  # 70.3 and full: up to 45 min in peak weeks

    def test_the_race_is_one_triathlon_session(self):
        plan = build("G13")
        races = [s for s in sessions(plan) if s["role"] == "race"]
        self.assertEqual(len(races), 1)
        self.assertEqual(races[0]["sport"], "tri")
        self.assertEqual(plan["race"]["legs"], {"swim_m": 750, "bike_km": 20.0, "run_km": 5.0})
        self.assertEqual(plan["race"]["preset"], "sprint")

    def test_assumptions_name_the_race_estimate(self):
        plan = build("G13")
        est = next(a for a in plan["assumptions"] if a["id"] == "race_estimate")
        self.assertGreater(est["minutes"], 60)
        snap = dataclasses.replace(GOLDEN["G13"]["snapshot"], activity_load=(), swims=())
        bare = pe.build_plan(GOLDEN["G13"]["inputs"], snap, what_if_runs=False)
        text = next(a for a in bare["assumptions"] if a["id"] == "race_estimate")["detail"]
        self.assertIn("swim 2:10/100 m, bike 28.8 km/h and run 5:45/km assumed", text)


class Inputs(unittest.TestCase):
    def test_refusals(self):
        base = GOLDEN["G13"]["inputs"]
        cases = {
            "both": dataclasses.replace(base, legs_m=(750.0, 20000.0, 5000.0)),
            "neither": dataclasses.replace(base, tri_preset=None),
            "preset": dataclasses.replace(base, tri_preset="ironman", race_distance="ironman"),
            "race_distance": dataclasses.replace(base, race_distance="marathon"),
            "b_race kind": dataclasses.replace(base, b_races=(pe.BRace(D(2028, 2, 1), "ultra"),)),
            "override kind": dataclasses.replace(base, overrides=(pe.Override("delete"),)),
            "override sport": dataclasses.replace(base, overrides=(pe.Override("rest", sport="row"),)),
            "brick without run": dataclasses.replace(base, plan_sports=("swim", "bike"), brick_day=5),
            "tri inputs on a run": pe.PlanInputs(race_date=D(2028, 3, 12), brick_day=5),
            "swim inputs, no swim": dataclasses.replace(base, plan_sports=("bike", "run"), swim_quality=1),
            "bad legs": dataclasses.replace(
                base, tri_preset=None, race_distance="custom", legs_m=(100.0, 20000.0, 5000.0)
            ),
            "plan_sports without the race": pe.PlanInputs(
                race_date=D(2028, 3, 12),
                sport="bike",
                race_distance="custom",
                distance_m=100000.0,
                plan_sports=("run",),
            ),
        }
        for name, inputs in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(pe.PlanError):
                    pe.check_inputs(inputs)

    def test_any_race_sport_with_any_plan_sports(self):
        snap = GOLDEN["G13"]["snapshot"]
        for inputs in (
            pe.PlanInputs(race_date=D(2028, 4, 23), race_distance="half", plan_sports=("bike", "run")),
            pe.PlanInputs(
                race_date=D(2028, 4, 15),
                sport="bike",
                race_distance="custom",
                distance_m=160000.0,
                plan_sports=("bike", "run"),
            ),
            pe.PlanInputs(
                race_date=D(2028, 4, 15),
                sport="swim",
                race_distance="custom",
                distance_m=3800.0,
                plan_sports=("swim", "run"),
            ),
            pe.PlanInputs(
                race_date=D(2028, 5, 15),
                sport="tri",
                race_distance="olympic",
                tri_preset="olympic",
                plan_sports=("bike", "run"),
                brick_day=2,
            ),
        ):
            with self.subTest(inputs=inputs.echo()):
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                planned = {s.get("sport", "run") for s in sessions(plan) if s["role"] != "race"}
                self.assertEqual(planned, set(inputs.sports))

    def test_assess_gives_a_supporting_rides_event_minutes_only_for_a_bike_race_or_a_triathlon(self):
        # 1.2.3: a run race with rides showed per_sport.bike.event_minutes 133, the made-up 60 km supporting ride
        # at the recorded ride speed, read as the race's duration
        snap = GOLDEN["G13"]["snapshot"]
        run = pm.assess_combined(
            pe.PlanInputs(race_date=D(2028, 4, 23), race_distance="half", plan_sports=("bike", "run")), snap
        )
        self.assertNotIn("event_minutes", run["per_sport"]["bike"])
        self.assertIn("ftp_w", run["per_sport"]["bike"])
        bike = pm.assess_combined(
            pe.PlanInputs(
                race_date=D(2028, 4, 15),
                sport="bike",
                race_distance="custom",
                distance_m=100000.0,
                plan_sports=("bike", "run"),
            ),
            snap,
        )
        self.assertEqual(bike["per_sport"]["bike"]["event_minutes"], 222)
        tri = pm.assess_combined(GOLDEN["G14"]["inputs"], snap)
        self.assertEqual(tri["per_sport"]["bike"]["event_minutes"], 200)

    def test_explicit_quality_that_never_fits_fails_plainly(self):
        # Tuesday and Thursday are the only land days left beside the weekend's long ride and long run (Monday and
        # Friday rest): two quality rides and a quality run never fit
        inputs = dataclasses.replace(GOLDEN["G13"]["inputs"], bike_quality=2, quality_per_week=1)
        with self.assertRaises(pe.PlanError) as cm:
            pe.build_plan(inputs, GOLDEN["G13"]["snapshot"], what_if_runs=False)
        self.assertTrue(str(cm.exception).startswith("no_week_layout: "))

    def test_default_quality_steps_down_with_a_warning(self):
        plan = build("G13")
        reduced = [w for w in plan["warnings"] if w["id"] == "quality_reduced"]
        self.assertTrue(reduced)

    def test_tools_take_a_triathlon(self):
        inputs = pt.plan_inputs(
            TODAY, "2028-03-12", sport="triathlon", tri_preset="sprint", brick_day="sat", swim_days="tue,thu,sat"
        )
        self.assertEqual(
            (inputs.sport, inputs.tri_preset, inputs.race_distance, inputs.brick_day), ("tri", "sprint", "sprint", 5)
        )
        self.assertEqual(inputs.sports, ("swim", "bike", "run"))
        self.assertEqual(inputs.swim_days, (1, 3, 5))
        legs = pt.plan_inputs(TODAY, "2028-05-12", sport="tri", legs="1.9, 90, 21.1", plan_sports="bike,run")
        self.assertEqual(legs.legs_m, (1900.0, 90000.0, 21100.0))
        self.assertEqual(legs.race_distance, "custom")
        for bad in (
            dict(sport="tri"),
            dict(sport="tri", tri_preset="sprint", legs="1,2,3"),
            dict(sport="tri", tri_preset="ironman"),
            dict(sport="tri", legs="a,b,c"),
            dict(sport="run", tri_preset="sprint"),
            dict(sport="tri", tri_preset="sprint", distance_km="5"),
        ):
            with self.subTest(args=bad):
                with self.assertRaises(pt.BadInput):
                    pt.plan_inputs(TODAY, "2028-03-12", **bad)

    def test_echo_keeps_the_tri_fields(self):
        echo = GOLDEN["G13"]["inputs"].echo()
        self.assertEqual((echo["sport"], echo["tri_preset"]), ("tri", "sprint"))
        self.assertNotIn("legs_m", echo)
        self.assertNotIn("tri_preset", pe.PlanInputs(race_date=D(2028, 3, 12)).echo())


class Coordinator(unittest.TestCase):
    def test_week_layouts_keep_the_layout_rules(self):
        plan = build("G15")
        mp = plan["_check"]["multi"]
        prev = None
        for start, layout in sorted(mp.layout.layouts.items()):
            spec = mp.layout._spec(
                next(w for w in plan["_check"]["weeks"] if w.start == start),
                mp.layout.week_quality[start],
                start in mp.layout.brick_min,
                prev or (),
                {},
            )
            self.assertEqual(plan_tri.layout_problems(dataclasses.replace(spec, long_day={}), layout), [], start)
            prev = tuple(mp.layout._hard_on(layout, 6, start + dt.timedelta(days=6)))

    def test_one_generic_volume_chain(self):
        self.assertFalse(hasattr(pm, "BikePlanner") and not hasattr(pe, "assign_targets_for"))
        import inspect

        self.assertIn("pe.assign_targets_for(", inspect.getsource(pr.assign_targets_for))

    def test_load_cap_cuts_and_holds_with_a_sudden_drop(self):
        snap = pm.sample_snapshot(
            TODAY,
            [40, 42, 40, 44, 30, 20, 15, 10],
            [5, 5, 5, 5, 2, 1, 1, 1],
            [3000, 3500, 3000, 3500, 1000, 800, 800, 800],
        )
        inputs = pe.PlanInputs(race_date=D(2028, 4, 23), sport="tri", race_distance="olympic", tri_preset="olympic")
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["acwr"]["enforced"])
        self.assertTrue(plan["acwr"]["cuts"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("acwr_cut", {w["id"] for w in plan["warnings"]})

    def test_load_rate_fallback(self):
        snap = GOLDEN["G13"]["snapshot"]
        acts = tuple(a for a in snap.activity_load if a.sport != "swim")
        plan = pe.build_plan(GOLDEN["G13"]["inputs"], dataclasses.replace(snap, activity_load=acts), what_if_runs=False)
        self.assertIn("load_rate_fallback", {w["id"] for w in plan["warnings"]})

    def test_a_new_sport_starts_at_its_start_volume(self):
        snap = pm.sample_snapshot(TODAY, [0] * 8, BIKE_H, [0] * 8)
        plan = pe.build_plan(GOLDEN["G13"]["inputs"], snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertGreaterEqual(sum(1 for w in plan["warnings"] if w["id"] == "sport_new"), 1)
        self.assertGreater(plan["summary"]["by_sport"]["swim"]["sessions"], 0)
        self.assertGreater(plan["summary"]["by_sport"]["run"]["sessions"], 0)

    def test_assess(self):
        a = pe.assess(GOLDEN["G13"]["inputs"], GOLDEN["G13"]["snapshot"])
        self.assertEqual(a["kind"], "plan_assessment")
        self.assertEqual(set(a["per_sport"]), {"run", "bike", "swim", "brick"})

    def test_born_keeps_the_week_grid(self):
        case = GOLDEN["G13"]
        later = dataclasses.replace(case["snapshot"], today=D(2027, 12, 8))
        again = pe.build_plan(case["inputs"], later, what_if_runs=False, born=TODAY)
        self.assertTrue(again["invariants"]["ok"], again["invariants"]["failed"])
        first = build("G13")
        self.assertEqual(
            again["weeks"][0]["week"],
            next(w["week"] for w in first["weeks"] if w["start"] == again["weeks"][0]["start"]),
        )


class TriathlonWeekend(unittest.TestCase):
    """A triathlon's long ride (with the brick in build and peak weeks) on Saturday and its long run on Sunday,
    with the default rest days (Monday and Friday) too: plan_tri's long_pair, the one exception to D5 and the brick
    rule. Before it, Sunday sat next to the long ride and the long run went to Tuesday."""

    def test_long_ride_saturday_long_run_sunday(self):
        for name in ("G13", "G14", "G15"):
            with self.subTest(plan=name):
                plan = build(name)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                pairs = 0
                for w in plan["weeks"]:
                    longs = {
                        s.get("sport", "run"): D.fromisoformat(s["date"]).weekday()
                        for s in w["sessions"]
                        if s["role"] == "long" and s.get("sport", "run") in ("run", "bike")
                    }
                    if len(longs) == 2:
                        self.assertEqual(longs, {"bike": 5, "run": 6}, w["start"])
                        pairs += 1
                    bricks = [s for s in w["sessions"] if s["key"].endswith("-brick")]
                    self.assertTrue(all(D.fromisoformat(s["date"]).weekday() == 5 for s in bricks), w["start"])
                self.assertGreater(pairs, 10)

    def test_the_pair_with_a_b_race_and_an_override(self):
        """G16 (1.2): the override's week keeps Saturday's long ride and Sunday's long run; the week after the B
        race (its window keeps Monday to Thursday easy, swims never on Friday) has Friday's long run and Sunday's
        long ride: never the long run the day before the long ride (the pair is a ride, then a run). D-hard
        (owner's Claude-app test): that week's Friday long run, Saturday long swim and Sunday long ride were three
        hard days in a row; its long swim drops (warning long_dropped) and the pair is Saturday's long ride and
        Sunday's long run."""
        plan = build("G16", what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("no_adjacent_hard", plan["invariants"]["checked"])
        weeks = {w["start"]: w for w in plan["weeks"]}

        def longs(w):
            return {
                s.get("sport", "run"): D.fromisoformat(s["date"]).weekday()
                for s in w["sessions"]
                if s["role"] == "long" and s.get("sport", "run") in ("run", "bike")
            }

        self.assertEqual(plan["overrides"]["applied"], [{"kind": "rest", "date": "2028-04-04"}])
        self.assertEqual(longs(weeks["2028-04-03"]), {"bike": 5, "run": 6})
        self.assertEqual(weeks["2028-04-24"]["kind"], "b_race")
        self.assertEqual(longs(weeks["2028-04-24"]), {"bike": 5, "run": 6})

    def test_another_multisport_plan_keeps_d5(self):
        inputs = pe.PlanInputs(race_date=D(2028, 4, 23), race_distance="half", plan_sports=("run", "bike"))
        plan = pe.build_plan(inputs, GOLDEN["G13"]["snapshot"], what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        hard = sorted(D.fromisoformat(s["date"]) for s in sessions(plan) if s["hard_or_long"] and s["role"] != "race")
        self.assertTrue(all((b - a).days > 1 for a, b in zip(hard, hard[1:])), hard)

    def test_the_invariant_pairs_only_the_two_long_sessions(self):
        sat, sun = D(2028, 1, 8), D(2028, 1, 9)
        tri = GOLDEN["G13"]["inputs"]
        ride = pb.make_ride(pe.session_key(sat, "bike"), sat, "long", 7200.0)
        run = pe.Session(pe.session_key(sun), sun, "long", pe.Meters(12000.0), ())
        self.assertEqual(pm._long_pairs(tri, [ride, run], {}), {(sat, sun)})
        self.assertEqual(
            pm._long_pairs(
                dataclasses.replace(
                    tri, sport="run", plan_sports=("run", "bike"), tri_preset=None, race_distance="half"
                ),
                [ride, run],
                {},
            ),
            set(),
        )
        quality = pb.make_ride(pe.session_key(sat, "bike"), sat, "sweetspot", 3600.0)
        self.assertEqual(pm._long_pairs(tri, [quality, run], {}), set())
        swim = pe.Session(pe.session_key(sun, "swim"), sun, "threshold", pe.Meters(2000.0), (), sport="swim")
        self.assertEqual(pm._long_pairs(tri, [ride, run, swim], {}), set())
        self.assertEqual(pm._long_pairs(tri, [ride, run], {sat: [pe.FixedSession(sat, "swim", hard=True)]}), set())


class WeekZeroSwim(unittest.TestCase):
    """Week 0's easy swims never longer than a week's long swim (plan_swim.week0): with one open swim day the
    whole week's metres went into one easy swim (3.5 km, 81 minutes) the day after today, and the combined cap
    (rule 12) failed in week 0, with no B race and no override (found by a property test on the 1.2 base)."""

    def plan(self, run_km, swim_m, **kw):
        rest = kw.pop("rest_days", (0,))
        inputs = pe.PlanInputs(
            race_date=D(2028, 3, 12), rest_days=rest, run_days=tuple(d for d in range(7) if d not in rest), **kw
        )
        return pe.build_plan(inputs, pm.sample_snapshot(TODAY, run_km, [0] * 8, swim_m), what_if_runs=False)

    def week0_swims(self, plan):
        return [s for s in plan["weeks"][0]["sessions"] if s.get("sport") == "swim"]

    def test_one_open_swim_day_with_a_swim_history(self):
        swims = [3000, 3500, 3200, 3600, 3400, 3500, 3600, 3800]
        plan = self.plan(
            [0] * 8, swims, sport="tri", race_distance="sprint", tri_preset="sprint", swim_days=(0, 3)
        )  # Monday rests: Thursday, the day after today, is the only swim day
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        (swim,) = self.week0_swims(plan)
        self.assertEqual(swim["date"], "2027-11-25")
        self.assertLessEqual(swim["km"] * 1000, 0.4 * sum(swims[-4:]) / 4 + 100)  # was 3.5 km

    def test_one_open_swim_day_without_a_swim_history(self):
        for kw in (
            dict(sport="swim", race_distance="custom", distance_m=1500.0, plan_sports=("swim", "run")),
            dict(sport="tri", race_distance="sprint", tri_preset="sprint", plan_sports=("swim", "bike", "run")),
        ):
            with self.subTest(sport=kw["sport"]):
                plan = self.plan([20, 22, 21, 24, 22, 25, 23, 24], [0] * 8, rest_days=(1, 6), swim_days=(5, 6), **kw)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertEqual([(s["date"], s["km"]) for s in self.week0_swims(plan)], [("2027-11-27", 1.2)])


# --- 1.2: B races, overrides and what-if in multisport plans ----------------------------------------------------

RUN_BIKE = pe.PlanInputs(race_date=D(2028, 4, 23), race_distance="half", goal_time_s=6300, plan_sports=("bike", "run"))
O = pe.Override


def _build(inputs, snap=None, **kw):
    kw.setdefault("what_if_runs", False)
    return pe.build_plan(inputs, snap or GOLDEN["G13"]["snapshot"], **kw)


def _on(plan, day):
    return [s for s in sessions(plan) if s["date"] == day.isoformat()]


def _sport(s):
    return s.get("sport", "run")


QUALITY_BY_SPORT = {"run": pe.QUALITY_ROLES, "bike": pb.QUALITY_ROLES, "swim": plan_swim.QUALITY_SWIMS}


def _quality(week, sport):
    """The week's hard quality sessions of `sport` (a technique swim and strides are none; a brick run is easy)."""
    return [s for s in week["sessions"] if (s.get("sport") or "run") == sport and s["role"] in QUALITY_BY_SPORT[sport]]


def _volumes(plan):
    """{(week start, sport): (planned, long)} in each sport's unit."""
    out = {}
    for w in plan["weeks"]:
        out[(w["start"], "run")] = (w["planned_km"], w["long_km"] or 0)
        for sport, b in (w.get("sports") or {}).items():
            out[(w["start"], sport)] = (b["planned"] or 0, b["long"] or 0)
    return out


class MultisportBRaces(unittest.TestCase):
    def test_a_triathlon_b_race_shapes_every_sport(self):
        b = pe.BRace(D(2028, 1, 30), "tri_olympic")
        plan = _build(dataclasses.replace(GOLDEN["G13"]["inputs"], b_races=(b,)))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual([x["date"] for x in plan["b_races"]], ["2028-01-30"])
        self.assertEqual(plan["acwr"]["b_races"][0]["kind"], "tri_olympic")
        for rule in ("run.b_windows", "bike.b_windows", "swim.b_windows", "b_race_day"):
            self.assertIn(rule, plan["invariants"]["checked"])
        day = _on(plan, b.date)
        self.assertEqual([s["role"] for s in day], ["b_race"])  # one session: the race, no other sport
        self.assertEqual(day[0]["structure"], "tri_olympic")
        for near in (b.date - dt.timedelta(days=1), b.date + dt.timedelta(days=1)):  # no hard session of any sport
            self.assertFalse(any(s["hard_or_long"] for s in _on(plan, near)), near)
        mp = plan["_check"]["multi"]
        for sport, p in mp.planners.items():
            self.assertEqual([w.race for w in p.ctx.windows], [b], sport)
        bw = mp.windows[0]
        for s in sessions(plan):  # rule 7 per sport: easy sessions only in the window (strides in the mini-taper)
            if D.fromisoformat(s["date"]) in bw.days() and s["role"] != "b_race":
                self.assertIn(s["role"], ("easy", "strides"), s["key"])

    def test_the_load_cap_counts_the_b_race(self):
        b = pe.BRace(D(2028, 1, 30), "tri_olympic")
        plan = _build(dataclasses.replace(GOLDEN["G13"]["inputs"], b_races=(b,)))
        mp = plan["_check"]["multi"]
        load = plan["acwr"]["b_races"][0]["load"]
        self.assertGreater(load, 0)
        self.assertGreaterEqual(mp.day_loads()[b.date], load - 1)
        mp.windows = []
        self.assertLess(mp.day_loads().get(b.date, 0.0), load - 1)

    def test_a_run_b_race_shapes_the_runs_and_rides_not_the_swims(self):
        b = pe.BRace(D(2028, 2, 13), "run")
        plan = _build(dataclasses.replace(GOLDEN["G13"]["inputs"], b_races=(b,)))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        mp = plan["_check"]["multi"]
        self.assertEqual([len(mp.planners[s].ctx.windows) for s in ("run", "bike", "swim")], [1, 1, 0])
        self.assertFalse(any(_sport(s) in ("run", "bike") and s["role"] != "b_race" for s in _on(plan, b.date)))
        week = next(w for w in plan["weeks"] if w["start"] <= b.date.isoformat() <= w["end"])
        self.assertEqual(week["kind"], "b_race")
        self.assertEqual(week["sports"]["swim"].get("kind"), "normal")  # the swims' own grid: not a B week
        self.assertNotIn("kind", week["sports"]["bike"])

    def test_a_swim_b_race_in_a_run_and_bike_plan_is_not_planned_around(self):
        plan = _build(dataclasses.replace(RUN_BIKE, b_races=(pe.BRace(D(2028, 2, 13), "swim"),)))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(plan["b_races"], [])
        self.assertIn("b_race_other_sport", {w["id"] for w in plan["warnings"]})
        self.assertNotIn("b_race_day", plan["invariants"]["checked"])

    def test_every_b_race_kind_in_a_run_and_bike_plan(self):
        for kind in pe.B_RACE_KINDS:
            with self.subTest(kind=kind):
                b = pe.BRace(D(2028, 2, 27), kind)
                plan = _build(dataclasses.replace(RUN_BIKE, b_races=(b,)))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                shaped = pe.b_race_blocks(kind, "run")
                self.assertEqual(len(plan["b_races"]), 1 if shaped else 0)
                if shaped:
                    self.assertEqual([s["role"] for s in _on(plan, b.date)], ["b_race"])

    def test_no_brick_after_a_long_ride_rule_7_made_easy(self):
        # a full-distance triathlon B race two weeks in, for a triathlete with no recorded rides: rule 7 holds every
        # later long ride at 30 min, an easy ride; its brick run stayed on its day, next to Sunday's long run, and
        # no_adjacent_hard failed (the long ride / long run pair, long_pair, holds only for the long ride itself).
        # Found by the B race and override property at 400 examples on the merged 1.2 code.
        inputs = pe.PlanInputs(
            race_date=D(2028, 2, 7),
            sport="tri",
            race_distance="sprint",
            tri_preset="sprint",
            run_days=tuple(range(7)),
            rest_days=(),
            swim_days=(0, 1),
            swim_quality=2,
            b_races=(pe.BRace(D(2027, 12, 10), "tri_full"),),
        )
        plan = _build(inputs, pm.sample_snapshot(TODAY, [10] * 8, [0] * 8, [1000] * 8))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("b_race_capped", {w["id"] for w in plan["warnings"]})
        for b in (s for s in sessions(plan) if s.get("brick")):
            self.assertEqual(
                [s["role"] for s in _on(plan, D.fromisoformat(b["date"])) if _sport(s) == "bike"], ["long"], b["date"]
            )
        self.assertEqual(_on(plan, D(2028, 1, 29)), [s for s in _on(plan, D(2028, 1, 29)) if not s.get("brick")])

    def test_a_plan_without_b_races_is_unchanged(self):
        plan = build("G13", what_if_runs=False)
        self.assertEqual(plan["b_races"], [])
        self.assertNotIn("b_race_day", plan["invariants"]["checked"])
        self.assertFalse(any("kind" in b for w in plan["weeks"] for b in w["sports"].values()))


class MultisportOverrides(unittest.TestCase):
    def _with(self, inputs, *edits, snap=None):
        return _build(dataclasses.replace(inputs, overrides=tuple(edits)), snap)

    def assertNeverRaises(self, base, plan):
        before = _volumes(base)
        for key, (planned, long_) in _volumes(plan).items():
            self.assertLessEqual(planned, before[key][0] + 1e-9, key)
            self.assertLessEqual(long_, before[key][1] + 1e-9, key)

    def test_rest_without_a_sport_rests_every_sport_that_day(self):
        base = build("G13", what_if_runs=False)
        day = D(2027, 12, 14)
        self.assertEqual({_sport(s) for s in _on(base, day)}, {"bike", "swim"})
        plan = self._with(GOLDEN["G13"]["inputs"], O("rest", date=day))
        self.assertEqual(plan["overrides"], {"applied": [{"kind": "rest", "date": "2027-12-14"}], "refused": []})
        self.assertEqual(_on(plan, day), [])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertNeverRaises(base, plan)
        self.assertEqual([o.kind for o in plan["_check"]["ctx"].applied_overrides], ["rest"])

    def test_each_override_goes_to_its_sport(self):
        base = build("G13", what_if_runs=False)
        g = GOLDEN["G13"]["inputs"]
        cases = [
            (O("rest", date=D(2027, 12, 14), sport="swim"), "applied", {"bike"}),
            (O("easy", date=D(2027, 12, 14)), "applied", None),  # the day's hard session: the sweet-spot ride
            (O("cap_week_km", week_start=D(2027, 12, 13), m=2500), "applied", None),  # m: the swims
            (O("cap_long", date=D(2027, 12, 19), km=6.0), "applied", None),  # Sunday's long run
            # a run and a ride that day (Wednesday; until rules v5's fewer, longer easy runs in a triathlon's week,
            # decision 4, Saturday the 18th had an easy run beside the long ride too)
            (O("cap_km", date=D(2027, 12, 15)), "sport_required", None),
            (O("cap_week_km", week_start=D(2027, 12, 13)), "sport_required", None),
            (O("rest", date=D(2027, 12, 18), sport="swim"), "no_session_that_day", None),
            (O("move", key="20271219-run", date=D(2027, 12, 15)), "one_run_per_day", None),
            (O("cap_km", key="20271215-bike", km=3.0), "unit", None),
            (O("rest", date=D(2027, 12, 16), sport="row"), None, None),
        ]
        for edit, want, left in cases:
            with self.subTest(edit=edit.echo()):
                if want is None:
                    with self.assertRaises(pe.PlanError):
                        self._with(g, edit)
                    continue
                plan = self._with(g, edit)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertNeverRaises(base, plan)
                if want == "applied":
                    self.assertEqual(plan["overrides"]["applied"], [edit.echo()])
                else:
                    self.assertEqual(plan["overrides"]["refused"][0]["rule"], want)
                    self.assertEqual(plan["weeks"], base["weeks"])  # refused: the plan as built
                if left is not None:
                    self.assertEqual({_sport(s) for s in _on(plan, edit.date)}, left)
        easy = self._with(g, O("easy", date=D(2027, 12, 14)))
        self.assertEqual([s["role"] for s in _on(easy, D(2027, 12, 14)) if _sport(s) == "bike"], ["easy"])

    def test_a_move_by_key_keeps_the_week(self):
        base = _build(RUN_BIKE)
        week = next(w for w in base["weeks"] if w["kind"] == "normal" and w["week"] > 2)
        moved = None
        for s in week["sessions"]:
            if s["role"] != "easy":
                continue
            for d in range(7):
                day = D.fromisoformat(week["start"]) + dt.timedelta(days=d)
                plan = self._with(RUN_BIKE, O("move", key=s["key"], date=day))
                if plan["overrides"]["applied"]:
                    moved = (s, day, plan)
                    break
            if moved:
                break
        self.assertIsNotNone(moved)
        s, day, plan = moved
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        got = next(x for x in sessions(plan) if x["key"] == s["key"])
        self.assertEqual(got["date"], day.isoformat())
        self.assertNeverRaises(base, plan)

    def test_a_brick_rest(self):
        base = build("G13", what_if_runs=False)
        brick = next(s for s in sessions(base) if s.get("brick"))
        day = D.fromisoformat(brick["date"])
        g = GOLDEN["G13"]["inputs"]
        for edit, left in (
            (O("rest", date=day), set()),
            (O("rest", date=day, sport="run"), {"bike"}),
            (O("rest", date=day, sport="bike"), set()),
        ):
            with self.subTest(edit=edit.echo()):
                plan = self._with(g, edit)
                self.assertEqual(plan["overrides"]["applied"], [edit.echo()])
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertEqual({_sport(s) for s in _on(plan, day)} - {"swim"}, left)
                self.assertFalse(any(s.get("brick") for s in _on(plan, day)))
                self.assertNeverRaises(base, plan)
        plan = self._with(g, O("move", key=brick["key"], date=day + dt.timedelta(days=1)))
        self.assertEqual(plan["overrides"]["refused"][0]["rule"], "brick_session")

    def test_overrides_in_a_run_and_bike_plan(self):
        base = _build(RUN_BIKE)
        week = next(w for w in base["weeks"] if w["kind"] == "normal" and w["week"] > 2)
        start = D.fromisoformat(week["start"])
        plan = self._with(
            RUN_BIKE,
            O("cap_week_km", week_start=start, minutes=60),
            O("cap_week_km", week_start=start, km=10.0),
            O("swap", date=start, date_b=start),
        )
        self.assertEqual([x["kind"] for x in plan["overrides"]["applied"]], ["cap_week_km", "cap_week_km"])
        self.assertEqual(plan["overrides"]["refused"][0]["rule"], "two_dates_required")
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        got = next(w for w in plan["weeks"] if w["start"] == week["start"])
        self.assertLessEqual(got["sports"]["bike"]["planned"], 60)
        self.assertLessEqual(got["planned_km"], 10.0)
        self.assertNeverRaises(base, plan)
        swim = self._with(RUN_BIKE, O("cap_week_km", week_start=start, m=1000))
        self.assertEqual(swim["overrides"]["refused"][0]["rule"], "not_for_sport")


class MultisportWhatIf(unittest.TestCase):
    def test_a_triathlon_has_a_quality_variant_per_sport(self):
        plan = build("G13")
        names = [v["variant"] for v in plan["what_if"]]
        # bike_quality_2 fits since the long run went to Sunday (plan_tri's long_pair): a second quality ride a week;
        # quality_per_week_2 and swim_quality_2 are counts given (quality_given, F5), so they are kept and fit
        self.assertEqual(
            names,
            [
                "quality_per_week_0",
                "quality_per_week_2",
                "bike_quality_0",
                "bike_quality_2",
                "swim_quality_0",
                "swim_quality_2",
            ],
        )
        self.assertEqual(plan["what_if"][1]["quality"], {"bike": 1, "run": 2, "swim": 1})
        for v in plan["what_if"]:
            self.assertTrue(v["invariants_ok"], v["variant"])
            self.assertEqual(set(v["by_sport"]), {"run", "bike", "swim"})
            self.assertEqual(v["by_sport"]["bike"]["unit"], "min")
        # a triathlon's goal shapes no session: no goal variants
        goal = _build(dataclasses.replace(GOLDEN["G13"]["inputs"], goal_time_s=5400), what_if_runs=True)
        self.assertEqual([v["variant"] for v in goal["what_if"]], names)

    def test_a_run_race_with_rides_has_goal_variants(self):
        plan = _build(RUN_BIKE, what_if_runs=True)
        names = [v["variant"] for v in plan["what_if"]]
        self.assertEqual(names[:2], ["goal_minus_5min", "goal_plus_5min"])
        self.assertIn("bike_quality_0", names)
        self.assertIn("quality_per_week_1", names)
        # 2 quality runs, 2 quality rides and 2 long sessions fit no week (one hard day apart): the supporting
        # ride's long session yields and the race's second quality run steps down; then (rules v5, the owner's
        # decision) one of the two quality rides given, so the race's own sport keeps one quality run a week.
        # Before v5 the given count stayed and the build weeks had no quality run at all
        self.assertIn("bike_quality_2", names)
        two = _build(dataclasses.replace(RUN_BIKE, bike_quality=2))
        self.assertTrue(two["invariants"]["ok"], two["invariants"]["failed"])
        dropped = {
            (w["id"], w["detail"].split(" session")[0].split()[-1])
            for w in two["warnings"]
            if w["id"] in ("long_dropped", "quality_reduced")
        }
        self.assertEqual(dropped, {("long_dropped", "bike"), ("quality_reduced", "quality")})
        said = [w["detail"] for w in two["warnings"] if w["id"] == "quality_reduced"]
        self.assertTrue(any("one run quality" in d for d in said), said)
        self.assertTrue(any("one bike quality session fewer than the 2 bike_quality gives" in d for d in said), said)
        for w in two["weeks"]:
            if w["kind"] == "normal" and w["phase"] in ("build", "peak"):
                self.assertTrue(_quality(w, "run"), w["start"])
        self.assertTrue(all(v["invariants_ok"] for v in plan["what_if"]))
        self.assertEqual(plan["what_if"][0]["goal_time"], "1:40:00")

    def test_a_variant_that_is_the_base_plan_again_is_left_out(self):
        # app test 6.6: a 70.3 listed variants with no change at all; one whose weeks, verdict and warnings are the
        # base plan's is left out (pe.what_if_unchanged), one that changes a session stays
        import copy
        from unittest import mock

        base = build("G13", what_if_runs=False)
        inputs, snap = GOLDEN["G13"]["inputs"], GOLDEN["G13"]["snapshot"]
        with mock.patch.object(pe, "build_plan", return_value=base):
            self.assertEqual(pm.what_if_combined(inputs, snap, base), [])
        other = copy.deepcopy(base)
        other["weeks"][3]["sessions"].pop()
        with open(golden_path("G13"), encoding="ascii") as fh:
            names = [v["variant"] for v in json.load(fh)["plan"]["what_if"]]
        with mock.patch.object(pe, "build_plan", return_value=other):
            self.assertEqual([v["variant"] for v in pm.what_if_combined(inputs, snap, base)], names)

    def test_what_if_is_not_hashed(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                a, b = build(name), build(name, what_if_runs=False)
                self.assertTrue(a["what_if"])
                self.assertEqual(b["what_if"], [])
                self.assertEqual((a["weeks"], a["content_hash"]), (b["weeks"], b["content_hash"]))


class ReviewRepros120(unittest.TestCase):
    """The 1.2.0 review's multisport findings, each from its repro."""

    def test_custom_legs_with_a_short_bike_leg_build(self):
        # F4: custom legs accept a bike leg of 5-200 km; one under 20 km follows a 20 km ride's rules, the race keeps
        # its own legs (before: refused with the bike A race's distance_km bounds, an argument never given)
        snap = pm.sample_snapshot(D(2026, 11, 25), [30] * 8, [5] * 8, [4000] * 8)
        for legs in (
            (400.0, 10000.0, 2500.0),
            (1000.0, 18000.0, 4000.0),
            (1500.0, 15000.0, 10000.0),
            (200.0, 5000.0, 1000.0),
        ):
            with self.subTest(legs=legs):
                inputs = pe.PlanInputs(race_date=D(2027, 5, 16), sport="tri", race_distance="custom", legs_m=legs)
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertEqual(
                    pe.plan_answer(plan)["race"]["legs"],
                    {"swim_m": int(legs[0]), "bike_km": legs[1] / 1000.0, "run_km": legs[2] / 1000.0},
                )
        inputs = pt.plan_inputs(D(2026, 11, 25), "2027-05-16", sport="tri", legs="1,18,4")
        self.assertEqual(inputs.legs_m, (1000.0, 18000.0, 4000.0))

    def test_a_run_race_with_rides_keeps_its_quality_runs_and_sunday_long_run(self):
        # F1: the race's own sport keeps its quality sessions and long-run day; the supporting rides yield first
        # (their quality ride steps down, then the long ride drops). Before: the long ride took Saturday, the long
        # run went to Tuesday and every quality run was cut before the ride's one session.
        snap = pm.sample_snapshot(D(2026, 11, 25), [40, 42, 38, 44, 40, 45, 42, 44], [2] * 8, [0] * 8)
        hard = ("threshold", "intervals", "mp", "race_pace")

        def runs(plan):
            out = [
                (s["date"], s["role"])
                for s in sessions(plan)
                if s.get("sport", "run") == "run" and (s["role"] in hard or s["role"] == "long")
            ]
            return out, {D.fromisoformat(d).weekday() for d, role in out if role == "long"}

        for dist, rest in (
            ("marathon", (0, 4)),
            ("half", (0, 4)),
            ("10k", (0, 4)),
            ("marathon", (0,)),
            ("half", (1, 4)),
        ):
            with self.subTest(race=dist, rest=rest):
                days = tuple(d for d in range(7) if d not in rest)
                alone = pe.PlanInputs(race_date=D(2027, 4, 18), race_distance=dist, rest_days=rest, run_days=days)
                both = dataclasses.replace(alone, plan_sports=("run", "bike"))
                a = pe.plan_answer(pe.build_plan(alone, snap, what_if_runs=False))
                b = pe.plan_answer(pe.build_plan(both, snap, what_if_runs=False))
                self.assertTrue(b["invariants"]["ok"], b["invariants"]["failed"])
                self.assertEqual(runs(b), runs(a))
                self.assertEqual(runs(b)[1], {6})
                self.assertTrue(any(w["id"] == "long_dropped" and "long bike" in w["detail"] for w in b["warnings"]))
        # a bike race with runs: the same for the rides
        bike = pe.PlanInputs(race_date=D(2027, 4, 18), sport="bike", race_distance="custom", distance_m=160000.0)
        a = pe.plan_answer(pe.build_plan(bike, snap, what_if_runs=False))
        b = pe.plan_answer(
            pe.build_plan(dataclasses.replace(bike, plan_sports=("bike", "run")), snap, what_if_runs=False)
        )

        def rides(plan):
            return [(s["date"], s["role"]) for s in sessions(plan) if s.get("sport") == "bike" and s["hard_or_long"]]

        self.assertTrue(b["invariants"]["ok"], b["invariants"]["failed"])
        self.assertEqual(rides(b), rides(a))

    def test_a_default_triathlon_with_a_long_swim_keeps_a_quality_run(self):
        # F6: with the defaults (rest Monday and Friday, swims Tuesday, Thursday and the weekend) the long swim took
        # Tuesday or Thursday, so only one land quality session fit and every quality run stepped down (70.3 and
        # full: no threshold run in 27 weeks). The long swim now shares a land quality session's day when nothing
        # fits otherwise, and the week is the documented one: the quality ride and the long swim Tuesday, the
        # quality run Thursday, the long ride Saturday, the long run Sunday; the quality swim steps down.
        snap = pm.sample_snapshot(D(2026, 11, 25), [35, 38, 36, 40, 37, 39, 38, 40], [6] * 8, [6000] * 8)
        for preset in ("olympic", "70.3", "full"):
            with self.subTest(preset=preset):
                inputs = pe.PlanInputs(race_date=D(2027, 6, 6), sport="tri", race_distance=preset, tri_preset=preset)
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                quality_runs = [
                    s
                    for s in sessions(plan)
                    if s.get("sport", "run") == "run" and s["hard_or_long"] and s["role"] not in ("long", "race")
                ]
                self.assertGreaterEqual(len(quality_runs), 8)
                self.assertTrue(all(D.fromisoformat(s["date"]).weekday() == 3 for s in quality_runs))
                shared = [
                    d
                    for d in {s["date"] for s in sessions(plan)}
                    if pm._swim_shared(
                        [
                            pe.Session(
                                x["key"],
                                D.fromisoformat(x["date"]),
                                x["role"],
                                pe.Meters(0.0),
                                (),
                                sport=x.get("sport", "run"),
                            )
                            for x in sessions(plan)
                            if x["date"] == d and x["hard_or_long"]
                        ],
                        D.fromisoformat(d),
                        set(),
                    )
                ]
                self.assertTrue(shared)
                self.assertTrue(all(D.fromisoformat(d).weekday() == 1 for d in shared))
                self.assertTrue(any(w["id"] == "quality_reduced" and "swim" in w["detail"] for w in plan["warnings"]))

    def test_the_long_pair_is_a_ride_then_a_run(self):
        # F3: the long ride and the long run on adjacent days only as the ride, then the run the day after. Before,
        # either order passed the layout and the invariant: a 70.3 with Tuesday's rest got Friday's long run, then
        # Saturday's 3 h long ride (with its brick run in build weeks), two days of running load in a row.
        snap = pm.sample_snapshot(D(2026, 11, 25), [35, 38, 36, 40, 37, 39, 38, 40], [6] * 8, [6000] * 8)
        for rest in ((1,), (0, 2), (3,)):
            with self.subTest(rest=rest):
                inputs = pe.PlanInputs(
                    race_date=D(2027, 6, 27),
                    sport="tri",
                    race_distance="70.3",
                    tri_preset="70.3",
                    rest_days=rest,
                    run_days=tuple(d for d in range(7) if d not in rest),
                )
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                longs = {
                    (D.fromisoformat(s["date"]), s.get("sport", "run")) for s in sessions(plan) if s["role"] == "long"
                }
                for day, sport in longs:
                    if sport == "run":
                        self.assertNotIn((day + dt.timedelta(days=1), "bike"), longs, day)
        fri, sat = D(2028, 1, 7), D(2028, 1, 8)
        run = pe.Session(pe.session_key(fri), fri, "long", pe.Meters(18000.0), ())
        ride = pb.make_ride(pe.session_key(sat, "bike"), sat, "long", 10800.0)
        self.assertEqual(pm._long_pairs(GOLDEN["G13"]["inputs"], [run, ride], {}), set())
        spec = plan_tri.WeekSpec(D(2028, 1, 3), ("bike", "run"), long_pair=True)
        self.assertNotEqual(plan_tri.layout_problems(spec, plan_tri.WeekLayout({"run": 4, "bike": 5}, {}, None)), [])
        self.assertEqual(plan_tri.layout_problems(spec, plan_tri.WeekLayout({"bike": 5, "run": 6}, {}, None)), [])

    def test_a_stored_plan_rebuilt_late_in_the_week(self):
        # TW-2: a stored multisport plan rebuilt on Thursday to Saturday plans what still fits in the days left
        # after today (before: PlanError no_week_layout, "Invalid input" for plan_preview, though a new plan built)
        for name, days in (("G16", (8, 9, 10)), ("G13", (10,))):
            case = GOLDEN[name]
            first = pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False))
            first["basis"] = {}
            prior = json.loads(json.dumps(first))
            for k in days:
                today = case["snapshot"].today + dt.timedelta(days=k)
                with self.subTest(plan=name, today=today.strftime("%a %Y-%m-%d")):
                    snap = dataclasses.replace(case["snapshot"], today=today)
                    plan = pe.build_plan(
                        case["inputs"], snap, what_if_runs=False, born=pt.plan_born(prior), history=prior
                    )
                    self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                    week = plan["weeks"][0]
                    self.assertLessEqual(D.fromisoformat(week["start"]), today)
                    # the layout's long and quality sessions only on the days left after today
                    self.assertTrue(
                        all(D.fromisoformat(s["date"]) > today for s in week["sessions"] if s["hard_or_long"])
                    )
                    dropped = [
                        w
                        for w in plan["warnings"]
                        if w["id"] in ("long_dropped", "quality_reduced") and w["detail"].startswith("this week ")
                    ]
                    self.assertTrue(dropped)
                    self.assertTrue(all(w["dates"] == [week["start"]] for w in dropped))

    def test_the_combined_cap_never_cuts_a_long_run_under_the_run_planners_floor(self):
        # found by the merged fix-rev-run's long_cap check (no long run under the 4 km easy minimum) in the CI property
        # example: the combined cap cut a 10K's 6 km long run in a B race week to 3.6 km. Its run floor lacked the run
        # planner's own (acwr_long_floor_m, 12 km for a 10K): a long run that short is now left as it is
        snap = pm.sample_snapshot(D(2027, 11, 24), [20, 22, 21, 24, 22, 25, 23, 24], [0] * 8, [0] * 8, loads=True)
        inputs = pe.PlanInputs(
            race_date=D(2028, 1, 17),
            race_distance="10k",
            run_days=tuple(range(7)),
            rest_days=(),
            plan_sports=("bike", "run"),
            b_races=(pe.BRace(D(2027, 12, 2), "run"), pe.BRace(D(2027, 12, 21), "tri_olympic")),
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse([c for c in plan["acwr"]["cuts"] if "run long" in c["detail"]])

    def test_a_quality_count_given_equal_to_the_default_is_kept(self):
        # F5: quality_per_week 2 or swim_quality 2 given in a plan of several sports is kept (quality_given), never
        # read as "not given" and stepped down to the coordinator's default (before: 1 a week, no warning of it)
        case = GOLDEN["G13"]
        given = dataclasses.replace(case["inputs"], quality_given=("run",))
        self.assertEqual((pm._defaulted(case["inputs"])["run"], pm._defaulted(given)["run"]), (True, False))
        plan = pe.build_plan(given, case["snapshot"], what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(plan["inputs"]["quality_given"], ["run"])

        def quality_runs(p):
            return sum(
                1 for s in sessions(p) if s.get("sport", "run") == "run" and s["role"] in ("threshold", "intervals")
            )

        self.assertGreater(quality_runs(plan), quality_runs(build("G13", what_if_runs=False)))
        # the review's 70.3: two quality swims do not fit, so the plan fails instead of quietly planning fewer
        snap = pm.sample_snapshot(D(2026, 11, 25), [35, 38, 36, 40, 37, 39, 38, 40], [6] * 8, [6000] * 8)
        tri = pe.PlanInputs(
            race_date=D(2027, 6, 27), sport="tri", race_distance="70.3", tri_preset="70.3", quality_given=("swim",)
        )
        with self.assertRaisesRegex(pe.PlanError, "no_week_layout"):
            pe.build_plan(tri, snap, what_if_runs=False)
        for bad in (
            dataclasses.replace(tri, quality_given=("bike",)),
            dataclasses.replace(tri, quality_given=("run", "run")),
            dataclasses.replace(RUN_BIKE, quality_given=("swim",)),
            pe.PlanInputs(race_date=D(2028, 4, 23), quality_given=("run",)),
        ):
            with (
                self.subTest(given=bad.quality_given, sports=bad.sports),
                self.assertRaisesRegex(pe.PlanError, "quality_given is for a plan of several sports"),
            ):
                pe.check_inputs(bad)
        today = D(2026, 11, 25)
        tools = pt.plan_inputs(
            today, "2027-06-27", sport="tri", tri_preset="70.3", quality_per_week=2, swim_quality="2"
        )
        self.assertEqual(tools.quality_given, ("run", "swim"))
        self.assertEqual(tools.echo()["swim_quality"], 2)
        self.assertEqual(pt.plan_inputs(today, "2027-06-27", sport="tri", tri_preset="70.3").quality_given, ())
        # a plan of one sport is unchanged: 2 given is the default
        self.assertEqual(pt.plan_inputs(today, "2027-06-27", quality_per_week=2), pt.plan_inputs(today, "2027-06-27"))


class ReReviewRepros120(unittest.TestCase):
    """The 1.2.0 re-review's multisport findings, each on a fixed case (CI: a handful of builds)."""

    SNAP = pm.sample_snapshot(D(2026, 11, 25), [20] * 8, [3] * 8, [2000] * 8)

    def test_a_monday_long_run_beside_rides_keeps_its_day(self):
        # RR-RUN-3 / MS-4: a run race with rides and long_run_day mon failed no_week_layout at week 2 (the
        # supporting long ride drifted to Sunday, the day before next week's pinned long run). Now this week's
        # Sunday stays clear for next Monday's long run; the long ride yields (long_dropped) when no other day fits
        for dist, sports, rest in (("10k", ("run", "bike"), ()), ("marathon", ("run", "bike", "swim"), (3,))):
            with self.subTest(dist=dist, sports=sports, rest=rest):
                inputs = pe.PlanInputs(
                    race_date=D(2027, 6, 9),
                    race_distance=dist,
                    rest_days=rest,
                    long_run_day=0,
                    run_days=tuple(d for d in range(7) if d not in rest),
                    plan_sports=sports,
                )
                plan = pe.build_plan(inputs, self.SNAP, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                longs = [s for s in sessions(plan) if s["role"] == "long" and _sport(s) == "run"]
                self.assertTrue(longs)
                self.assertEqual({s["weekday"] for s in longs}, {"mon"})

    def test_the_race_long_session_takes_another_day_before_the_plan_fails(self):
        # the documented fallback: a hard club ride on the Sunday before week 1 leaves its Monday no long run, so
        # that week's long run takes another day (warning long_day_moved), never Sunday (next Monday's), and
        # the weeks after keep Monday; before, the plan failed no_week_layout
        snap = dataclasses.replace(
            self.SNAP, fixed=(pe.FixedSession(D(2026, 11, 29), "bike", hard=True, minutes=120.0),)
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 6, 9),
            race_distance="10k",
            long_run_day=0,
            rest_days=(),
            run_days=tuple(range(7)),
            plan_sports=("run", "bike"),
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        longs = {s["date"]: s["weekday"] for s in sessions(plan) if s["role"] == "long" and _sport(s) == "run"}
        week1 = [day for day in longs if "2026-11-30" <= day <= "2026-12-06"]
        self.assertEqual(len(week1), 1)
        self.assertNotIn(longs[week1[0]], ("mon", "sun"))
        self.assertEqual({d for day, d in longs.items() if day > "2026-12-06"}, {"mon"})
        # the run's (1.2.3: the supporting long ride off its usual Saturday is said apart)
        moved = [w for w in plan["warnings"] if w["id"] == "long_day_moved" and "long run" in w["detail"]]
        self.assertEqual([w["dates"] for w in moved], [["2026-11-30"]])

    def test_a_three_day_triathlon_with_a_saturday_brick_builds(self):
        # RR-RUN-3: Tuesday, Friday and Saturday with brick_day sat failed "no day fits the long swim" once the long
        # pair became one-way: the brick week now takes the long ride (and brick) on another day, the long run
        # the day after it
        snap = pm.sample_snapshot(D(2026, 11, 27), [25] * 8, [4] * 8, [3000] * 8)
        inputs = pe.PlanInputs(
            race_date=D(2027, 6, 12),
            sport="tri",
            race_distance="olympic",
            tri_preset="olympic",
            run_days=(1, 4, 5),
            rest_days=(0, 2, 3, 6),
            brick_day=5,
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("long_day_moved", {w["id"] for w in plan["warnings"]})
        self.assertTrue(any(s["key"].endswith("-brick") for s in sessions(plan)))

    def test_a_long_run_the_day_before_the_long_ride_when_asked(self):
        # MS-3: long_run_day sat with long_ride_day sun (or brick_day sun) failed no_week_layout after the long pair
        # became one-way. The days the athlete chose are kept, with a plain warning; the default stays a ride, then
        # a run (test_the_long_pair_is_a_ride_then_a_run)
        snap = pm.sample_snapshot(D(2026, 11, 25), RUN_KM, BIKE_H, [3000] * 8)
        for preset, kw in (
            ("70.3", {"long_ride_day": 6, "rest_days": (0,)}),
            ("olympic", {"brick_day": 6, "rest_days": (0, 4)}),
        ):
            with self.subTest(preset=preset, kw=kw):
                rest = kw["rest_days"]
                inputs = pe.PlanInputs(
                    race_date=D(2027, 5, 16),
                    sport="tri",
                    race_distance=preset,
                    tri_preset=preset,
                    long_run_day=5,
                    run_days=tuple(d for d in range(7) if d not in rest),
                    **kw,
                )
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                warned = [w for w in plan["warnings"] if w["id"] == "long_run_before_ride"]
                self.assertEqual(len(warned), 1)
                week = next(w for w in plan["weeks"] if w["start"] == warned[0]["dates"][0])
                longs = {_sport(s): s["weekday"] for s in week["sessions"] if s["role"] == "long"}
                self.assertEqual((longs["run"], longs["bike"]), ("sat", "sun"))
        spec = plan_tri.WeekSpec(D(2028, 1, 3), ("bike", "run"), long_pair=True, run_ride_pair=True)
        self.assertEqual(plan_tri.layout_problems(spec, plan_tri.WeekLayout({"run": 5, "bike": 6}, {}, None)), [])
        given = pe.PlanInputs(
            race_date=D(2028, 6, 1),
            sport="tri",
            race_distance="70.3",
            tri_preset="70.3",
            long_run_day=4,
            long_ride_day=5,
        )
        fri, sat = D(2028, 1, 7), D(2028, 1, 8)
        run = pe.Session(pe.session_key(fri), fri, "long", pe.Meters(18000.0), ())
        ride = pb.make_ride(pe.session_key(sat, "bike"), sat, "long", 10800.0)
        self.assertEqual(pm._long_pairs(given, [run, ride], {}), {(fri, sat)})
        self.assertEqual(pm._long_pairs(dataclasses.replace(given, long_ride_day=None), [run, ride], {}), set())

    def test_no_swim_of_a_new_swimmer_is_longer_than_the_week_long_swim(self):
        # MS-5: a full-distance triathlete with no swim history got a 4100 m threshold swim (98 min) beside a
        # 2800 m long swim (the cap was the long-swim cap, 4180 m). A swimmer with no longer recent swim now gets
        # no other swim beyond the week's long swim; the week's metres held back count as placed for the chain
        snap = pm.sample_snapshot(D(2026, 11, 25), [15] * 8, [2] * 8, [0] * 8, loads=False)
        inputs = pe.PlanInputs(
            race_date=D(2027, 6, 27),
            sport="tri",
            race_distance="full",
            tri_preset="full",
            rest_days=(6,),
            run_days=(0, 1, 2, 3, 4, 5),
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        longest = 0
        for w in plan["weeks"]:
            swims = [s for s in w["sessions"] if _sport(s) == "swim" and s["role"] != "race"]
            long_m = max((s["m"] for s in swims if s["role"] == "long"), default=0)
            longest = max(longest, long_m)
            if long_m:
                self.assertLessEqual(max((s["m"] for s in swims if s["role"] != "long"), default=0), long_m, w["start"])
        self.assertGreaterEqual(longest, 3000)  # the long swims still grow to the peak (no collapse)


# --- 1.2.0 app test: bike and triathlon plans that never built up --------------------------------------------

APP_TODAY = D(2027, 11, 28)  # a Sunday: week 1 starts tomorrow


def _w1_calendar(*items):
    """Calendar sessions of the week after APP_TODAY: (weekday, sport, minutes, hard, long)."""
    w1 = APP_TODAY + dt.timedelta(days=1)
    return tuple(pe.FixedSession(w1 + dt.timedelta(days=d), sp, hard, long, mins) for d, sp, mins, hard, long in items)


class AcwrCutRunKm(unittest.TestCase):
    """C12: a plan of several sports' acwr_cut gave a run's cut in metres ("5000 -> 4000 m"); km, as the sessions
    and a runs-only plan say."""

    def test_a_run_cut_reads_in_km(self):
        plan = build("G14", what_if_runs=False)
        runs = [w["detail"] for w in plan["warnings"] if w["id"] == "acwr_cut" and ": run " in w["detail"]]
        self.assertTrue(runs)
        for d in runs:
            self.assertRegex(d, r"run \w+ \d{4}-\d\d-\d\d \d+\.\d -> \d+\.\d km")


class AppTest120(unittest.TestCase):
    """Fictional athletes with the shapes the 1.2.0 app test found on a real account: a week 1 the calendar fills
    (four runs, a ride and two swims), a longest ride already past 0.45 of the week, swims of about 5 km a week."""

    TODAY = APP_TODAY
    CAL = _w1_calendar(
        (0, "run", 95.0, False, True),
        (1, "bike", 60.0, False, False),
        (1, "swim", None, False, True),
        (2, "run", 85.0, False, True),
        (3, "swim", None, False, True),
        (4, "run", 150.0, False, True),
        (5, "run", 40.0, False, False),
    )
    BIKE = pe.PlanInputs(
        race_date=D(2028, 4, 30),
        sport="bike",
        race_distance="custom",
        distance_m=110000.0,
        plan_sports=("bike",),
        bike_days=(1, 3, 5),
        long_ride_day=5,
    )

    def bike_plan(self, **kw):
        snap = pb.sample_snapshot(
            self.TODAY, [0.0, 4.6, 5.2, 3.6, 5.3, 2.8, 4.3, 4.0], 3.0, ftp_w=230, loads={}, fixed=self.CAL
        )
        return pe.build_plan(dataclasses.replace(self.BIKE, **kw), snap, what_if_runs=False)

    def tri_plan(self, **kw):
        cal = _w1_calendar((1, "swim", None, True, True), (3, "swim", None, False, True), (2, "run", 80.0, False, True))
        snap = pm.sample_snapshot(
            self.TODAY,
            [30, 34, 29, 36, 25, 33, 37, 32],
            [4.0, 4.6, 3.4, 5.0, 2.7, 4.1, 4.3, 3.9],
            [3000, 4200, 5200, 4400, 3600, 4900, 5100, 4600],
            fixed=cal,
        )
        inputs = pe.PlanInputs(race_date=D(2028, 6, 4), sport="tri", race_distance="70.3", tri_preset="70.3", **kw)
        return pe.build_plan(inputs, snap, what_if_runs=False)

    def test_a_week_one_the_calendar_fills_does_not_set_every_week_after(self):
        # the calendar took a ride day and left less than one easy ride: week 1 placed well under its target, and
        # every week after grew from it (one long ride a week for the whole plan, no quality ride)
        plan = self.bike_plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        normal = [w["sports"]["bike"] for w in plan["weeks"] if w["kind"] == "normal"]
        v0 = plan["start"]["bike_min0"]
        self.assertGreater(max(b["planned_min"] for b in normal), 1.3 * v0)
        self.assertLess(normal[0]["planned_min"], 0.7 * normal[0]["target_min"])  # the gutted week 1 stays
        builds = [w for w in plan["weeks"] if w["kind"] == "normal" and w["phase"] == "build"]
        self.assertTrue(all(any(s["role"] in pb.QUALITY_ROLES for s in w["sessions"]) for w in builds))

    def test_the_long_ride_builds_toward_the_event(self):
        plan = self.bike_plan()
        longest = plan["start"]["longest_ride_8w_min"]
        longs = [w["sports"]["bike"]["long_min"] for w in plan["weeks"] if w["kind"] == "normal"]
        self.assertGreaterEqual(max(x for x in longs if x), longest + 40)
        self.assertLessEqual(max(x for x in longs if x), plan["race"]["event_minutes"])
        for w in plan["weeks"]:  # rule 3: 20 min a week at most, and within 0.60 of the week
            b = w["sports"]["bike"]
            if w["kind"] == "normal" and b["long_min"]:
                self.assertLessEqual(b["long_min"], max(0.60 * b["target_min"], longest) + 5)

    def test_a_long_ride_with_no_day_is_said(self):
        # release review RL-5: week 1's Saturday (the long-ride day) is next to the calendar's long run on Friday
        # and the other long-day options are no ride days, so every long-ride attempt failed and place_week fell
        # through to no long ride, no quality ride and no warning
        plan = self.bike_plan()
        week = next(w for w in plan["weeks"] if w["week"] == 1)
        self.assertIsNone(week["sports"]["bike"]["long_min"])
        dated = {x["id"] for x in plan["warnings"] if week["start"] in x["dates"]}
        self.assertIn("long_dropped", dated)

    def test_three_ride_days_full_of_hard_rides_say_so(self):
        # two quality rides are given here: since rules v5 three ride days default to one (test_plan_engine_122)
        plan = self.bike_plan(bike_quality=2)
        capped = [w for w in plan["warnings"] if w["id"] == "volume_capped" and "every ride day" in w["detail"]]
        self.assertTrue(capped)
        self.assertIn("quality_shortened", {w["id"] for w in plan["warnings"]})

    def test_a_triathlon_swims_near_its_history_with_quality(self):
        plan = self.tri_plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("quality_said", plan["invariants"]["checked"])
        v0 = plan["start"]["swim_m0"]
        # (C1: the calendar's swims count toward week 1, and their load has the cap cut week 2's swims: acwr_cut)
        cut = {d for x in plan["warnings"] if x["id"] == "acwr_cut" and "swim" in x["detail"] for d in x["dates"]}
        normal = [w for w in plan["weeks"] if w["kind"] == "normal" and w["start"] not in cut][1:]
        self.assertGreaterEqual(min(w["sports"]["swim"]["planned"] for w in normal), 0.78 * v0)
        # the default swim days hold no day for a quality swim beside the long swim, a quality ride and run and the
        # brick (one hard session a day): it steps down first (the ladder), said by quality_reduced
        reduced = next(w for w in plan["warnings"] if w["id"] == "quality_reduced" and " swim " in w["detail"])
        self.assertTrue(reduced["dates"])

    def test_a_triathlon_says_what_holds_its_ceilings(self):
        plan = self.tri_plan()
        capped = {w["detail"].split(" held")[0]: w["detail"] for w in plan["warnings"] if w["id"] == "peak_capped"}
        self.assertTrue(capped)
        for detail in capped.values():
            self.assertIn("70.3 preset", detail)
            self.assertNotIn("the larger of", detail)

    def test_brick_weeks_give_the_run_and_the_swim_quality_session_turns(self):
        # the app test's 70.3 had no hard run in 13 weeks (every brick week gave its run quality to the brick run);
        # keeping it (fix a) then took the quality swim from every build week: with the default days a build week
        # holds a quality run or a quality swim beside the long sessions, the quality ride and the brick, not both
        # (Tuesday the long swim and the quality ride, Thursday one hard session, Saturday the brick, Sunday the
        # long run; Wednesday is no swim day and next to both land days). They now take turns.
        plan = self.tri_plan()
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        mp = plan["_check"]["multi"]
        bricks = [w for w in plan["weeks"] if D.fromisoformat(w["start"]) in mp.layout.brick_min]
        self.assertGreaterEqual(len(bricks), 10)
        with_run = [w for w in bricks if _quality(w, "run")]
        with_swim = [w for w in bricks if _quality(w, "swim")]
        self.assertGreaterEqual(len(with_run), len(bricks) // 2 - 1)
        self.assertGreaterEqual(len(with_swim), len(bricks) // 2 - 1)
        for week in bricks:  # one of the two in each, never both (no layout holds both)
            self.assertEqual(bool(_quality(week, "run")) + bool(_quality(week, "swim")), 1, week["start"])
        said = next(w for w in plan["warnings"] if w["id"] == "brick_run_quality")
        self.assertEqual(int(said["detail"].split()[0]), len(bricks) - len(with_run))
        self.assertIn(
            "the week held the run or the swim quality session, not both, and gave it to the swim, which "
            "had none the normal week before (they take turns)",
            said["detail"],
        )

    def test_a_brick_week_with_no_day_for_run_quality_says_so(self):
        # the brick on Thursday (with the long ride there): Wednesday and Friday are next to the brick, Saturday is
        # next to Sunday's long run (D5) and Tuesday holds the quality ride, so no day is left for a quality run
        plan = self.tri_plan(brick_day=3)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        mp = plan["_check"]["multi"]
        bricks = next(w for w in plan["warnings"] if w["id"] == "brick_run_quality")
        self.assertIn("nothing hard the day before or after the brick", bricks["detail"])
        self.assertEqual(len(mp.layout.brick_weeks), int(bricks["detail"].split()[0]))
        self.assertEqual(bricks["dates"], mp.layout.brick_weeks)  # every week it counts (live test B7)
        for start in mp.layout.brick_weeks:
            week = next(w for w in plan["weeks"] if w["start"] == start)
            self.assertFalse(any(s.get("sport") is None and s["role"] in pe.QUALITY_ROLES for s in week["sessions"]))
            self.assertIn(D.fromisoformat(start), mp.layout.brick_min)
        # a brick week's run quality is said there, not again in quality_reduced
        run_reduced = [
            d for w in plan["warnings"] if w["id"] == "quality_reduced" and " run " in w["detail"] for d in w["dates"]
        ]
        self.assertFalse(set(run_reduced) & set(mp.layout.brick_weeks))

    def test_quality_said_takes_a_rest_the_athlete_gave_as_the_reason(self):
        # G16's rest on a Tuesday took the week's quality ride once the brick week kept its quality run: the
        # applied override (overrides.applied) says why the week has no quality ride
        plan = self.tri_plan()
        week = next(w for w in plan["weeks"] if w["phase"] == "build" and w["kind"] == "normal")
        ride = next(s for s in week["sessions"] if s.get("sport") == "bike" and s["role"] in pb.QUALITY_ROLES)
        rested = self.tri_plan(overrides=(pe.Override("rest", date=D.fromisoformat(ride["date"])),))
        self.assertEqual(rested["overrides"]["applied"], [{"kind": "rest", "date": ride["date"]}])
        again = next(w for w in rested["weeks"] if w["start"] == week["start"])
        self.assertFalse(any(s.get("sport") == "bike" and s["role"] in pb.QUALITY_ROLES for s in again["sessions"]))
        self.assertTrue(rested["invariants"]["ok"], rested["invariants"]["failed"])

    def test_quality_said_fails_a_week_without_quality_and_no_word(self):
        plan = self.tri_plan(brick_day=3)
        mp = plan["_check"]["multi"]
        self.assertTrue(pm.quality_said(mp, plan["_check"]["weeks"], plan["warnings"])["ok"])
        mp.layout.brick_weeks.clear()
        silent = pm.quality_said(
            mp, plan["_check"]["weeks"], [w for w in plan["warnings"] if w["id"] != "brick_run_quality"]
        )
        self.assertFalse(silent["ok"])
        self.assertIn("no run quality session", silent["detail"])

    def test_growth_cap_fails_a_plan_that_never_reaches_its_start(self):
        weeks = [pe.Week(n, D(2028, 1, 3) + dt.timedelta(days=7 * n), "build", "normal") for n in range(1, 7)]
        normals = [(w, 180.0, True) for w in weeks]
        problems = pe.stalled_weeks(normals, 240.0, 420.0, [], "min", lambda w: False)
        self.assertEqual(len(problems), 1)
        self.assertIn("never reach the start", problems[0])
        said = [{"id": "volume_capped", "dates": [w.start.isoformat()]} for w in weeks]
        self.assertEqual(pe.stalled_weeks(normals, 240.0, 420.0, said, "min", lambda w: False), [])
        self.assertEqual(
            pe.stalled_weeks([(w, 220.0, True) for w in weeks], 240.0, 420.0, [], "min", lambda w: False), []
        )  # 0.9 x the start reached
        self.assertEqual(pe.stalled_weeks(normals[:3], 240.0, 420.0, [], "min", lambda w: False), [])

    def test_the_calendar_shows_in_the_preview(self):
        snap = pb.sample_snapshot(self.TODAY, [4.0] * 8, 2.5, ftp_w=210, fixed=self.CAL)
        rows = pt.calendar_window(snap, self.TODAY)
        self.assertEqual(len(rows), len(self.CAL))
        self.assertEqual(
            rows[0],
            {
                "date": "2027-11-29",
                "sport": "run",
                "minutes": 95,
                "km": None,
                "hard": False,
                "long": True,
                "hard_basis": "name",
            },
        )
        self.assertEqual(pt.calendar_window(snap, self.TODAY + dt.timedelta(days=14)), [])


class QualityDaysLost(unittest.TestCase):
    """Release review F1: the week layout never knew the blocked dates, so a single blocked day that held a
    triathlon's run or bike quality slot made the planner drop the session with no word, quality_said failed and
    the plan had no commit token (72 of 72 single-day blocks across the presets). A layout quality day under the
    last-quality gap before the race was dropped the same way. Fictional athletes."""

    SNAP = pm.sample_snapshot(D(2026, 11, 25), [30] * 8, [3] * 8, [3000] * 8)

    def olympic(self, **kw):
        return pe.build_plan(
            pe.PlanInputs(race_date=D(2027, 4, 25), sport="tri", race_distance="olympic", tri_preset="olympic", **kw),
            self.SNAP,
            what_if_runs=False,
        )

    def test_a_blocked_quality_day_moves_or_is_said(self):
        base = self.olympic()
        self.assertTrue(base["invariants"]["ok"], base["invariants"]["failed"])
        # a build week with a quality run and a quality ride (the brick weeks give the quality run and the quality
        # swim turns)
        week = next(
            w
            for w in base["weeks"]
            if w["week"] >= 9 and any(s.get("sport") is None and s["role"] in pe.QUALITY_ROLES for s in w["sessions"])
        )
        run_q = next(s for s in week["sessions"] if s.get("sport") is None and s["role"] in pe.QUALITY_ROLES)
        ride_q = next(s for s in week["sessions"] if s.get("sport") == "bike" and s["role"] in pb.QUALITY_ROLES)
        for day in (run_q["date"], ride_q["date"]):
            with self.subTest(blocked=day):
                plan = self.olympic(blocked_dates=(D.fromisoformat(day),))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertFalse([s for w in plan["weeks"] for s in w["sessions"] if s["date"] == day])
                again = next(w for w in plan["weeks"] if w["week"] == week["week"])
                mp = plan["_check"]["multi"]
                for sport, roles in ((None, pe.QUALITY_ROLES), ("bike", pb.QUALITY_ROLES)):
                    if any(s.get("sport") == sport and s["role"] in roles for s in again["sessions"]):
                        continue  # moved to another day of the week
                    name = sport or "run"
                    self.assertTrue(
                        again["start"] in mp.layout.blocked_reduced.get(name, ())
                        or (name == "run" and again["start"] in mp.layout.brick_weeks),
                        name,
                    )
                    said = [
                        w
                        for w in plan["warnings"]
                        if w["id"] in ("quality_reduced", "brick_run_quality") and again["start"] in w["dates"]
                    ]
                    self.assertTrue(said, name)

    def test_a_quality_day_too_close_to_the_race_is_said(self):
        # a 70.3 on a Monday: the layout's run quality day of the week before is the Saturday, two days out
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [45.0] * 8,
            [10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0],
            [7000.0] * 6 + [1400.0, 0.0],
            lt_pace_s=240,
            ftp_w=160,
            swim_pace_s=90,
            garmin_gap=0.1,
            fixed=(pe.FixedSession(D(2026, 11, 26), "swim", minutes=90.0), pe.FixedSession(D(2027, 1, 17), "run")),
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 1, 18),
            rest_days=(6,),
            run_days=(0, 1, 2, 3, 4, 5),
            long_run_day=2,
            sport="tri",
            race_distance="70.3",
            tri_preset="70.3",
            bike_days=(0, 2, 3),
            swim_days=(0, 2),
            long_swim_day=2,
            pool_length_m=25.0,
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        lost = next(w for w in plan["warnings"] if w["id"] == "quality_dropped")
        self.assertEqual(lost["dates"], ["2027-01-11", "2027-01-16"])
        self.assertIn("2027-01-16 is under 3 days before the race", lost["detail"])
        self.assertNotIn("ride", lost["detail"])  # quality_said tells the run's from the rides' by the text


class SupportingSportInRaceWeek(unittest.TestCase):
    """Release review RL-1: a half marathon with rides got its only quality ride of the plan, 3 x 3 min at 106-120%
    FTP, on the Thursday of the A race week (the supporting sport's one non-normal-week session, now that a short
    quality ride fits). A supporting sport plans no quality session in the A race week. A fictional runner who
    rides."""

    def test_no_supporting_quality_in_the_race_week(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [40] * 8, [3.0] * 8, [0] * 8)
        for sports, other in ((("run", "bike"), "bike"), (("run", "swim"), "swim")):
            with self.subTest(sports=sports):
                plan = pe.build_plan(
                    pe.PlanInputs(race_date=D(2027, 3, 14), race_distance="half", plan_sports=sports),
                    snap,
                    what_if_runs=False,
                )
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                race = next(w for w in plan["weeks"] if w["kind"] == "race")
                roles = pm.QUALITY_OF[other]
                self.assertFalse([s for s in race["sessions"] if s.get("sport") == other and s["role"] in roles])
                self.assertTrue([s for s in race["sessions"] if s.get("sport") is None and s["role"] != "race"])


class CappedWeekSaysItsQuality(unittest.TestCase):
    """The multisport Hypothesis property found it (1.2.0 release review checks): a triathlon's build week capped
    with cap_week_km at 3 km (the runs) holds no run quality session, and quality_said failed the plan: no warning
    said why. The athlete's applied edit says why, as an applied rest or easy edit does."""

    def test_a_capped_run_week_without_quality_passes(self):
        case = GOLDEN["G13"]
        edit = pe.Override("cap_week_km", week_start=D(2028, 1, 3), km=3.0)
        plan = pe.build_plan(
            dataclasses.replace(case["inputs"], overrides=(edit,)), case["snapshot"], what_if_runs=False
        )
        self.assertEqual(plan["overrides"]["applied"], [edit.echo()])
        week = next(w for w in plan["weeks"] if w["start"] == "2028-01-03")
        self.assertFalse([s for s in week["sessions"] if s.get("sport") is None and s["role"] in pm.QUALITY_OF["run"]])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class StridesTakeNoHardSlot(unittest.TestCase):
    """Release review RL-2: a 70.3 with quality_per_week=1 given, whose week 1 has hard calendar sessions on Mon,
    Wed and Fri, dropped all three long sessions to keep a run quality slot for that week's strides (no hard
    session; the run planner lays them on any free day). The default count kept the long ride and the long swim.
    A strides week now takes no hard layout slot. A fictional triathlete."""

    def test_a_given_count_keeps_the_long_sessions_of_a_strides_week(self):
        mon = D(2026, 11, 30)
        fixed = [
            pe.FixedSession(mon + dt.timedelta(days=d), "swim" if d % 2 else "bike", hard=True, minutes=60.0)
            for d in (0, 2, 4)
        ]
        snap = pm.sample_snapshot(D(2026, 11, 25), [40] * 8, [5.0] * 8, [6000] * 8, fixed=fixed)
        longs = {}
        for q in (1, None):
            kw = {} if q is None else {"quality_per_week": q}
            plan = pe.build_plan(
                pe.PlanInputs(race_date=D(2027, 6, 6), sport="tri", race_distance="70.3", tri_preset="70.3", **kw),
                snap,
                what_if_runs=False,
            )
            self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
            w1 = next(w for w in plan["weeks"] if w["start"] == mon.isoformat())
            run_roles = [s["role"] for s in w1["sessions"] if s.get("sport") is None]
            self.assertIn("strides", run_roles)  # week 1's run quality is strides
            self.assertFalse(set(run_roles) & pm.QUALITY_OF["run"])
            longs[q] = sorted(s.get("sport") or "run" for s in w1["sessions"] if s["role"] == "long")
        self.assertEqual(longs[1], longs[None])
        self.assertIn("bike", longs[1])


class RunCeilingHeldAtTheStart(unittest.TestCase):
    """Release review RL-4: a sprint's run share holds the run's ceiling at the start (40 km), and its weeks end
    short of their target (volume_capped: three run days, the easy runs at their cap), so the weeks after grow
    from what they placed and target less. peak_capped still said "held at 40.0 km ..., never under the start
    40.0 km". It now names the weeks that target less. A fictional 40 km/week triathlete."""

    def test_the_held_ceiling_names_the_weeks_that_target_less(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [40] * 8, [3.0] * 8, [5000] * 8)
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2027, 2, 28), sport="tri", race_distance="sprint", tri_preset="sprint"),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        held = next(w for w in plan["warnings"] if w["id"] == "peak_capped" and w["detail"].startswith("weekly km"))
        self.assertIn("never under the start 40.0 km as a ceiling", held["detail"])
        under = [
            w
            for w in plan["weeks"]
            if w["kind"] == "normal" and w["start"] > held["dates"][0] and w["target_km"] < 40.0 - 0.1
        ]
        self.assertTrue(under)
        self.assertIn(
            f"{len(under)} normal week(s) from {under[0]['start']} target less (down to "
            f"{min(w['target_km'] for w in under)} km)",
            held["detail"],
        )
        self.assertTrue(held["detail"].endswith("; deloads still apply"))
        self.assertIn(
            "every easy run at the easy cap on the run days the week layout leaves (volume_capped; a "
            "quality run shorter than an easy run counts as placed)",
            held["detail"],
        )

    def test_a_short_quality_run_does_not_lower_the_weeks_after(self):
        # the layout leaves the run three days: a week with a quality run (8 km against 11 km easy runs at the
        # cap) placed 3 km less than a week of easy runs, and the weeks after grew from it, every brick week with a
        # quality run lowering the chain again (targets down to 34.0 km). The quality run's shortfall now counts as
        # placed (quality_credit): the chain holds at what the run days place with easy runs (37.5 km)
        snap = pm.sample_snapshot(D(2026, 11, 25), [40] * 8, [3.0] * 8, [5000] * 8)
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2027, 2, 28), sport="tri", race_distance="sprint", tri_preset="sprint"),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        run = plan["_check"]["multi"].planners["run"]
        cap = float(pe._floor_m(pe.easy_cap(run.run_ctx.paces, run.run_ctx.rules)))
        normal = [w for w in run.weeks if w.kind == "normal"]
        credited = [w for w in normal if w.q_credit > 0]
        self.assertGreaterEqual(len(credited), 3)
        for w in credited:
            runs = [s for s in w.sessions if s.counts]
            placed = sum(float(s.distance) for s in runs)
            short = sum(cap - float(s.distance) for s in runs if s.role in pe.QUALITY_ROLES)
            self.assertAlmostEqual(w.q_credit, min(short, float(w.target) - placed))
            self.assertGreater(float(w.base), placed)
            self.assertEqual(w.base_placed, placed)  # the deloads scale what was placed
        later = [w for w in normal if w.start > credited[0].start]
        self.assertEqual(len({round(float(w.target)) for w in later}), 1)  # no ratchet down week after week
        easy_week = next(w for w in later if not any(s.role in pe.QUALITY_ROLES for s in w.sessions))
        self.assertGreaterEqual(float(easy_week.target), sum(float(s.distance) for s in easy_week.sessions if s.counts))

    def test_a_run_alone_gets_no_quality_credit(self):
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2027, 2, 28), race_distance="half", run_days=(1, 3, 6), rest_days=(0, 2, 4, 5)),
            pe.sample_snapshot(D(2026, 11, 25)),
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse([w for w in plan["_check"]["weeks"] if w.q_credit])


class QualityTurns(unittest.TestCase):
    """1.2.0 owner decision (brick-week quality): a week that holds a quality run or a quality swim but not both
    gives it to the sport that had none in the previous normal week, so neither sport loses its quality sessions
    for the whole plan. Fictional triathletes on the default days."""

    SNAP = pm.sample_snapshot(
        D(2027, 11, 24),
        [30, 34, 29, 36, 25, 33, 37, 32],
        [4.0, 4.6, 3.4, 5.0, 2.7, 4.1, 4.3, 3.9],
        [3000, 4200, 5200, 4400, 3600, 4900, 5100, 4600],
    )
    RACES = {"70.3": D(2028, 6, 4), "sprint": D(2028, 3, 12), "olympic": D(2028, 4, 16), "full": D(2028, 7, 9)}

    def plan(self, preset, **kw):
        return pe.build_plan(
            pe.PlanInputs(race_date=self.RACES[preset], sport="tri", race_distance=preset, tri_preset=preset, **kw),
            self.SNAP,
            what_if_runs=False,
        )

    def test_the_default_plans_keep_swim_and_run_quality(self):
        for preset in ("70.3", "sprint"):
            with self.subTest(preset=preset):
                plan = self.plan(preset)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                mp = plan["_check"]["multi"]
                build = [w for w in plan["weeks"] if w["kind"] == "normal" and w["phase"] in ("build", "peak")]
                bricks = [w for w in build if D.fromisoformat(w["start"]) in mp.layout.brick_min]
                self.assertGreaterEqual(len(build), 6)
                self.assertGreaterEqual(sum(1 for w in build if _quality(w, "swim")), len(build) // 2)
                self.assertGreaterEqual(sum(1 for w in bricks if _quality(w, "run")), (len(bricks) - 1) // 2)

    def test_no_sport_goes_three_build_weeks_without_quality(self):
        for preset in ("sprint", "olympic", "70.3", "full"):
            with self.subTest(preset=preset):
                plan = self.plan(preset)
                build = [w for w in plan["weeks"] if w["kind"] == "normal" and w["phase"] in ("build", "peak")]
                for sport in ("run", "bike", "swim"):
                    if not any(_quality(w, sport) for w in plan["weeks"]):
                        continue
                    gap = longest = 0
                    for w in build:
                        gap = 0 if _quality(w, sport) else gap + 1
                        longest = max(longest, gap)
                    self.assertLess(longest, 3, sport)

    def test_a_legal_day_places_the_swim_and_the_run_in_turns(self):
        # Wednesday as a swim day: the sprint's quality swim takes it beside the easy run (a hard swim counts only
        # against other swims, D5; one hard session a day holds). Before D-hard (owner's Claude-app test) every
        # build week held all three, Tuesday's ride, Wednesday's swim and Thursday's run, beside the weekend's
        # long ride and long run: three hard days in a row. Now the ride keeps its place and the run and the swim
        # take turns on the two days left
        plan = self.plan("sprint", swim_days=(1, 2, 3, 5, 6))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("hard_days_in_a_row", plan["invariants"]["checked"])
        build = [w for w in plan["weeks"] if w["kind"] == "normal" and w["phase"] in ("build", "peak")]
        for w in build:
            self.assertTrue(_quality(w, "bike"), w["start"])
            self.assertEqual(len(_quality(w, "run")) + len(_quality(w, "swim")), 1, w["start"])
        self.assertTrue(any(_quality(w, "run") for w in build))
        self.assertTrue(any(_quality(w, "swim") for w in build))
        swim_q = [s for w in build for s in _quality(w, "swim")]
        self.assertTrue(any(D.fromisoformat(s["date"]).weekday() == 2 for s in swim_q))
        self.assertTrue(any(_sport(x) == "run" and x["date"] == s["date"] for s in swim_q for x in sessions(plan)))
        ids = {w["id"] for w in plan["warnings"]}
        self.assertIn("quality_reduced", ids)  # the turns are said
        self.assertTrue(plan["_check"]["multi"].layout.turns)
        self.assertNotIn("hard_days_relaxed", ids)  # the limit held: the quality sessions yielded

    def test_turn_order(self):
        plan = self.plan("sprint")
        layout = plan["_check"]["multi"].layout
        normal = next(w for w in plan["_check"]["weeks"] if w.kind == "normal" and w.phase == "build")
        deload = next(w for w in plan["_check"]["weeks"] if w.kind == "deload")
        layout.last_quality = {"swim": 0, "run": 1, "bike": 1}
        self.assertEqual(layout.turn_order(["swim", "run", "bike"], normal), ["run", "swim", "bike"])
        self.assertEqual(layout.turn_order(["swim", "run", "bike"], deload), ["swim", "run", "bike"])
        layout.last_quality = {"swim": 1, "run": 1, "bike": 0}  # the ride keeps its place, last
        self.assertEqual(layout.turn_order(["swim", "run", "bike"], normal), ["swim", "run", "bike"])
        layout.last_quality = {"swim": 1, "run": 0, "bike": 1}
        self.assertEqual(layout.turn_order(["run", "bike"], normal), ["run", "bike"])
        layout.last_quality = {"swim": 1, "run": 1, "bike": 1}
        self.assertEqual(layout.turn_order(["swim", "run", "bike"], normal), ["swim", "run", "bike"])
        layout.last_quality = {"swim": 0, "run": 1, "bike": 1}
        layout.soft_quality = {"swim": {normal.start}}  # a technique swim never takes a hard run's turn
        self.assertEqual(layout.turn_order(["swim", "run", "bike"], normal), ["swim", "run", "bike"])
        layout.soft_quality = {}
        # a week the layout's grid has as normal but the run's own grid as a deload keeps the ladder
        layout.sport_weeks = {"run": {normal.start: dataclasses.replace(normal, kind="deload")}}
        self.assertEqual(layout.turn_order(["swim", "run", "bike"], normal), ["swim", "run", "bike"])

    def test_no_turn_in_a_week_its_sports_own_grid_has_as_a_deload(self):
        # a fictional olympic with a swim B race: the swim's own grid moves its deload, so the layout's grid
        # (2027-02-15 normal) and the run's own grid (a deload there) differ; the turn rule ran on the layout's
        # week kind and gave a week the run's grid calls a deload to the swim's turn
        # (3 h of riding a week: the quality ride fits its slot, so the run and the swim take turns beside it;
        # on 2 h it no longer does, and since the owner's second live test its day goes to them: no turn left)
        snap = pm.sample_snapshot(
            D(2026, 11, 25), [50.0] * 8, [3.0] * 8, [8000.0] * 8, lt_pace_s=None, ftp_w=None, swim_pace_s=140
        )
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2027, 3, 22),
                sport="tri",
                race_distance="olympic",
                tri_preset="olympic",
                b_races=(pe.BRace(D(2027, 1, 30), "swim"),),
            ),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        layout = plan["_check"]["multi"].layout
        self.assertEqual(layout.week_of("run", layout.grid[D(2027, 2, 15)]).kind, "deload")
        self.assertEqual(layout.grid[D(2027, 2, 15)].kind, "normal")
        turned = [d for ds in layout.turns.values() for d in ds]
        self.assertTrue(turned)
        for d in turned:
            w = layout.grid[D.fromisoformat(d)]
            self.assertEqual([layout.week_of(s, w).kind for s in ("run", "swim")], ["normal", "normal"], d)

    # the rebuild tests' swimmer: big enough for a threshold set in every build week before and after the rebuild
    # (a rebuild plans its swims again from today's numbers: a week its swims are too small for the set gives the
    # run its turn, _flat_swim_weeks, and the turns go on from there), so only the replay decides the turns
    BIG = (
        [30, 34, 29, 36, 25, 33, 37, 32],
        [4.0, 4.6, 3.4, 5.0, 2.7, 4.1, 4.3, 3.9],
        [6000, 7200, 8200, 7400, 6600, 7900, 8100, 7600],
    )

    def test_a_rebuild_keeps_the_turns(self):
        # a rebuild lays out only the weeks left: it lays out the weeks over by today again, as the plan first built
        # them, for the turns' state, so a rebuild ten weeks in keeps the quality run and swim where they were
        # (before, the weeks after it swapped them all)
        hist = self.BIG
        inputs = pe.PlanInputs(race_date=self.RACES["70.3"], sport="tri", race_distance="70.3", tri_preset="70.3")
        plan = pe.build_plan(inputs, pm.sample_snapshot(self.SNAP.today, *hist), what_if_runs=False)
        self.assertTrue(plan["_check"]["multi"].layout.turns.get("run"))
        prior = json.loads(json.dumps(pe.plan_answer(plan), default=str))
        today = self.SNAP.today + dt.timedelta(days=70)
        again = pt.build_rebuilt(inputs, pm.sample_snapshot(today, *hist), prior)
        self.assertTrue(again["invariants"]["ok"], again["invariants"]["failed"])
        was = plan["_check"]["multi"].layout.week_quality
        now = again["_check"]["multi"].layout.week_quality
        later = [d for d in now if d > today]
        self.assertGreaterEqual(len(later), 10)
        self.assertEqual({d: now[d] for d in later}, {d: was[d] for d in later})

    def test_a_rebuild_keeps_the_turns_with_no_monday_rest(self):
        # the current week's replay starts after the last past week's Sunday (its hard sessions): with Monday a
        # training day it got a free hard Monday the stored plan did not have, its turn flipped, and the weeks
        # left swapped the quality run and swim (sprint: 4 of 8 weeks; 70.3 with a Friday rest: 9 of 14)
        hist = self.BIG
        for preset, days, kw in (
            ("sprint", 52, dict(rest_days=(), run_days=tuple(range(7)))),
            ("70.3", 91, dict(rest_days=(4,), run_days=(0, 1, 2, 3, 5, 6))),
        ):
            with self.subTest(preset=preset):
                inputs = pe.PlanInputs(
                    race_date=self.RACES[preset], sport="tri", race_distance=preset, tri_preset=preset, **kw
                )
                plan = pe.build_plan(inputs, pm.sample_snapshot(self.SNAP.today, *hist), what_if_runs=False)
                self.assertTrue(plan["_check"]["multi"].layout.turns.get("run"))
                prior = json.loads(json.dumps(pe.plan_answer(plan), default=str))
                today = self.SNAP.today + dt.timedelta(days=days)
                again = pt.build_rebuilt(inputs, pm.sample_snapshot(today, *hist), prior)
                self.assertTrue(again["invariants"]["ok"], again["invariants"]["failed"])
                was = plan["_check"]["multi"].layout.week_quality
                now = again["_check"]["multi"].layout.week_quality
                later = [d for d in now if d > today]
                self.assertGreaterEqual(len(later), 8)
                self.assertEqual({d: now[d] for d in later}, {d: was[d] for d in later})

    def test_a_swim_too_small_for_its_set_takes_no_turn(self):
        # V2-1 (1.2.0 final review): a fictional olympic triathlete swimming 3500 m a week on the default days. The
        # swim's peak split (4550 m) held the threshold set (then 8 x 100 m at 18%: about 4450 m), but its two free
        # swim days hold 3300 m a week, so the swim planner swam a technique swim in each build week that took the
        # swim's turn (swim_quality_downgraded) and the run lost its threshold session there for nothing. Since the
        # 1.2.0 live test the set goes down to 6 x 100 m (about 3400 m a week): the same shape at 3300 m a week
        # (targets up to 3600 m, the free swim days place 3200 m; at 3500 m a week some weeks now swim the set)
        hist = ([30] * 8, [4.0] * 8, [3300] * 8)
        snap = pm.sample_snapshot(self.SNAP.today, *hist)
        inputs = pe.PlanInputs(
            race_date=self.RACES["olympic"], sport="tri", race_distance="olympic", tri_preset="olympic"
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        mp = plan["_check"]["multi"]
        swims = {w.start: w for w in mp.planners["swim"].weeks}
        for d in mp.layout.turns.get("run", ()):  # a turn the swim takes, it swims hard
            self.assertTrue(any(s.role in plan_swim.QUALITY_SWIMS for s in swims[D.fromisoformat(d)].sessions), d)
        build = [w for w in plan["weeks"] if w["kind"] == "normal" and w["phase"] in ("build", "peak")]
        self.assertGreaterEqual(len(build), 6)
        # (1.2.2 review: the swims grow past two swims now, 3200 to 4200 m, so in the last build weeks, with a
        # third swim, the set fits and the swim takes its turn and swims it; they stayed at 3200 m)
        lost = [w for w in build if not _quality(w, "run")]
        self.assertLessEqual(len(lost), 2)
        for w in lost:  # a week the run gives its turn away, the swim swims hard
            self.assertTrue(_quality(w, "swim"), w["start"])
            self.assertGreaterEqual(len([s for s in w["sessions"] if s.get("sport") == "swim"]), 3)
        self.assertGreaterEqual(len(build) - len(lost), 6)
        self.assertFalse(any(w["id"] == "swim_quality_downgraded" for w in plan["warnings"]))
        self.assertEqual("gave it to the swim" in " ".join(w["detail"] for w in plan["warnings"]), bool(lost))
        # a rebuild ten weeks in keeps it (its stored weeks with no hard swim are soft in the turns' replay): the
        # rebuilt swims start again from that day's weeks (3300 m), stay at two swims, and take no turn at all
        prior = json.loads(json.dumps(pe.plan_answer(plan), default=str))
        today = self.SNAP.today + dt.timedelta(days=70)
        again = pt.build_rebuilt(inputs, pm.sample_snapshot(today, *hist), prior)
        self.assertTrue(again["invariants"]["ok"], again["invariants"]["failed"])
        was, now = mp.layout.week_quality, again["_check"]["multi"].layout.week_quality
        later = [d for d in now if d > today]
        self.assertGreaterEqual(len(later), 8)
        kept = [d for d in later if not was[d].get("swim")]
        self.assertGreaterEqual(len(kept), 6)
        self.assertEqual({d: now[d] for d in kept}, {d: was[d] for d in kept})
        self.assertFalse([d for d in later if now[d].get("swim")])

    def test_a_week_that_keeps_its_technique_swim_is_not_said_as_fewer(self):
        # V1-3: a base week's quality swim is a technique swim, which the swim planner places on a free swim day
        # with or without the layout's slot; quality_reduced counted base weeks whose slot stepped down although
        # each still swam its technique swim, like the base weeks it did not count
        for preset in ("70.3", "sprint"):
            with self.subTest(preset=preset):
                plan = self.plan(preset)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                layout = plan["_check"]["multi"].layout
                self.assertTrue(layout.technique_weeks.get("swim"))
                reduced = set(layout.reduced.get("swim", ()))
                for w in plan["weeks"]:
                    if w["start"] in reduced:
                        self.assertFalse(
                            [
                                s
                                for s in sessions({"weeks": [w]})
                                if _sport(s) == "swim" and s["role"] in ("technique",) + plan_swim.QUALITY_SWIMS
                            ],
                            w["start"],
                        )
                said = [
                    x
                    for x in plan["warnings"]
                    if x["id"] == "quality_reduced" and " swim " in x["detail"] and "default" in x["detail"]
                ]
                if reduced:
                    self.assertIn(f"{len(reduced)} week(s) plan one swim quality session fewer", said[0]["detail"])

    def test_stored_weeks_with_no_hard_swim(self):
        body = {
            "weeks": [
                {"start": "2028-01-03", "sessions": [{"sport": "swim", "role": "threshold"}, {"role": "long"}]},
                {"start": "2028-01-10", "sessions": [{"sport": "swim", "role": "technique"}, {"role": "threshold"}]},
                {"start": "2028-01-17", "sessions": []},
                {"start": "2028-01-24", "sessions": [{"sport": "swim", "role": "intervals"}]},
                {"start": "2028-01-31", "sessions": []},
                {"start": "bad"},
                "junk",
            ]
        }
        self.assertEqual(pm._stored_soft_swims(body, D(2028, 1, 26)), {D(2028, 1, 10), D(2028, 1, 17)})

    def test_a_turn_is_said(self):
        plan = self.plan("70.3")
        mp = plan["_check"]["multi"]
        self.assertTrue(mp.layout.turns.get("run"))
        said = next(w for w in plan["warnings"] if w["id"] == "brick_run_quality")
        self.assertIn(
            f"in {len(mp.layout.turns['run'])} of them the week held the run or the swim quality session",
            said["detail"],
        )
        self.assertTrue(pm.quality_said(mp, plan["_check"]["weeks"], plan["warnings"])["ok"])


class SwimDaysTaken(unittest.TestCase):
    """Release review F4: a fictional 7000 m/week swimmer's 1500 m swim race with rides and runs on two swim days
    (Monday, Saturday): Saturday holds an easy run and the long ride, so each normal week places one 1600 m long
    swim against 5800-7000 m. The new growth_cap stall check failed with no warning that said why (no commit
    token); the week now says which swim day the other sessions take."""

    def test_a_week_short_of_its_swims_says_which_days_are_taken(self):
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [45.0, 42.4, 39.9, 37.3, 34.7, 32.1, 29.6, 27.0],
            [3.4, 3.6, 2.9, 1.8, 3.3, 3.6, 2.6, 3.8],
            [7000.0] * 8,
            lt_pace_s=300,
            ftp_w=320,
            swim_pace_s=90,
            garmin_gap=0.1,
            fixed=(pe.FixedSession(D(2027, 1, 28), "swim", long=True, minutes=90.0),),
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 6, 12),
            rest_days=(2, 4),
            run_days=(0, 1, 3, 5, 6),
            long_run_day=6,
            sport="swim",
            race_distance="custom",
            distance_m=1500.0,
            plan_sports=("swim", "bike", "run"),
            swim_days=(0, 5),
            long_swim_day=0,
            pool_length_m=25.0,
            swim_quality=0,
            quality_given=("run", "swim"),
            quality_per_week=2,
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week1 = plan["weeks"][1] if plan["weeks"][0]["kind"] == "week0" else plan["weeks"][0]
        self.assertLess(week1["sports"]["swim"]["planned"], 0.5 * week1["sports"]["swim"]["target"])
        said = next(
            w
            for w in plan["warnings"]
            if w["id"] == "volume_capped" and w["dates"] == [week1["start"]] and "swim days" in w["detail"]
        )
        self.assertIn("swims on 1 of the week's 2 swim days", said["detail"])
        self.assertIn("2026-12-05", said["detail"])


class BlockedHolidayWeek(unittest.TestCase):
    """Fuzz cluster A: a fictional half marathon with rides and a whole build week blocked (a holiday). Every day
    of both sports was blocked, so the layout left them out of the week with no cut or drop, the week planned
    nothing and no warning named it: quality_said failed and the plan had no commit token."""

    def test_a_blocked_week_says_its_lost_quality_and_long_sessions(self):
        holiday = tuple(D(2026, 12, 28) + dt.timedelta(days=k) for k in range(7))
        snap = pm.sample_snapshot(D(2026, 11, 25), [50.0] * 8, [2.0] * 8, [0.0] * 8)
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2027, 3, 7),
                race_distance="half",
                plan_sports=("run", "bike"),
                rest_days=(),
                run_days=tuple(range(7)),
                long_run_day=6,
                blocked_dates=holiday,
            ),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week = next(w for w in plan["weeks"] if w["start"] == "2026-12-28")
        self.assertEqual((week["kind"], week["phase"], week["sessions"]), ("normal", "build", []))
        said = {
            (w["id"], sport)
            for w in plan["warnings"]
            if "2026-12-28" in w["dates"] and "is a blocked date" in w["detail"]
            for sport in ("run", "bike")
            if f" {sport} " in w["detail"]
        }
        self.assertEqual(
            said,
            {
                ("quality_reduced", "run"),
                ("quality_reduced", "bike"),
                ("long_dropped", "run"),
                ("long_dropped", "bike"),
            },
        )


class RideLeftoverIsNoStall(unittest.TestCase):
    """Fuzz cluster B: a fictional sprint triathlete whose ride ceiling (the preset's bike share, 189 min) sits a
    little above the longest recent ride (150 min), the start 180 min after a drop. Each normal week holds the long
    ride only; the 39 min left are under one easy ride with a ride day free, so rule 2 (week_credit) counts them as
    ridden and the targets hold. The bike growth_cap stall check ignored that credit and failed (no commit token);
    the plan is the same as before the check (every such week also warned quality_too_small). Since the 1.2.0
    live test (B2) the long ride's floor is at most twice the sprint's bike leg (88 min), and (B4) the weekly ride
    time ramps from the start to the ceiling: week 1 targets 181 min and holds the long ride and two easy rides
    (its sweetspot ride, even the short set, is over the dose cap of so small a week), only the rounding credited;
    a ramped week whose leftover is under one easy ride shortens the cut long ride so that one fits."""

    def test_the_credited_leftover_is_no_silent_stall(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [30.0] * 8, [5.0] * 6 + [2.0, 0.0], [2000.0] * 8)
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2027, 3, 21),
                sport="tri",
                race_distance="sprint",
                tri_preset="sprint",
                rest_days=(),
                run_days=tuple(range(7)),
                long_run_day=6,
                swim_days=(1, 3, 5, 6),
                pool_length_m=25.0,
            ),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        week1 = next(w for w in plan["weeks"] if w["week"] == 1)
        bike = week1["sports"]["bike"]
        self.assertEqual((bike["target"], bike["planned"], bike["long"]), (181, 175, 85))
        rides = plan["_check"]["multi"].planners["bike"]
        built = next(w for w in rides.weeks if w.number == 1)
        self.assertAlmostEqual(pr.sw(built).credit / 60.0, 6.0, delta=1.0)
        self.assertTrue(
            any(
                w["id"] == "quality_too_small" and w["dates"][0] >= "2026-11-30" and w["dates"][0] < "2026-12-07"
                for w in plan["warnings"]
            )
        )
        self.assertTrue(any(w["id"] == "long_ride_shortened" for w in plan["warnings"]))
        week3 = next(w for w in plan["weeks"] if w["week"] == 3)["sports"]["bike"]
        self.assertEqual((week3["target"], week3["planned"], week3["long"]), (183, 180, 80))


class LoadCapInWeekZero(unittest.TestCase):
    """Fuzz cluster D: the acwr_cap check (MultiPlan.ratios) counts every day after today, but the load cap ran
    over the week grid only, which has no week 0 (the rest of this week). A day there above the limit was neither
    cut nor held (acwr_floor): the check failed and the plan had no commit token. Fictional athletes, today
    Wednesday 2026-11-25."""

    def test_week_zero_bridge_sessions_are_cut(self):
        # a runner ramping 21 -> 30 km with no rides or swims starts a sprint triathlon: week 0's first easy rides
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [round(21 + 9 * k / 7, 1) for k in range(8)],
            [0.0] * 8,
            [0.0] * 8,
            lt_pace_s=270,
            ftp_w=None,
            swim_pace_s=90,
            garmin_gap=0.1,
        )
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2027, 6, 14),
                sport="tri",
                race_distance="sprint",
                tri_preset="sprint",
                rest_days=(0, 6),
                run_days=(1, 2, 3, 4, 5),
                long_run_day=1,
                long_ride_day=3,
                bike_days=(3, 5),
                swim_days=(1, 2, 3, 4, 5),
                long_swim_day=1,
                pool_length_m=50.0,
                quality_per_week=1,
                quality_given=("run",),
            ),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(plan["weeks"][0]["kind"], "week0")
        cut = next(w for w in plan["warnings"] if w["id"] == "acwr_cut" and w["dates"] == ["2026-11-23"])
        self.assertIn("week 0: run easy 2026-11-26", cut["detail"])

    def test_a_week_zero_calendar_session_is_held(self):
        # a 10 km/week runner with swims and a hard 90-min run of the calendar on Friday: nothing to cut. Week 0
        # plans no session, so since the owner's second live test (F8) Friday and Saturday are acwr_unplanned (no
        # planned session in their 7 days), the days from Monday on held (acwr_floor)
        snap = pm.sample_snapshot(
            D(2026, 11, 25),
            [10.0] * 8,
            [0.0] * 8,
            [1000.0] * 8,
            lt_pace_s=300,
            ftp_w=None,
            fixed=(pe.FixedSession(D(2026, 11, 27), "run", hard=True, minutes=90.0),),
        )
        plan = pe.build_plan(
            pe.PlanInputs(
                race_date=D(2027, 5, 3),
                race_distance="10k",
                plan_sports=("run", "swim"),
                rest_days=(1, 4),
                run_days=(0, 2, 3, 5, 6),
                long_run_day=6,
                swim_days=(3, 5, 6),
                pool_length_m=50.0,
            ),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        unplanned = next(w for w in plan["warnings"] if w["id"] == "acwr_unplanned")
        self.assertEqual(unplanned["dates"], ["2026-11-27", "2026-11-28"])
        held = next(w for w in plan["warnings"] if w["id"] == "acwr_floor")
        self.assertEqual(held["dates"][0], "2026-11-30")


class RaceSportFeasibility(unittest.TestCase):
    """1.2.0 live test A1 and B16: a run A race with other sports planned answered feasibility checks [] and the
    verdict "feasible" whatever the goal (corrected_goal null), and its goal_minus what-if said "feasible" while it
    added goal_beyond_feasible. The race sport's own planner feasibility now applies, as in a plan of that sport
    alone."""

    def test_a_run_race_with_rides_gets_the_run_planners_feasibility(self):
        fast = dataclasses.replace(RUN_BIKE, goal_time_s=5400)  # a half in 1:30 on a 5:00/km threshold
        plan = _build(fast)
        alone = _build(dataclasses.replace(fast, plan_sports=()))
        f, own = plan["feasibility"], alone["feasibility"]
        self.assertEqual(f["verdict"], "unrealistic")
        self.assertEqual([c["id"] for c in f["checks"]], [c["id"] for c in own["checks"]])
        self.assertEqual({c["sport"] for c in f["checks"]}, {"run"})
        self.assertFalse(next(c for c in f["checks"] if c["id"] == "goal_vs_threshold")["ok"])
        self.assertEqual(f["corrected_goal_s"], own["corrected_goal_s"])
        self.assertIsNotNone(pt.goal_feasibility(f, fast)["corrected_goal"])
        # 1:47:00 is in reach (feasibility accepts up to 1.02 x LT, about 1:43:25), 1:42:00 is not
        edge = _build(dataclasses.replace(RUN_BIKE, goal_time_s=6420), what_if_runs=True)
        self.assertEqual(edge["feasibility"]["verdict"], "feasible")
        minus = next(v for v in edge["what_if"] if v["variant"] == "goal_minus_5min")
        self.assertEqual(minus["verdict"], "unrealistic")
        self.assertIn("goal_beyond_feasible", minus["warnings_added"])
        # B16: no goal, the run checks still show (weeks, start, peak, long run)
        no_goal = _build(dataclasses.replace(RUN_BIKE, goal_time_s=None))["feasibility"]
        self.assertEqual([c["id"] for c in no_goal["checks"]], ["weeks", "base_km", "peak_km", "long_run_km"])
        self.assertEqual(no_goal["verdict"], "feasible")


class CalendarWeekRunCredit(unittest.TestCase):
    """1.2.0 live test A3: in a plan of several sports, the run planner's dry runs of a calendar week (rule 2's
    capacity and clean week) still read the week layout's day book with the calendar's sessions, so week 1's
    calendar shortfall was no credit and every later run target grew from what week 1 placed (a 10K with swims
    ran well under the same plan's runs alone). The calendar's share of week 1 is credit now: the weeks
    after it target what they would without the calendar."""

    def test_week_one_calendar_does_not_lower_the_run_targets_after_it(self):
        mon = pe.week1_start(TODAY)
        cal = (
            pe.FixedSession(mon + dt.timedelta(days=1), "bike", minutes=60.0),  # Tuesday full: 2 sessions
            pe.FixedSession(mon + dt.timedelta(days=1), "swim", minutes=60.0),
            pe.FixedSession(mon + dt.timedelta(days=3), "swim", minutes=60.0),
            pe.FixedSession(mon + dt.timedelta(days=3), "bike", minutes=45.0),  # Thursday full too
            pe.FixedSession(mon + dt.timedelta(days=5), "run", minutes=45.0),
        )  # a calendar run on Saturday
        inputs = pe.PlanInputs(
            race_date=D(2028, 3, 5),
            race_distance="10k",
            goal_time_s=50 * 60,
            plan_sports=("run", "swim"),
            run_days=(1, 3, 5, 6),
            rest_days=(4,),
            swim_days=(0, 2, 5),
            long_run_day=6,
            swim_quality=1,
            quality_given=("swim",),
        )
        with_cal = _build(inputs, pm.sample_snapshot(TODAY, RUN_KM, [0.0] * 8, SWIM_M, fixed=cal))
        without = _build(inputs, pm.sample_snapshot(TODAY, RUN_KM, [0.0] * 8, SWIM_M))
        for plan in (with_cal, without):
            self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        first = [w for w in with_cal["weeks"] if w["start"] == mon.isoformat()][0]
        self.assertLess(first["planned_km"], first["target_km"] - 5.0)  # the calendar holds week 1 short
        targets = [
            [w["target_km"] for w in p["weeks"] if w["start"] > mon.isoformat()][:6] for p in (with_cal, without)
        ]
        self.assertEqual(targets[0], targets[1])


class TriathlonLegFeasibility(unittest.TestCase):
    """1.2.0 live test B5: a triathlon's feasibility checked the weeks only, so a full on 2 h of riding a week and a
    1000 m longest swim was "feasible", and plan_assess gave per sport only the plan's peaks. Each leg's start, peak
    week and longest session are now checked against the leg as its sport's planner checks them (warn level), and
    per_sport carries each sport's history."""

    def test_a_ride_peak_held_at_its_ceiling_is_no_shortfall(self):
        # each ride rounds to 5 minutes: a peak week a few minutes under the ceiling it is held at is that peak
        plan = _build(GOLDEN["G13"]["inputs"])
        bp = plan["_check"]["multi"].planners["bike"].bp
        bp = dataclasses.replace(bp, event_s=bp.ceiling / float(pb.RULES["feasibility"]["min_peak_of_event"]))
        peak = {c["ok"] for c in pr.feasibility(bp, 20, bp.ceiling - 360.0, bp.cap)["checks"] if c["id"] == "peak_min"}
        self.assertEqual(peak, {True})
        short = [c for c in pr.feasibility(bp, 20, bp.ceiling - 3600.0, bp.cap)["checks"] if c["id"] == "peak_min"]
        self.assertFalse(short[0]["ok"])

    def test_a_full_on_a_small_base_is_ambitious_with_the_numbers(self):
        inputs = GOLDEN["G15"]["inputs"]
        snap = pm.sample_snapshot(TODAY, RUN_KM, [2.0] * 8, [2000.0] * 8)
        a = pe.assess(inputs, snap)
        f = a["feasibility"]
        self.assertEqual(f["verdict"], "ambitious")
        self.assertEqual(
            f["checks"][0], {"id": "weeks", "level": "fail", "ok": True, "value": f["checks"][0]["value"], "limit": 16}
        )
        legs = [(c["sport"], c["id"]) for c in f["checks"][1:]]
        self.assertEqual(
            legs,
            [
                ("swim", "base_m"),
                ("swim", "peak_m"),
                ("swim", "long_swim_m"),
                ("bike", "base_min"),
                ("bike", "long_ride_min"),
                ("bike", "peak_min"),
                ("run", "base_km"),
                ("run", "peak_km"),
                ("run", "long_run_km"),
            ],
        )
        self.assertEqual({c["level"] for c in f["checks"][1:]}, {"warn"})
        failed = {(c["sport"], c["id"]) for c in f["checks"] if not c["ok"]}
        self.assertIn(("swim", "peak_m"), failed)
        self.assertIn(("swim", "long_swim_m"), failed)
        swim_base = next(c for c in f["checks"] if c["id"] == "base_m")
        self.assertEqual((swim_base["value"], swim_base["limit"]), (2000, 3800))
        self.assertIsNone(f["corrected_goal_s"])
        per = a["per_sport"]
        self.assertEqual(len(per["bike"]["history"]), 8)
        self.assertEqual(per["bike"]["avg_min_4w"], 120)
        self.assertEqual((per["swim"]["avg_m_4w"], per["swim"]["longest_swim_8w_m"]), (2000, 1000))
        self.assertEqual((per["run"]["avg_km_4w"], per["run"]["lt_pace"]), (28.5, "5:00"))
        self.assertIn("peak", per["run"])


# --- the owner's 1.2.3 rerun (fictional riders of the same shape) ------------------------------------------------

RERUN_DAY = D(2026, 12, 3)


def _indoor_rider(run_km, ride_h, swim_m=(), longest_min=205.0):
    """plan_multi's sample athlete whose rides carry no distance (no speed, so no event duration)."""
    snap = pm.sample_snapshot(RERUN_DAY, [run_km] * 8, [ride_h] * 8, list(swim_m))
    acts = tuple(dataclasses.replace(a, meters=pe.Meters(0.0)) if a.sport == "bike" else a for a in snap.activity_load)
    return dataclasses.replace(snap, activity_load=acts, longest_ride_8w_s=pe.Seconds(longest_min * 60.0))


class RerunDeloadGetsItsEasyRide(unittest.TestCase):
    """Owner's 1.2.3 rerun (A): a fitness deload whose ride target is not rounded (237 min of rides a week, the
    deload 184.86 min) held its 140-min long ride alone: the 44.86 min left read as 45 but were under the
    45-minute easy ride, and with no event duration the long ride did not yield; the base deload rode 135 min
    and an easy ride. Now the build deloads do the same."""

    def plan(self, sports, hours, swim_m=()):
        inputs = pt.plan_inputs(
            RERUN_DAY,
            goal="fitness",
            plan_sports=sports,
            target_hours=hours,
            run_days="tue,wed,thu,sat,sun",
            rest_days="mon,fri",
        )
        return pe.build_plan(inputs, _indoor_rider(35.0, 3.95, swim_m), what_if_runs=False)

    def check(self, plan):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"])
        deloads = [w for w in pe.plan_answer(plan)["weeks"] if w["kind"] == "deload"]
        self.assertEqual([w["week"] for w in deloads], [4, 8, 12])
        for w in deloads:
            rides = sorted((s["role"], s["minutes"]) for s in w["sessions"] if s.get("sport") == "bike")
            self.assertEqual(rides, [("easy", 45), ("long", 135)], w["week"])
            self.assertFalse([x for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == [w["start"]]])

    def test_run_and_bike(self):
        self.check(self.plan("run,bike", 6))

    def test_three_sports(self):
        self.check(self.plan("swim,bike,run", 8, [3000.0] * 8))


class RerunDeloadASecondShortGetsItsEasyRide(unittest.TestCase):
    """Owner's 1.2.3 rerun 2: rides with a distance (an event duration) and a deload of 184.99 min: the build
    deloads' threshold ride was too small, and their 140-min long ride left 44.99 min, a second under the 45-minute
    easy ride and inside the 1-second slack, so no easy ride, no yield and no word; the base deload rode 135 min
    and an easy ride. Now the build deloads do the same."""

    def test_build_deloads_ride_as_the_base_deload(self):
        snap = pm.sample_snapshot(RERUN_DAY, [35.0] * 8, [3.9528] * 8, [], ftp_w=203)
        snap = dataclasses.replace(snap, longest_ride_8w_s=pe.Seconds(205 * 60.0))
        inputs = pt.plan_inputs(
            RERUN_DAY,
            goal="fitness",
            plan_sports="run,bike",
            target_hours=6,
            run_days="tue,wed,thu,sat,sun",
            rest_days="mon,fri",
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"])
        deloads = [w for w in pe.plan_answer(plan)["weeks"] if w["kind"] == "deload"]
        self.assertEqual([(w["week"], w["phase"]) for w in deloads], [(4, "base"), (8, "build"), (12, "build")])
        for w in deloads:
            rides = sorted((s["role"], s["minutes"]) for s in w["sessions"] if s.get("sport") == "bike")
            self.assertEqual(rides, [("easy", 45), ("long", 135)], w["week"])
        small = [
            x["detail"]
            for x in plan["warnings"]
            if x["id"] == "quality_too_small" and deloads[1]["start"] <= x["dates"][0] <= deloads[1]["end"]
        ]
        self.assertEqual(small, ["the week is too small for a threshold ride"])


class RerunDeloadWithNoEasyRideSaysWhy(unittest.TestCase):
    """Owner's 1.2.3 rerun (A): a deload that holds no easy ride says why when it ends 15 min or more short (under
    a tenth of the week too) or with every ride day taken by its long and quality rides."""

    def plan(self, ride_h, bike_days):
        snap = pm.sample_snapshot(TODAY, [30.0] * 8, [ride_h] * 8, [])
        return pe.build_plan(
            tpf.make_inputs(pf.end_for(TODAY, 12), ("run", "bike"), 5.0, bike_days=bike_days), snap, what_if_runs=False
        )

    def deload_rides(self, plan):
        for w in pe.plan_answer(plan)["weeks"]:
            if w["kind"] == "deload":
                yield w, [s for s in w["sessions"] if s.get("sport") == "bike"]

    def test_every_ride_day_taken(self):
        plan = self.plan(8.0, (1, 5))
        said = 0
        for w, rides in self.deload_rides(plan):
            if any(s["role"] == "easy" for s in rides):
                continue
            b = w["sports"]["bike"]
            self.assertLessEqual(b["planned"] + 45, b["target"])
            detail = [
                x["detail"] for x in plan["warnings"] if x["id"] == "volume_capped" and x["dates"] == [w["start"]]
            ]
            self.assertEqual(len(detail), 1)
            self.assertIn("take every ride day, so the deload has no easy ride", detail[0])
            said += 1
        self.assertTrue(said)

    def test_a_leftover_under_a_tenth_of_the_week(self):
        # a bike race's deload 19 of 233 min short (a tenth is 23 min) said nothing
        inputs = pt.plan_inputs(
            RERUN_DAY,
            sport="bike",
            race_date="2027-05-02",
            race_distance="custom",
            distance_km=60,
            bike_days="tue,thu,sat",
            long_ride_day="sat",
        )
        plan = pe.build_plan(inputs, _indoor_rider(0.0, 3.95), what_if_runs=False)
        said = 0
        for w, rides in self.deload_rides(plan):
            b = w["sports"]["bike"]
            short = b["target_min"] - b["planned_min"]
            if any(s["role"] == "easy" for s in rides) or short < 16:
                continue
            self.assertLess(short, b["target_min"] / 10)
            self.assertTrue(
                [
                    x
                    for x in plan["warnings"]
                    if x["id"] == "volume_capped"
                    and x["dates"] == [w["start"]]
                    and "so the deload has no easy ride" in x["detail"]
                ]
            )
            said += 1
        self.assertTrue(said)


class RerunFullRunDaysAreNamed(unittest.TestCase):
    """Owner's 1.2.3 rerun (B): a three-sport fitness plan whose runs miss a run day that already holds a ride and
    a swim said only "easy runs stop at the easy cap", as if the cap were why the week had fewer runs."""

    def test_the_full_day_is_named(self):
        inputs = pt.plan_inputs(
            RERUN_DAY,
            goal="fitness",
            plan_sports="swim,bike,run",
            target_hours=8,
            run_days="tue,wed,thu,sat,sun",
            rest_days="mon,fri",
        )
        plan = pe.build_plan(inputs, _indoor_rider(60.0, 3.95, [3000.0] * 8), what_if_runs=False)
        capped = [x for x in plan["warnings"] if x["id"] == "volume_capped" and "easy cap" in x["detail"]]
        self.assertTrue(capped)
        named = 0
        for w in pe.plan_answer(plan)["weeks"]:
            said = [x["detail"] for x in capped if x["dates"] == [w["start"]]]
            if not said:
                continue
            runs = {s["date"] for s in w["sessions"] if (s.get("sport") or "run") == "run"}
            full = [
                d
                for d in sorted({s["date"] for s in w["sessions"]})
                if d not in runs
                and dt.date.fromisoformat(d).weekday() in (1, 2, 3, 5, 6)
                and sum(1 for s in w["sessions"] if s["date"] == d) == 2
            ]
            if not full:
                self.assertTrue(said[0].startswith("easy runs stop at the easy cap"), said[0])
                continue
            self.assertEqual(
                said[0],
                (
                    f"{' and '.join(full)} already hold{'s' if len(full) == 1 else ''} two sessions of the other sports "
                    f"(at most two a day), so the runs have {len(runs)} of the week's 5 run days: easy runs stop at the "
                    f"easy cap"
                )
                + said[0].split("easy runs stop at the easy cap", 1)[1],
            )
            named += 1
        self.assertTrue(named)


class RerunBaseMixAndGivenCountAreSaid(unittest.TestCase):
    """Owner's 1.2.3 rerun (C): with bike_quality 2 the first base weeks ride one quality ride (the base mix, by
    design) and nothing said so; and a week of that given count left Thursday empty, under its target by less
    than a tenth of the week, with no word."""

    def rider(self, run_km=0.0):
        snap = pm.sample_snapshot(RERUN_DAY, [run_km] * 8 if run_km else [], [3.95] * 8, [])
        return dataclasses.replace(snap, longest_ride_8w_s=pe.Seconds(205 * 60.0))

    def gran_fondo(self, **extra):
        inputs = pt.plan_inputs(
            RERUN_DAY,
            sport="bike",
            race_date="2027-05-02",
            race_distance="custom",
            distance_km=120,
            bike_days="tue,thu,sat",
            long_ride_day="sat",
            **extra,
        )
        return pe.build_plan(inputs, self.rider(), what_if_runs=False)

    def base_mix(self, plan):
        return [x for x in plan["warnings"] if x["id"] == "quality_reduced" and "base mix" in x["detail"]]

    def test_the_gran_fondo_names_its_base_weeks(self):
        plan = self.gran_fondo(bike_quality=2)
        weeks = {w["week"]: w["start"] for w in pe.plan_answer(plan)["weeks"]}
        # owner's 1.2.3 rerun 2: week 1 rides no quality ride at all (too small, quality_too_small says so), so
        # the base mix names weeks 2 and 3 only
        self.assertFalse([s for s in pe.plan_answer(plan)["weeks"][1]["sessions"] if s["role"] == "sweetspot"])
        self.assertEqual(
            self.base_mix(plan),
            [
                {
                    "id": "quality_reduced",
                    "dates": [weeks[2], weeks[3]],
                    "detail": (
                        "2 week(s) plan fewer bike quality sessions than the 2 asked: the base mix plans 1 quality "
                        "ride a week (sweetspot) in the first base weeks (weeks 2 and 3)"
                    ),
                }
            ],
        )
        self.assertEqual(self.base_mix(self.gran_fondo()), [])  # the default count says nothing

    def test_a_week_under_target_with_an_empty_ride_day_says_why(self):
        plan = self.gran_fondo(bike_quality=2)
        said = 0
        for w in pe.plan_answer(plan)["weeks"]:
            b = w["sports"]["bike"]
            rides = {s["weekday"] for s in w["sessions"] if s.get("sport") == "bike"}
            if (
                w["kind"] != "normal"
                or w["phase"] != "base"
                or "thu" in rides
                or b["target_min"] - b["planned_min"] <= 5
            ):
                continue
            self.assertTrue(
                [
                    x
                    for x in plan["warnings"]
                    if x["id"] == "volume_capped"
                    and x["dates"] == [w["start"]]
                    and "under one 45-minute easy ride, so the week has no easy ride" in x["detail"]
                ],
                w["week"],
            )
            said += 1
        self.assertGreaterEqual(said, 2)

    def test_a_half_marathon_with_rides_names_its_base_weeks(self):
        inputs = pt.plan_inputs(
            RERUN_DAY, race_date="2027-04-11", race_distance="half", plan_sports="run,bike", bike_quality=2
        )
        plan = pe.build_plan(inputs, self.rider(35.0), what_if_runs=False)
        said = self.base_mix(plan)
        self.assertEqual(len(said), 1)
        self.assertIn("in the first base weeks (weeks 1, 2 and 3)", said[0]["detail"])

    def test_the_sessions_do_not_change(self):
        plan = self.gran_fondo(bike_quality=2)
        with (
            unittest.mock.patch.multiple(pr.weeks, _say_base_mix=unittest.mock.DEFAULT, count_given=lambda bp: False),
            unittest.mock.patch.object(pr.fill, "count_given", return_value=False),
        ):
            bare = self.gran_fondo(bike_quality=2)
        self.assertEqual(
            [w["sessions"] for w in pe.plan_answer(plan)["weeks"]],
            [w["sessions"] for w in pe.plan_answer(bare)["weeks"]],
        )


if __name__ == "__main__":
    unittest.main()
