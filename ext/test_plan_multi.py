"""Rules v4 step D: multisport plans (plan_multi's coordinator): a triathlon A race and plans that schedule more
than one sport. Standard library only.

The golden plans G13 (a sprint, all three sports), G14 (a 70.3 with plan_sports run,bike: the swims stay on the
Garmin calendar as fixed sessions) and G15 (a full distance) are fictional athletes. Rewrite them with
PLAN_GOLDEN_WRITE=1 python -m unittest test_plan_multi and review the diff.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import unittest

import plan_bike as pb
import plan_engine as pe
import plan_multi as pm
import plan_tools as pt
import plan_tri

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
        "inputs": pe.PlanInputs(race_date=D(2028, 6, 4), sport="tri", race_distance="70.3", tri_preset="70.3",
                                plan_sports=("bike", "run"), run_days=(1, 2, 3, 4, 5, 6), rest_days=(0,)),
        "snapshot": pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M, fixed=_calendar_swims()),
    },
    "G15": {
        "note": "Rules v4 step D: a full-distance triathlon in 33 weeks, all three sports, swims Monday, Wednesday, "
                "Friday and Sunday, no recorded training load (the load cap only reported).",
        "inputs": pe.PlanInputs(race_date=D(2028, 7, 9), sport="tri", race_distance="full", tri_preset="full",
                                run_days=(1, 2, 3, 4, 5, 6), rest_days=(0,), swim_days=(0, 2, 4, 6)),
        "snapshot": pm.sample_snapshot(TODAY, [35, 38, 36, 40, 37, 39, 38, 40], [5, 5.5, 5, 6, 5.5, 6, 5.5, 6],
                                       [5000, 5500, 5000, 5500, 5200, 5600, 5400, 5600], loads=False),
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
                for rule in ("one_session_per_sport_per_day", "max_sessions_per_day", "one_hard_per_day",
                             "brick_shape", "one_run_per_day", "no_adjacent_hard", "slot_matches_sport",
                             "run.growth_cap", "bike.growth_cap", "run.easy_share", "bike.long_cap"):
                    self.assertIn(rule, ids)
                self.assertEqual(plan["invariants"]["failed"], pe.plan_answer(plan)["invariants"]["failed"])
                self.assertTrue(all(x["ok"] for x in pe.check_invariants(plan)))

    def test_g14_plans_no_swim_and_plans_around_the_calendar_swims(self):
        plan = build("G14")
        self.assertFalse(any(s.get("sport") == "swim" for s in sessions(plan)))
        self.assertEqual(plan["race"]["plan_sports"], ["run", "bike"])
        self.assertNotIn("swim", plan["summary"]["by_sport"])
        for f in GOLDEN["G14"]["snapshot"].fixed:
            same_day = [s for s in sessions(plan) if s["date"] == f.date.isoformat() and s["role"] != "race"]
            self.assertLessEqual(len(same_day), 1, f.date)   # at most 2 a day with the calendar's swim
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
        self.assertEqual(by["run"]["sessions"],
                         sum(1 for s in sessions(plan, False) if s.get("sport", "run") == "run" and s["role"] != "race"
                             and not s["key"].endswith("-brick")))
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
        peak = [s["minutes"] for w in full["weeks"] if w["phase"] == "peak" for s in w["sessions"]
                if s["key"].endswith("-brick")]
        self.assertTrue(peak)
        self.assertGreater(max(peak), 30)   # 70.3 and full: up to 45 min in peak weeks

    def test_the_race_is_one_triathlon_session(self):
        plan = build("G13")
        races = [s for s in sessions(plan) if s["role"] == "race"]
        self.assertEqual(len(races), 1)
        self.assertEqual(races[0]["sport"], "tri")
        self.assertEqual(plan["race"]["legs_km"], [0.8, 20.0, 5.0])
        self.assertEqual(plan["race"]["preset"], "sprint")

    def test_assumptions_name_the_race_estimate(self):
        plan = build("G13")
        est = next(a for a in plan["assumptions"] if a["id"] == "race_estimate")
        self.assertGreater(est["minutes"], 60)
        snap = dataclasses.replace(GOLDEN["G13"]["snapshot"], activity_load=(), swims=())
        bare = pe.build_plan(GOLDEN["G13"]["inputs"], snap, what_if_runs=False)
        text = next(a for a in bare["assumptions"] if a["id"] == "race_estimate")["detail"]
        self.assertIn("assumed speeds", text)


class Inputs(unittest.TestCase):
    def test_refusals(self):
        base = GOLDEN["G13"]["inputs"]
        cases = {
            "both": dataclasses.replace(base, legs_m=(750.0, 20000.0, 5000.0)),
            "neither": dataclasses.replace(base, tri_preset=None),
            "preset": dataclasses.replace(base, tri_preset="ironman", race_distance="ironman"),
            "race_distance": dataclasses.replace(base, race_distance="marathon"),
            "b_races": dataclasses.replace(base, b_races=(pe.BRace(D(2028, 2, 1), "run"),)),
            "brick without run": dataclasses.replace(base, plan_sports=("swim", "bike"), brick_day=5),
            "tri inputs on a run": pe.PlanInputs(race_date=D(2028, 3, 12), brick_day=5),
            "swim inputs, no swim": dataclasses.replace(base, plan_sports=("bike", "run"), swim_quality=1),
            "bad legs": dataclasses.replace(base, tri_preset=None, race_distance="custom",
                                            legs_m=(100.0, 20000.0, 5000.0)),
            "plan_sports without the race": pe.PlanInputs(race_date=D(2028, 3, 12), sport="bike",
                                                          race_distance="custom", distance_m=100000.0,
                                                          plan_sports=("run",)),
        }
        for name, inputs in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(pe.PlanError):
                    pe.check_inputs(inputs)

    def test_any_race_sport_with_any_plan_sports(self):
        snap = GOLDEN["G13"]["snapshot"]
        for inputs in (
                pe.PlanInputs(race_date=D(2028, 4, 23), race_distance="half", plan_sports=("bike", "run")),
                pe.PlanInputs(race_date=D(2028, 4, 15), sport="bike", race_distance="custom", distance_m=160000.0,
                              plan_sports=("bike", "run")),
                pe.PlanInputs(race_date=D(2028, 4, 15), sport="swim", race_distance="custom", distance_m=3800.0,
                              plan_sports=("swim", "run")),
                pe.PlanInputs(race_date=D(2028, 5, 15), sport="tri", race_distance="olympic",
                              tri_preset="olympic", plan_sports=("bike", "run"), brick_day=2)):
            with self.subTest(inputs=inputs.echo()):
                plan = pe.build_plan(inputs, snap, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                planned = {s.get("sport", "run") for s in sessions(plan) if s["role"] != "race"}
                self.assertEqual(planned, set(inputs.sports))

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
        inputs = pt.plan_inputs(TODAY, "2028-03-12", sport="triathlon", tri_preset="sprint", brick_day="sat",
                                swim_days="tue,thu,sat")
        self.assertEqual((inputs.sport, inputs.tri_preset, inputs.race_distance, inputs.brick_day),
                         ("tri", "sprint", "sprint", 5))
        self.assertEqual(inputs.sports, ("swim", "bike", "run"))
        self.assertEqual(inputs.swim_days, (1, 3, 5))
        legs = pt.plan_inputs(TODAY, "2028-05-12", sport="tri", legs="1.9, 90, 21.1", plan_sports="bike,run")
        self.assertEqual(legs.legs_m, (1900.0, 90000.0, 21100.0))
        self.assertEqual(legs.race_distance, "custom")
        for bad in (dict(sport="tri"), dict(sport="tri", tri_preset="sprint", legs="1,2,3"),
                    dict(sport="tri", tri_preset="ironman"), dict(sport="tri", legs="a,b,c"),
                    dict(sport="run", tri_preset="sprint"), dict(sport="tri", tri_preset="sprint", distance_km="5")):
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
            spec = mp.layout._spec(next(w for w in plan["_check"]["weeks"] if w.start == start),
                                   mp.layout.week_quality[start], start in mp.layout.brick_min, prev or (), {})
            self.assertEqual(plan_tri.layout_problems(dataclasses.replace(spec, long_day={}), layout), [], start)
            prev = tuple(mp.layout._hard_on(layout, 6, start + dt.timedelta(days=6)))

    def test_one_generic_volume_chain(self):
        self.assertFalse(hasattr(pm, "BikePlanner") and not hasattr(pe, "assign_targets_for"))
        import inspect
        self.assertIn("pe.assign_targets_for(", inspect.getsource(pm.assign_targets_for))

    def test_load_cap_cuts_and_holds_with_a_sudden_drop(self):
        snap = pm.sample_snapshot(TODAY, [40, 42, 40, 44, 30, 20, 15, 10], [5, 5, 5, 5, 2, 1, 1, 1],
                                  [3000, 3500, 3000, 3500, 1000, 800, 800, 800])
        inputs = pe.PlanInputs(race_date=D(2028, 4, 23), sport="tri", race_distance="olympic", tri_preset="olympic")
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["acwr"]["enforced"])
        self.assertTrue(plan["acwr"]["cuts"])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("acwr_cut", {w["id"] for w in plan["warnings"]})

    def test_load_rate_fallback(self):
        snap = GOLDEN["G13"]["snapshot"]
        acts = tuple(a for a in snap.activity_load if a.sport != "swim")
        plan = pe.build_plan(GOLDEN["G13"]["inputs"], dataclasses.replace(snap, activity_load=acts),
                             what_if_runs=False)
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
        self.assertEqual(again["weeks"][0]["week"], next(w["week"] for w in first["weeks"]
                                                         if w["start"] == again["weeks"][0]["start"]))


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
                    longs = {s.get("sport", "run"): D.fromisoformat(s["date"]).weekday() for s in w["sessions"]
                             if s["role"] == "long" and s.get("sport", "run") in ("run", "bike")}
                    if len(longs) == 2:
                        self.assertEqual(longs, {"bike": 5, "run": 6}, w["start"])
                        pairs += 1
                    bricks = [s for s in w["sessions"] if s["key"].endswith("-brick")]
                    self.assertTrue(all(D.fromisoformat(s["date"]).weekday() == 5 for s in bricks), w["start"])
                self.assertGreater(pairs, 10)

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
        self.assertEqual(pm._long_pairs(dataclasses.replace(tri, sport="run", plan_sports=("run", "bike"),
                                                            tri_preset=None, race_distance="half"),
                                        [ride, run], {}), set())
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
        inputs = pe.PlanInputs(race_date=D(2028, 3, 12), rest_days=rest,
                               run_days=tuple(d for d in range(7) if d not in rest), **kw)
        return pe.build_plan(inputs, pm.sample_snapshot(TODAY, run_km, [0] * 8, swim_m), what_if_runs=False)

    def week0_swims(self, plan):
        return [s for s in plan["weeks"][0]["sessions"] if s.get("sport") == "swim"]

    def test_one_open_swim_day_with_a_swim_history(self):
        swims = [3000, 3500, 3200, 3600, 3400, 3500, 3600, 3800]
        plan = self.plan([0] * 8, swims, sport="tri", race_distance="sprint", tri_preset="sprint",
                         swim_days=(0, 3))   # Monday rests: Thursday, the day after today, is the only swim day
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        (swim,) = self.week0_swims(plan)
        self.assertEqual(swim["date"], "2027-11-25")
        self.assertLessEqual(swim["km"] * 1000, 0.4 * sum(swims[-4:]) / 4 + 100)   # was 3.5 km

    def test_one_open_swim_day_without_a_swim_history(self):
        for kw in (dict(sport="swim", race_distance="custom", distance_m=1500.0, plan_sports=("swim", "run")),
                   dict(sport="tri", race_distance="sprint", tri_preset="sprint", plan_sports=("swim", "bike", "run"))):
            with self.subTest(sport=kw["sport"]):
                plan = self.plan([20, 22, 21, 24, 22, 25, 23, 24], [0] * 8, rest_days=(1, 6), swim_days=(5, 6), **kw)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertEqual([(s["date"], s["km"]) for s in self.week0_swims(plan)], [("2027-11-27", 1.2)])


if __name__ == "__main__":
    unittest.main()
