"""Fitness plans (release 1.2.2, plan_fitness): a plan with no race that grows toward target hours a week and holds
there. Standard library only.

The golden plans G17 (runs alone, 4 h a week from a small base), G18 (runs, rides and swims, 8 h a week) and G19
(runs and rides already at the target: it holds) are fictional athletes (plan_multi.sample_snapshot). Rewrite them
with `cd ext && PLAN_FITNESS_GOLDEN_WRITE=1 python -m unittest discover -s tests -t tests -p test_plan_fitness.py`
and review the diff (its own variable; the other golden modules rewrite theirs on PLAN_GOLDEN_WRITE, each from its
own setUpModule).
"""

from __future__ import annotations

import collections
import dataclasses
import datetime as dt
import json
import math
import os
import random
import re
import unittest
import unittest.mock

import plan_bike as pb
import plan_engine as pe
import plan_fitness as pf
import plan_multi as pm
import plan_review as pr
import plan_sports
import plan_store as ps
import plan_swim

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN_DIR = os.path.join(HERE, "fixtures", "plan")
D = dt.date
TODAY = D(2027, 11, 29)  # a Monday: week 1 starts today, the eight recorded weeks end yesterday
RUN_KM = [18, 20, 19, 22, 20, 22, 21, 22]
BIKE_H = [2, 2.5, 2, 3, 2.5, 3, 2.5, 3]
SWIM_M = [1800, 2000, 1800, 2200, 2000, 2400, 2200, 2400]


def make_inputs(end, sports, target_hours=None, sport_hours=(), **fields):
    """A fitness plan's PlanInputs for the tests (here, not in plan_fitness: the server builds them from the tool's
    arguments, plan_tools.fitness_inputs): the block's last day, the planned sports, the target (or the
    athlete's own split, whose sum is then the target) and any other input a plan of several sports takes
    (days, quality counts, long days, limits, blocked dates, overrides). Not checked: check_inputs does that."""
    ordered = tuple(s for s in pf.ORDER if s in sports) + tuple(s for s in sports if s not in pf.ORDER)
    given = {str(s): float(h) for s, h in sport_hours}
    hours = tuple((s, given[s]) for s in pf.ORDER if s in given) + tuple(
        (s, h) for s, h in given.items() if s not in pf.ORDER
    )
    total = target_hours if target_hours is not None else (math.fsum(h for _s, h in hours) if hours else None)
    lead = pf.lead_fields(ordered) if ordered and all(s in plan_sports.SPORTS for s in ordered) else {}
    return pf.run_numbers(
        pe.PlanInputs(
            race_date=pf.horizon(end),
            goal=pf.GOAL,
            plan_sports=ordered,
            target_hours=float(total) if total is not None else None,
            sport_hours=hours,
            **{**lead, **fields},
        )
    )


def block(weeks=12, today=TODAY):
    return pf.end_for(today, weeks)


GOLDEN = {
    "G17": {
        "note": "Fitness plan (1.2.2): a fictional runner of about 13 km a week who wants 4 hours of running a "
        "week, runs Tuesday, Thursday, Saturday and Sunday; a 12-week block, recorded loads (the load cap "
        "enforced). The block ends short of the target (target_beyond_block).",
        "inputs": make_inputs(block(), ("run",), 4.0, run_days=(1, 3, 5, 6), rest_days=(0, 2, 4)),
        "snapshot": pm.sample_snapshot(TODAY, [10, 12, 11, 13, 12, 14, 13, 14], [], []),
    },
    "G18": {
        "note": "Fitness plan (1.2.2): a fictional athlete who runs, rides and swims (about 21 km, 2:45 and 2.2 km "
        "a week) and wants 8 hours a week, shared by the recent weeks' hours; every day input the default; "
        "a 12-week block, recorded loads.",
        "inputs": make_inputs(block(), ("run", "bike", "swim"), 8.0),
        "snapshot": pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M),
    },
    "G19": {
        "note": "Fitness plan (1.2.2): a fictional athlete already at the target (about 30 km of running and 3 h "
        "of riding a week; sport_hours run 3.4, bike 3.1): an 8-week block that holds, with its deloads.",
        "inputs": make_inputs(block(8), ("run", "bike"), sport_hours=(("run", 3.4), ("bike", 3.1))),
        "snapshot": pm.sample_snapshot(TODAY, [30, 31, 30, 32, 30, 31, 30, 31], [3, 3, 3, 3.2, 3, 3, 3, 3.2], []),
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
    """PLAN_FITNESS_GOLDEN_WRITE=1 rewrites this module's own goldens before its tests run, never at import
    (the pattern of the other golden modules; test_plan_bike.GoldenWriting reads all five)."""
    if os.environ.get("PLAN_FITNESS_GOLDEN_WRITE") == "1":  # pragma: no cover - a maintainer step
        _write_golden()


_BUILT = {}


def built(name):
    """A golden plan with its "_check", built once (read-only for the tests)."""
    if name not in _BUILT:
        _BUILT[name] = build(name)
    return _BUILT[name]


def answer(name):
    return pe.plan_answer(built(name))


def sessions(plan):
    return [s for w in plan["weeks"] for s in w["sessions"]]


def sport_of(s):
    return s.get("sport") or "run"


def week_volume(w, sport):
    if sport == "run":
        return w.get("target_km"), w.get("planned_km")
    v = (w.get("sports") or {}).get(sport) or {}
    return v.get("target"), v.get("planned")


def fit(sports=("run",), hours=4.0, weeks=12, today=TODAY, **kw):
    return make_inputs(block(weeks, today), sports, hours, **kw)


def plan_for(inputs, snap, **kw):
    return pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False, **kw))


class GoldenFitnessPlans(unittest.TestCase):
    def test_each_golden_plan_is_rebuilt_byte_for_byte(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                with open(golden_path(name), encoding="ascii") as fh:
                    stored = json.load(fh)
                plan = answer(name)
                self.assertEqual(stored["plan"]["content_hash"], plan["content_hash"])
                self.assertEqual(stored["plan"], json.loads(json.dumps(plan)))

    def test_every_invariant_holds_and_the_race_only_ones_are_gone(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                plan = built(name)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                ids = set(plan["invariants"]["checked"])
                for rule in (
                    "fitness.no_race",
                    "fitness.block",
                    "fitness.target",
                    "max_sessions_per_day",
                    "one_hard_per_day",
                    "no_adjacent_hard",
                    "hard_days_in_a_row",
                    "rest_days",
                    "acwr_cap",
                    "run.growth_cap",
                    "run.deload_depth",
                    "run.long_cap",
                    "run.long_step",
                    "run.easy_share",
                ):
                    self.assertIn(rule, ids)
                for rule in ids:
                    self.assertNotIn(rule.rsplit(".", 1)[-1], pf.RACE_ONLY_INVARIANTS)
                self.assertTrue(all(x["ok"] for x in pe.check_invariants(plan)))
                self.assertEqual([x["id"] for x in pe.check_invariants(plan)], plan["invariants"]["checked"])

    def test_no_race_field_session_week_or_word(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                plan = answer(name)
                for key in ("race", "b_races", "race_pacing"):
                    self.assertNotIn(key, plan)
                for key in ("race_date", "race_distance", "goal_time_s", "b_races", "sport", "distance_m"):
                    self.assertNotIn(key, plan["inputs"])
                self.assertEqual(plan["inputs"]["goal"], "fitness")
                self.assertEqual({w["kind"] for w in plan["weeks"]} - {"normal", "deload", "week0"}, set())
                self.assertEqual({w["phase"] for w in plan["weeks"]} - {"base", "build"}, set())
                self.assertFalse(
                    [s for s in sessions(plan) if s["role"] in ("race", "b_race") or s["key"].endswith(("-race", "-b"))]
                )
                texts = (
                    [w["detail"] for w in plan["warnings"]]
                    + [a["detail"] for a in plan["assumptions"]]
                    + [s["structure"] for s in sessions(plan)]
                )
                for text in texts:
                    self.assertIsNone(re.search(r"\brac(e|es|ing)\b|\btaper", text), text)
                self.assertLessEqual(max(s["date"] for s in sessions(plan)), plan["fitness"]["end_date"])

    def test_no_weight_or_calorie_word_anywhere(self):
        """Training only: the roadmap's "no calorie or weight coaching" holds for the plan, the inputs and the
        texts."""
        for name in GOLDEN:
            text = json.dumps(answer(name)).lower()
            for word in ("weight", "calor", "kcal", "bmi", "body fat", "kg"):
                self.assertNotIn(word, text, (name, word))
        for text in (pf.TEXT_SPORTS, pf.TEXT_HOURS, pf.TEXT_RACE_FIELDS, pf.TEXT_SPORT_HOURS, pf.TEXT_QUALITY):
            self.assertIsNone(re.search(r"weight|calor|kcal", text))
        self.assertFalse(
            [f.name for f in dataclasses.fields(pe.PlanInputs) if re.search(r"weight|calor|kcal|body", f.name)]
        )

    def test_g17_grows_from_a_small_base_and_says_the_block_ends_short(self):
        plan = answer("G17")
        run = plan["fitness"]["by_sport"]["run"]
        self.assertEqual((run["start"], run["reached_week"]), (13.2, None))
        self.assertGreater(run["target"], run["block_peak"])
        self.assertGreaterEqual(run["weeks_more"], 1)
        self.assertEqual(plan["feasibility"]["verdict"], "ambitious")
        beyond = next(w for w in plan["warnings"] if w["id"] == "target_beyond_block")
        self.assertIn(f"its biggest week plans {run['block_planned']:g} km", beyond["detail"])
        self.assertEqual(run["block_planned"], max(w["planned_km"] for w in plan["weeks"]))
        self.assertIn(f"at least {run['weeks_more']} more week(s)", beyond["detail"])
        self.assertEqual([w["kind"] for w in plan["weeks"]], (["normal"] * 3 + ["deload"]) * 3)
        last = run["start"]
        for w in plan["weeks"]:
            if w["kind"] == "normal":
                self.assertLessEqual(w["target_km"], round(last * 1.08 + 0.05, 1), w["week"])
                self.assertGreater(w["target_km"], last)
                last = w["target_km"]
            else:
                self.assertLessEqual(w["planned_km"], round(last * 0.78 + 0.05, 1), w["week"])
        self.assertTrue(all(s["date"][-2:] and s["weekday"] in ("tue", "thu", "sat", "sun") for s in sessions(plan)))

    def test_g18_reaches_the_run_and_ride_targets_and_holds_them(self):
        plan = answer("G18")
        by = plan["fitness"]["by_sport"]
        self.assertEqual(plan["fitness"]["split"], "history")
        self.assertAlmostEqual(sum(e["target_hours"] for e in by.values()), 8.0, delta=0.02)
        for sport in ("run", "bike"):
            reached = by[sport]["reached_week"]
            self.assertTrue(reached and reached > 1, by[sport])
            held = [week_volume(w, sport)[0] for w in plan["weeks"] if w["kind"] == "normal" and w["week"] >= reached]
            self.assertGreaterEqual(len(held), 4)
            self.assertEqual(set(held), {by[sport]["target"]}, sport)
            deloads = [week_volume(w, sport)[0] for w in plan["weeks"] if w["kind"] == "deload" and w["week"] > reached]
            self.assertTrue(deloads and all(v < by[sport]["target"] for v in deloads))
        capped = [w["detail"] for w in plan["warnings"] if w["id"] == "peak_capped"]
        # the swims reach theirs too (1.2.2 review: they stopped at two 1500 m swims, 3000 of 3600 m, since each
        # week grew from the two swims the longest-swim cap had cut, not from its target)
        self.assertEqual(len(capped), 3)
        self.assertEqual((by["swim"]["reached_week"], by["swim"]["block_peak"]), (9, 3600.0))
        self.assertEqual(
            [week_volume(w, "swim") for w in plan["weeks"] if w["week"] in (9, 10, 11)],
            [(3500, 3000), (3600, 3600), (3600, 3600)],
        )
        self.assertTrue(all("your fitness target for the" in d and "deloads still apply" in d for d in capped))
        # the hours the weeks plan end at the target
        hours = plan["fitness"]["planned_hours"]
        self.assertEqual(len(hours), 12)
        self.assertTrue(7.0 <= max(hours) <= 8.3, hours)

    def test_g19_holds_from_the_first_week(self):
        plan = answer("G19")
        by = plan["fitness"]["by_sport"]
        self.assertEqual(plan["fitness"]["split"], "given")
        self.assertEqual(plan["feasibility"]["verdict"], "feasible")
        self.assertFalse([w for w in plan["warnings"] if w["id"] in ("target_beyond_block", "target_capped")])
        for sport in ("run", "bike"):
            self.assertIn(by[sport]["reached_week"], (0, 1))
            self.assertEqual(
                {week_volume(w, sport)[0] for w in plan["weeks"] if w["kind"] == "normal"}, {by[sport]["target"]}
            )
        self.assertEqual([w["kind"] for w in plan["weeks"]], ["normal"] * 3 + ["deload"] + ["normal"] * 3 + ["deload"])

    def test_the_golden_days_pass_the_stores_check(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                plan = answer(name)
                self.assertEqual(ps.day_session_problems(plan), [])
                store = ps.MemoryPlanStore()
                fp = store.account_fp("123456")
                pid, version, _ = store.save_preview(
                    fp,
                    None,
                    D.fromisoformat(plan["fitness"]["end_date"]),
                    4,
                    plan["inputs"],
                    plan,
                    plan["content_hash"],
                )
                self.assertEqual((version, store.get_plan(fp, pid)["status"]), (1, "draft"))


class RacePlansUnchanged(unittest.TestCase):
    """The hooks a fitness plan added to the engine files do nothing for a race plan: one golden of each planner
    is rebuilt byte for byte here too (each planner's own module rebuilds all of G1-G16)."""

    def test_one_golden_of_each_planner_is_byte_for_byte_the_same(self):
        import test_plan_bike
        import test_plan_engine
        import test_plan_multi
        import test_plan_swim

        for mod, name in (
            (test_plan_engine, "G2"),
            (test_plan_engine, "G6"),
            (test_plan_bike, "G10"),
            (test_plan_swim, "G12"),
            (test_plan_multi, "G14"),
        ):
            with self.subTest(plan=name):
                case = mod.GOLDEN[name]
                with open(golden_path(name), encoding="ascii") as fh:
                    stored = json.load(fh)
                plan = pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"]))
                self.assertEqual(stored["plan"], json.loads(json.dumps(plan)))

    def test_a_race_plans_inputs_and_echo_have_no_fitness_field(self):
        i = pe.PlanInputs(race_date=D(2028, 2, 25))
        self.assertEqual((i.goal, i.target_hours, i.sport_hours), ("race", None, ()))
        self.assertEqual(set(i.echo()) & {"goal", "end_date", "target_hours", "sport_hours"}, set())
        tri = pe.PlanInputs(race_date=D(2028, 6, 4), sport="tri", race_distance="70.3", tri_preset="70.3")
        self.assertEqual(set(tri.echo()) & {"goal", "end_date", "target_hours", "sport_hours"}, set())
        self.assertFalse(pe.multisport(i))
        self.assertFalse(pm.combined(i))
        self.assertTrue(pm.combined(fit()))
        self.assertTrue(pe.multisport(fit()))

    def test_a_race_plans_rules_never_carry_the_fitness_key(self):
        self.assertNotIn("fitness", pe.RULES)
        weeks, _windows, _warnings = pe.skeleton(pe.PlanInputs(race_date=D(2028, 2, 25)), TODAY, pe.RULES)
        self.assertEqual(weeks[-1].kind, "race")

    def test_the_default_quality_of_a_race_plan_of_several_sports_is_unchanged(self):
        half = pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", plan_sports=("bike", "run"))
        self.assertEqual(pm.resolved_quality(half, None), {"bike": 1, "run": 2})
        self.assertEqual(pm.resolved_quality(fit(("run", "bike"), 6.0), None), {"bike": 1, "run": 1})


class Skeleton(unittest.TestCase):
    def rules(self):
        return {**pe.RULES, "fitness": {"base_weeks": pf.FITNESS_RULES["base_weeks"]}}

    def test_base_then_build_with_the_race_plans_deload_cadence_and_no_race_week(self):
        weeks, windows, warnings = pe.skeleton(fit(weeks=14), TODAY, self.rules())
        self.assertEqual((windows, warnings), ([], []))
        self.assertEqual(len(weeks), 14)
        self.assertEqual([w.phase for w in weeks], ["base"] * 4 + ["build"] * 10)
        self.assertEqual([w.kind for w in weeks], (["normal"] * 3 + ["deload"]) * 3 + ["normal"] * 2)
        self.assertEqual(weeks[0].start, TODAY)
        self.assertEqual(weeks[-1].end, block(14))
        self.assertEqual([w.number for w in weeks], list(range(1, 15)))

    def test_a_block_built_midweek_starts_next_monday_and_has_its_whole_weeks(self):
        wed = D(2027, 12, 1)
        weeks, _w, _x = pe.skeleton(fit(weeks=4, today=wed), wed, self.rules())
        self.assertEqual((weeks[0].start, weeks[-1].end, len(weeks)), (D(2027, 12, 6), D(2028, 1, 2), 4))

    def test_a_longer_block_on_the_same_grid_keeps_every_earlier_week(self):
        short, _w, _x = pe.skeleton(fit(weeks=8), TODAY, self.rules())
        later = TODAY + dt.timedelta(days=7 * 6 + 2)
        longer, _w, _x = pe.skeleton(fit(weeks=12, today=later), later, self.rules(), first=TODAY)
        self.assertEqual(len(longer), 19)
        self.assertEqual(
            [(w.number, w.start, w.phase, w.kind) for w in longer[:8]],
            [(w.number, w.start, w.phase, w.kind) for w in short],
        )

    def test_a_block_that_is_over_is_refused(self):
        with self.assertRaises(pe.PlanError) as cm:
            pe.skeleton(fit(weeks=4), TODAY + dt.timedelta(days=40), self.rules())
        self.assertEqual(str(cm.exception), "the block must end after this week")

    def test_the_horizon_is_past_every_rule_that_counts_days_to_a_race(self):
        """race_date is the block's last day + horizon_days: no planner's "N days before the race" rule (the late
        long session, the last quality session) reaches a day of the block."""
        days = int(pf.FITNESS_RULES["horizon_days"])
        # the runs follow the 10K's rules (the supporting distance), the rides and swims their sports' own
        self.assertEqual(pm.MULTI_RULES["support_run_distance"], "10k")
        run_rules = pe.rules_for(pe.RULES, pm.sub_inputs(fit(), "run"))
        for rules in (run_rules, pb.RULES, plan_swim.SWIM_RULES):
            for key in ("late_long_days", "last_quality_days_before_race"):
                self.assertLessEqual(int(rules[key]), days, key)
        end = block()
        self.assertEqual((pf.horizon(end) - end).days, days)
        self.assertEqual(pf.block_end(fit()), end)


class Split(unittest.TestCase):
    SNAP = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M)

    def test_the_athletes_own_split_is_kept(self):
        i = make_inputs(block(), ("run", "bike"), sport_hours=(("bike", 4.0), ("run", 2.0)))
        self.assertEqual((i.target_hours, i.sport_hours), (6.0, (("bike", 4.0), ("run", 2.0))))
        sp = pf.split(i, self.SNAP)
        self.assertEqual((sp.basis, sp.hours), ("given", {"bike": 4.0, "run": 2.0}))
        self.assertEqual(sp.ceiling["bike"], 4 * 3600.0)

    def test_the_default_split_follows_the_recent_hours(self):
        snap = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, [3600] * 8)
        sp = pf.split(fit(("run", "bike", "swim"), 8.0), snap)
        self.assertEqual(sp.basis, "history")
        self.assertAlmostEqual(sum(sp.hours.values()), 8.0, places=6)
        total = sum(sp.recent.values())
        for sport in ("run", "bike", "swim"):
            self.assertAlmostEqual(sp.hours[sport], 8.0 * sp.recent[sport] / total, places=6)
        self.assertGreater(sp.hours["bike"], sp.hours["run"])
        self.assertGreater(sp.hours["run"], sp.hours["swim"])

    def test_no_planned_sport_gets_under_the_smallest_share(self):
        snap = pm.sample_snapshot(TODAY, [40] * 8, [], [600] * 8)
        sp = pf.split(fit(("run", "bike", "swim"), 10.0), snap)
        low = pf.FITNESS_RULES["split_min_share"]
        self.assertAlmostEqual(sp.hours["bike"], 10.0 * low, places=6)  # no ride recorded
        self.assertAlmostEqual(sp.hours["swim"], 10.0 * low, places=6)  # about 5% of the recent hours
        self.assertAlmostEqual(sum(sp.hours.values()), 10.0, places=6)

    def test_a_shared_split_keeps_every_sport_within_its_hour_limits(self):
        fr = pf.FITNESS_RULES
        # 3 h over three sports, nearly all of the recent hours running: each sport still gets its 1 hour
        runner = pm.sample_snapshot(TODAY, [60] * 8, [0.5] * 8, [500] * 8)
        sp = pf.split(fit(("run", "bike", "swim"), 3.0), runner)
        self.assertEqual({s: round(h, 6) for s, h in sp.hours.items()}, {"swim": 1.0, "bike": 1.0, "run": 1.0})
        four = pf.split(fit(("run", "bike", "swim"), 4.0), runner)
        self.assertEqual({s: round(h, 6) for s, h in four.hours.items()}, {"swim": 1.0, "bike": 1.0, "run": 2.0})
        # 14 h for a swimmer who also runs: the swims stop at 6 h and the runs take the rest
        swimmer = pm.sample_snapshot(TODAY, [10] * 8, [], [20000] * 8)
        sp = pf.split(fit(("run", "swim"), 14.0), swimmer)
        self.assertEqual({s: round(h, 6) for s, h in sp.hours.items()}, {"swim": 6.0, "run": 8.0})
        even = pf.split(fit(("run", "swim"), 14.0), pm.sample_snapshot(TODAY, [], [], []))
        self.assertEqual(
            (even.basis, {s: round(h, 6) for s, h in even.hours.items()}), ("even", {"swim": 6.0, "run": 8.0})
        )
        for total, weights in (
            (9.0, {"run": 5.0, "bike": 4.0, "swim": 0.2}),
            (3.0, {"run": 0.0, "bike": 9.0}),
            (14.0, {"run": 9.0, "bike": 0.1, "swim": 9.0}),
            (6.0, {"run": 1.0, "bike": 1.0}),
        ):
            low = {s: max(fr["split_min_share"] * total, fr["sport_hours_min"]) for s in weights}
            got = pf._shared(total, weights, low, fr["sport_hours_max"])
            self.assertAlmostEqual(sum(got.values()), total, places=6)
            for s, h in got.items():
                self.assertTrue(low[s] - 1e-6 <= h <= fr["sport_hours_max"][s] + 1e-6, (total, weights, got))

    def test_no_history_at_all_is_shared_equally(self):
        sp = pf.split(fit(("run", "swim"), 4.0), pm.sample_snapshot(TODAY, [], [], [], lt_pace_s=None))
        self.assertEqual((sp.basis, sp.hours), ("even", {"swim": 2.0, "run": 2.0}))
        self.assertEqual(sp.speed_from, {"run": "assumed", "swim": "assumed"})
        self.assertEqual((sp.ceiling["run"], sp.ceiling["swim"]), (20900.0, 5500.0))  # 5:45/km, 2:10/100 m

    def test_the_run_hours_are_km_at_the_easy_pace_and_the_units_are_whole(self):
        sp = pf.split(fit(("run", "bike", "swim"), 8.0), self.SNAP)
        self.assertEqual(sp.speed_from, {"run": "easy", "swim": "recent"})
        one = pf.split(fit(hours=4.0), self.SNAP)
        self.assertEqual((one.basis, one.hours), ("single", {"run": 4.0}))
        note = next(a for a in answer("G17")["assumptions"] if a["id"] == "fitness_split")["detail"]
        self.assertEqual(note, "4 h a week: run 4 h = 36.0 km at 6:40/km (the middle of your easy pace band)")
        lt = float(self.SNAP.lt_speed_mps)
        self.assertTrue(0.70 * lt <= sp.speed["run"] <= 0.80 * lt)
        self.assertAlmostEqual(sp.ceiling["run"], sp.hours["run"] * 3600 * sp.speed["run"], delta=50.0)
        self.assertEqual(sp.ceiling["run"] % 100, 0)
        self.assertEqual(sp.ceiling["bike"] % 60, 0)
        self.assertEqual(sp.ceiling["swim"] % 100, 0)
        no_lt = pf.split(fit(), dataclasses.replace(self.SNAP, lt_speed_mps=None))
        self.assertEqual(no_lt.speed_from["run"], "recent")

    def test_the_assumption_says_how_the_hours_were_shared(self):
        plan = plan_for(fit(("run", "bike", "swim"), 8.0), self.SNAP)
        note = next(a for a in plan["assumptions"] if a["id"] == "fitness_split")["detail"]
        self.assertIn("8 h a week shared by your recent weeks' hours per sport, no sport under 15% or 1 h: ", note)
        self.assertIn("(the middle of your easy pace band)", note)
        self.assertIn("(your recent mean)", note)
        by = plan["fitness"]["by_sport"]
        self.assertIn(f"= {by['run']['target']} km at ", note)
        self.assertIn(f"= {int(by['bike']['target'])} min", note)


class Inputs(unittest.TestCase):
    def refused(self, inputs):
        with self.assertRaises(pe.PlanError) as cm:
            pe.check_inputs(inputs)
        return str(cm.exception)

    def test_a_valid_plan_of_each_sport_set_passes(self):
        for sports, hours in (
            (("run",), 3.0),
            (("bike",), 5.0),
            (("swim",), 2.0),
            (("run", "bike"), 6.0),
            (("bike", "swim"), 5.0),
            (("run", "bike", "swim"), 9.0),
        ):
            with self.subTest(sports=sports):
                i = fit(sports, hours)
                pe.check_inputs(i)
                self.assertEqual(i.sport, pf.lead_sport(sports))
                self.assertEqual(i.plan_sports, tuple(s for s in ("swim", "bike", "run") if s in sports))

    def test_the_sports_and_the_hours_are_required_and_bounded(self):
        self.assertEqual(self.refused(dataclasses.replace(fit(), plan_sports=())), pf.TEXT_SPORTS)
        self.assertEqual(self.refused(dataclasses.replace(fit(), plan_sports=("run", "row"))), pf.TEXT_SPORTS)
        text = pf.TEXT_HOURS.format(lo=1, hi=14)
        self.assertEqual(self.refused(dataclasses.replace(fit(), target_hours=None)), text)
        self.assertEqual(self.refused(fit(hours=0.5)), text)
        self.assertEqual(self.refused(fit(("run", "bike"), 14.5)), text)
        self.assertEqual(self.refused(fit(hours=float("nan"))), text)
        self.assertEqual(
            self.refused(fit(("run", "bike", "swim"), 2.5)),
            "target_hours must be at least 3 for 3 sports (each sport at least 1 a week)",
        )
        self.assertEqual(self.refused(fit(hours=9.0)), "target_hours for run alone is at most 8")
        self.assertEqual(self.refused(fit(("swim",), 7.0)), "target_hours for swim alone is at most 6")

    def test_the_split_names_every_planned_sport_within_its_limits_and_adds_up(self):
        text = pf.TEXT_SPORT_HOURS.format(lo=1, run=8, bike=12, swim=6)
        for hours in (
            (("run", 3.0),),
            (("run", 3.0), ("bike", 2.0), ("swim", 1.0)),
            (("run", 0.5), ("bike", 3.0)),
            (("run", 9.0), ("bike", 3.0)),
            (("run", 2.0), ("run", 2.0)),
        ):
            with self.subTest(hours=hours):
                self.assertEqual(self.refused(make_inputs(block(), ("run", "bike"), sport_hours=hours)), text)
        both = make_inputs(block(), ("run", "bike"), 7.0, sport_hours=(("run", 3.0), ("bike", 3.0)))
        self.assertEqual(self.refused(both), pf.TEXT_SUM)

    def test_race_fields_are_refused(self):
        for change in (
            {"goal_time_s": 3600},
            {"b_races": (pe.BRace(D(2028, 1, 9), "run"),)},
            {"course_id": 7},
            {"race_distance": "half"},
            {"sport": "bike"},
            {"distance_m": 5000.0},
            {"tri_preset": "sprint"},
            {"brick_day": 5},
        ):
            with self.subTest(change=change):
                self.assertEqual(self.refused(dataclasses.replace(fit(), **change)), pf.TEXT_RACE_FIELDS)

    def test_at_most_one_quality_session_a_week_per_sport(self):
        text = pf.TEXT_QUALITY.format(n=1)
        self.assertEqual(self.refused(dataclasses.replace(fit(), quality_per_week=2, quality_given=("run",))), text)
        self.assertEqual(self.refused(dataclasses.replace(fit(("bike",), 4.0), bike_quality=2)), text)
        self.assertEqual(
            self.refused(dataclasses.replace(fit(("swim",), 2.0), swim_quality=2, quality_given=("swim",))), text
        )
        pe.check_inputs(dataclasses.replace(fit(), quality_per_week=0))
        pe.check_inputs(dataclasses.replace(fit(), quality_per_week=1, quality_given=("run",)))
        # the run default (2, not given) is the plan's own default, one
        self.assertEqual(pm.resolved_quality(fit(), None), {"run": 1})

    def test_the_block_ends_on_a_sunday_and_other_goals_are_refused(self):
        bad = dataclasses.replace(fit(), race_date=fit().race_date + dt.timedelta(days=1))
        self.assertEqual(self.refused(bad), "a fitness block ends on a Sunday")
        self.assertEqual(self.refused(dataclasses.replace(fit(), goal="weight")), "goal must be race or fitness")

    def test_the_sports_own_checks_still_run(self):
        self.assertEqual(self.refused(dataclasses.replace(fit(), long_run_day=9)), "long_run_day must be a weekday")
        self.assertIn("bike_days", self.refused(dataclasses.replace(fit(), bike_days=(1, 2))))
        self.assertIn("no run day is left", self.refused(dataclasses.replace(fit(), run_days=(0,), rest_days=(0,))))

    def test_the_echo_has_the_fitness_fields_and_parses_back(self):
        i = make_inputs(
            block(),
            ("run", "swim"),
            sport_hours=(("run", 3.0), ("swim", 1.5)),
            swim_days=(0, 2, 4),
            rest_days=(5,),
            quality_per_week=0,
            blocked_dates=(D(2027, 12, 24),),
            overrides=(pe.Override("rest", date=D(2027, 12, 8)),),
        )
        echo = i.echo()
        self.assertEqual(list(echo)[:4], ["goal", "end_date", "target_hours", "sport_hours"])
        self.assertEqual(
            (echo["goal"], echo["end_date"], echo["target_hours"], echo["sport_hours"]),
            ("fitness", block().isoformat(), 4.5, {"swim": 1.5, "run": 3.0}),
        )
        self.assertEqual(echo["plan_sports"], ["swim", "run"])
        back = pr.inputs_from_echo(json.loads(json.dumps(echo)))
        self.assertEqual(back, i)
        self.assertEqual(back.echo(), echo)
        self.assertTrue(pf.is_fitness(echo))
        self.assertTrue(pf.is_fitness({"inputs": echo}))
        self.assertFalse(pf.is_fitness(pe.PlanInputs(race_date=D(2028, 2, 25)).echo()))
        with self.assertRaises(ValueError):
            pf.echo_fields({"goal": "fitness", "plan_sports": [], "end_date": "2028-02-20", "target_hours": 3})


class Rules(unittest.TestCase):
    SNAP = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M)

    def test_base_weeks_plan_nothing_at_or_above_threshold_in_any_sport(self):
        plan = answer("G18")
        hard = {"run": pe.QUALITY_ROLES, "bike": ("threshold", "intervals"), "swim": plan_swim.QUALITY_SWIMS}
        for w in plan["weeks"]:
            if w["phase"] == "base":
                self.assertFalse([s["key"] for s in w["sessions"] if s["role"] in hard[sport_of(s)]], w["week"])
        build = [s for w in plan["weeks"] if w["phase"] == "build" for s in w["sessions"]]
        self.assertTrue([s for s in build if sport_of(s) == "run" and s["role"] in pe.QUALITY_ROLES])

    def test_at_most_one_quality_session_a_week_per_sport_and_two_sessions_a_day(self):
        quality = {"run": pe.QUALITY_ROLES, "bike": pb.QUALITY_ROLES, "swim": plan_swim.QUALITY_SWIMS}
        for name in GOLDEN:
            plan = answer(name)
            self.assertEqual(set(plan["quality_resolved"].values()), {1})
            for w in plan["weeks"]:
                for sport in plan["quality_resolved"]:
                    n = sum(1 for s in w["sessions"] if sport_of(s) == sport and s["role"] in quality[sport])
                    self.assertLessEqual(n, 1, (name, w["week"], sport))
                days = [s["date"] for s in w["sessions"]]
                self.assertLessEqual(max((days.count(d) for d in days), default=0), 2)

    def test_most_of_every_week_is_easy(self):
        for name in GOLDEN:
            for w in answer(name)["weeks"]:
                total = sum(s["minutes"] for s in w["sessions"])
                hard = sum(
                    s["minutes"] for s in w["sessions"] if s["role"] in ("threshold", "intervals", "sweetspot", "mp")
                )
                if total:
                    self.assertLessEqual(hard / total, 0.35, (name, w["week"]))  # whole quality sessions, warm-up too

    def test_every_sport_grows_within_the_growth_cap_and_deloads_stay_low(self):
        g = 1 + float(pe.RULES["growth_max"])
        slack = {"run": 0.1, "bike": 1.0, "swim": 100.0}
        for name in GOLDEN:
            plan = answer(name)
            for sport, entry in plan["fitness"]["by_sport"].items():
                last = float(entry["start"])
                for w in plan["weeks"]:
                    target, _planned = week_volume(w, sport)
                    if w["kind"] == "normal":
                        self.assertLessEqual(target, last * g + slack[sport], (name, sport, w["week"]))
                        last = max(last, float(target)) if target >= last else float(target)
                    else:
                        self.assertLess(target, last, (name, sport, w["week"]))

    def test_a_sport_already_over_its_share_holds_its_start_and_says_so(self):
        snap = pm.sample_snapshot(TODAY, [45] * 8, [3] * 8, [])
        plan = plan_for(make_inputs(block(), ("run", "bike"), sport_hours=(("run", 2.0), ("bike", 4.0))), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        run = plan["fitness"]["by_sport"]["run"]
        self.assertEqual((run["reached_week"], run["start"], run["block_peak"]), (0, 45.0, 45.0))
        self.assertLess(run["target"], 45.0)
        said = next(w for w in plan["warnings"] if w["id"] == "target_at_start")
        self.assertIn("your recent runs (45 km a week) are already over the target's run share", said["detail"])
        self.assertIn("never plans a normal week under the start", said["detail"])
        self.assertEqual({w["target_km"] for w in plan["weeks"] if w["kind"] == "normal"}, {45.0})
        self.assertIsNotNone(plan["fitness"]["by_sport"]["bike"]["reached_week"])

    def test_a_new_sport_starts_at_its_planners_start_and_the_verdict_says_so(self):
        snap = pm.sample_snapshot(TODAY, RUN_KM, [], [])
        plan = plan_for(fit(("run", "bike"), 5.0), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertTrue([w for w in plan["warnings"] if w["id"] == "sport_new"])
        self.assertEqual(plan["feasibility"]["verdict"], "ambitious")
        self.assertIn("base_min", [c["id"] for c in plan["feasibility"]["checks"] if not c["ok"]])
        self.assertEqual(plan["fitness"]["by_sport"]["bike"]["start"], pb.RULES["start_v0_s"] / 60)

    def test_a_runner_under_the_run_start_starts_there(self):
        """Under 4 km a week the run planner has no week to plan (a 3 km week holds no 4 km run: every later week
        collapsed), and the coordinator's own start for a new runner beside a race is 15 km a week."""
        for km0, said in ((0, "(0 km)"), (3, "(3 km)"), (7.5, "(7.5 km)")):
            with self.subTest(km0=km0):
                snap = pm.sample_snapshot(TODAY, [km0] * 8, [], [])
                plan = pe.build_plan(fit(hours=3.0), snap, what_if_runs=False)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                new = [w for w in plan["warnings"] if w["id"] == "sport_new"]
                self.assertEqual(len(new), 1)
                self.assertEqual(
                    new[0]["detail"], f"under 8 km of running a week recorded {said}: the runs start at 8 km a week"
                )
                self.assertEqual(plan["fitness"]["by_sport"]["run"]["start"], 8.0)
                self.assertEqual(plan["weeks"][0]["target_km"], 8.6)
                self.assertTrue(all(w["target_km"] > 0 for w in plan["weeks"]))
                self.assertIn("base_min", [c["id"] for c in plan["feasibility"]["checks"]])
                # plan_assess still shows the weeks as recorded
                history = pe.assess(fit(hours=3.0), snap)["per_sport"]["run"]["history"]
                self.assertEqual({h["km"] for h in history}, {float(km0)})
        at = pe.build_plan(fit(hours=3.0), pm.sample_snapshot(TODAY, [8] * 8, [], []), what_if_runs=False)
        self.assertFalse([w for w in at["warnings"] if w["id"] == "sport_new"])
        swims = pe.build_plan(fit(("swim",), 2.0), pm.sample_snapshot(TODAY, [], [], [3000] * 8), what_if_runs=False)
        self.assertFalse([w for w in swims["warnings"] if "running" in w["detail"]])

    def test_the_load_ratios_stop_at_the_blocks_last_day(self):
        """race_date is 14 days after the block: the days after the last week are no days of the plan. A new
        rider with one ride day failed acwr_cap on them (no week owns them, so nothing could be cut or held)."""
        snap = pm.sample_snapshot(TODAY, [25, 20, 34, 28, 26, 20, 18, 25], [], [4500] * 8)
        i = dataclasses.replace(fit(("bike",), 2.8), bike_days=(6,), run_days=(0, 3, 5, 6), rest_days=(1, 2, 4))
        plan = pe.build_plan(i, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        end = plan["fitness"]["end_date"]
        self.assertLessEqual(plan["acwr"]["planned_max"]["date"], end)
        self.assertTrue(all(h["date"] <= end for h in plan["acwr"]["held"]))
        mp = plan["_check"]["multi"]
        self.assertEqual(max(d for d, _r in mp.ratios()).isoformat(), end)
        for w in plan["warnings"]:
            self.assertTrue(all(d <= end for d in w["dates"]), w["id"])

    def test_the_load_caps_answer_has_no_b_race_field(self):
        for name in GOLDEN:
            acwr = answer(name)["acwr"]
            self.assertNotIn("b_races", acwr)
            self.assertNotIn("b_race_minutes", acwr["rules"])
            self.assertEqual(acwr["rules"]["max"], 1.3)
            self.assertTrue(acwr["enforced"])

    def test_assess_leaves_out_the_lead_sports_race_numbers(self):
        out = pe.assess(fit(("run", "bike"), 6.0), self.SNAP)
        self.assertNotIn("prediction", out["per_sport"]["run"])
        rides = pe.assess(fit(("bike",), 4.0), self.SNAP)
        self.assertNotIn("event_minutes", rides["per_sport"]["bike"])
        self.assertIn("ftp_w", rides["per_sport"]["bike"])

    def test_a_swim_target_over_the_weekly_swim_limit_is_said(self):
        # owner's decision 5: the limit is a fitness plan's own, 12,000 m a week (until then a supporting swim's
        # 6000 m). 5 hours of swimming at 1:40/100 m are 18,000 m
        snap = pm.sample_snapshot(TODAY, [], [], [9000] * 8, swim_pace_s=100.0)
        plan = plan_for(fit(("swim",), 5.0), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        swim = plan["fitness"]["by_sport"]["swim"]
        self.assertEqual((swim["target"], swim["capped_at"]), (18000.0, 12000.0))
        self.assertNotIn("weeks_more", swim)
        said = next(w for w in plan["warnings"] if w["id"] == "target_capped")
        self.assertIn("is over the most a fitness plan plans of them in a week, 12000 m", said["detail"])
        self.assertFalse([w for w in plan["warnings"] if w["id"] == "target_beyond_block"])
        volumes = [week_volume(w, "swim")[0] for w in plan["weeks"]]
        self.assertEqual(max(volumes), 12000)  # it grows to the limit and holds there
        self.assertEqual((pf.FITNESS_RULES["swim_week_max_m"], pf.fixed_cap("swim", pe.RULES)), (12000.0, 12000.0))
        self.assertIsNone(pf.fixed_cap("run", pe.RULES))
        held = next(w["detail"] for w in plan["warnings"] if w["id"] == "peak_capped")
        self.assertEqual(
            held,
            "weekly swim volume held at 12000 m: the most swimming a week a fitness plan plans; "
            "the larger of 1.3 x the biggest week of the last 8 (9000 m) and the start + 6000 m "
            "would be 15000 m; deloads still apply",
        )

    def test_a_capped_swim_target_the_block_ends_under_says_how_far(self):
        """1.2.3 app test: 6 hours of swimming (18,000 m, capped at 12,000 m) from 4000 m a week: the block peaks
        at 7400 m, and the plan said only target_capped, as if the swims reached the cap; feasibility's limit was
        the target the plan never grows toward. The block now says what it reaches and the weeks more to the cap,
        and the limit is the cap."""
        snap = pm.sample_snapshot(TODAY, [], [], [4000] * 8)
        plan = plan_for(fit(("swim",), 6.0), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        swim = plan["fitness"]["by_sport"]["swim"]
        self.assertEqual(
            (swim["target"], swim["capped_at"], swim["block_peak"], swim["block_planned"]),
            (18000.0, 12000.0, 7400.0, 7300.0),
        )
        self.assertEqual(swim["weeks_more"], 9)  # 7 weeks of 8% from 7400 m to 11,900 m, and 2 deloads
        self.assertTrue([w for w in plan["warnings"] if w["id"] == "target_capped"])
        said = [w for w in plan["warnings"] if w["id"] == "target_beyond_block"]
        self.assertEqual(len(said), 1)
        self.assertEqual(
            said[0]["detail"],
            (
                "the swims do not reach 12000 m a week, the most a fitness plan plans of them, in this block: its "
                "biggest week plans 7300 m; each sport grows by its weekly growth cap and never past its own ceiling "
                "from your recent weeks, with a deload every 4th week; at least 9 more week(s) after it. Preview the "
                "plan again when the block ends: the next block starts from the weeks you did"
            ),
        )
        self.assertEqual(
            plan["feasibility"]["checks"],
            [
                {
                    "id": "target_reached",
                    "sport": "swim",
                    "level": "warn",
                    "ok": False,
                    "value": 7400.0,
                    "limit": 12000.0,
                }
            ],
        )

    def test_a_swim_share_over_6000_m_is_planned(self):
        """Owner's decision 5: 3 hours of swimming (10,800 m at 1:40/100 m) from 4000 m a week was held at a
        supporting swim's 6000 m a week and said target_capped. The weeks now grow past 6000 m, under the growth
        cap and the swimmer's own ceiling (the start + 6000 m), and the long swim keeps its cap."""
        snap = pm.sample_snapshot(TODAY, [], [], [4000] * 8, swim_pace_s=100.0)
        plan = plan_for(fit(("swim",), 3.0), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        swim = plan["fitness"]["by_sport"]["swim"]
        self.assertEqual(swim["target"], 10800.0)
        self.assertNotIn("capped_at", swim)
        self.assertFalse([w for w in plan["warnings"] if w["id"] == "target_capped"])
        self.assertGreater(swim["block_peak"], 6000)
        self.assertLessEqual(swim["block_peak"], 4000 + 6000)  # the swimmer's own ceiling
        normal = [week_volume(w, "swim")[0] for w in plan["weeks"] if w["kind"] == "normal"]
        for before, after in zip(normal, normal[1:]):  # the growth cap, week to week
            self.assertLessEqual(after, max(before, 4000) * 1.08 + 100, (before, after))
        beyond = next(w["detail"] for w in plan["warnings"] if w["id"] == "target_beyond_block")
        self.assertIn("the swims do not reach their target of 10800 m a week (3 h) in this block", beyond)

    def test_the_long_swim_keeps_its_cap_under_the_higher_ceiling(self):
        # the long swim: 1.1 x the longest recent swim, at least 1500 m, at most 4200 m, whatever the week's size
        snap = pm.sample_snapshot(TODAY, [], [], [9000] * 8, swim_pace_s=100.0)
        built = pe.build_plan(fit(("swim",), 5.0), snap, what_if_runs=False)
        ctx = built["_check"]["multi"].planners["swim"].ctx
        cap = plan_swim.long_cap_m(ctx)
        self.assertEqual(cap, max(1500.0, min(1.1 * float(ctx.longest), 4200.0)))
        longs = [s["m"] for s in sessions(pe.plan_answer(built)) if s["role"] == "long"]
        self.assertTrue(longs)
        self.assertLessEqual(max(longs), cap)

    def test_a_race_plans_supporting_swim_keeps_its_6000_m(self):
        # a 10K with swims: the supporting swim's ceiling is still 4 x the 1500 m it is sized for
        inputs = pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="10k", plan_sports=("run", "swim"))
        plan = plan_for(inputs, pm.sample_snapshot(TODAY, [30] * 8, [], [5500] * 8))
        self.assertLessEqual(max(week_volume(w, "swim")[0] for w in plan["weeks"]), 6000)
        self.assertEqual(
            plan_swim.ceiling_cap_m(
                dataclasses.replace(inputs, sport="swim", race_distance="custom", distance_m=1500.0), pe.RULES
            ),
            6000.0,
        )

    def test_every_swim_is_sized_from_the_history_alone_or_beside_other_sports(self):
        """A fitness plan has no swim race: a plan of swims alone caps its long swim as a supporting swim does
        (1.1 x the longest recent swim, 1500 to 4200 m), not at 1.1 x a 1500 m race."""
        snap = pm.sample_snapshot(TODAY, [], [], [5600] * 8)  # two swims of 2800 m a week
        plan = plan_for(dataclasses.replace(fit(("swim",), 2.0), swim_days=(0, 2, 4), rest_days=(6,)), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        longs = [s["m"] for s in sessions(plan) if s["role"] == "long"]
        self.assertTrue(longs)
        self.assertGreater(max(longs), 1650)
        self.assertLessEqual(max(longs), 1.1 * 2800)

    def test_a_ride_is_at_most_a_supporting_rides_cap_also_when_the_rides_lead(self):
        snap = dataclasses.replace(pm.sample_snapshot(TODAY, [], [9] * 8, []), longest_ride_8w_s=pe.Seconds(5 * 3600))
        plan = plan_for(fit(("bike",), 10.0), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        cap = pm.MULTI_RULES["support_long_ride_s"] / 60
        self.assertEqual(max(s["minutes"] for s in sessions(plan)), cap)
        self.assertFalse([a for a in plan["assumptions"] if a["id"] == "event_duration"])

    def test_blocked_dates_rest_days_and_overrides_apply(self):
        i = dataclasses.replace(
            fit(("run", "bike"), 6.0),
            blocked_dates=(D(2027, 12, 7), D(2027, 12, 8)),
            overrides=(pe.Override("rest", date=D(2027, 12, 16)),),
        )
        plan = plan_for(i, self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        days = {s["date"] for s in sessions(plan)}
        self.assertFalse(days & {"2027-12-07", "2027-12-08", "2027-12-16"})
        self.assertFalse([s for s in sessions(plan) if s["weekday"] in ("mon", "fri")])
        self.assertEqual(len(plan["overrides"]["applied"]), 1)
        more = dataclasses.replace(
            fit(("run", "bike"), 6.0),
            overrides=(pe.Override("cap_week_km", week_start=D(2027, 12, 6), km=90.0, sport="run"),),
        )
        refused = plan_for(more, self.SNAP)["overrides"]
        self.assertEqual((refused["applied"], len(refused["refused"])), ([], 1))

    def test_the_calendars_own_sessions_stay_and_count(self):
        club = tuple(
            pe.FixedSession(TODAY + dt.timedelta(days=7 * k + 2), "bike", hard=True, minutes=75.0) for k in range(3)
        )
        snap = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, [], fixed=club)
        plan = plan_for(fit(("run", "bike"), 6.0), snap)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        club_days = {f.date.isoformat() for f in club}
        self.assertFalse([s for s in sessions(plan) if s["date"] in club_days and sport_of(s) == "bike"])
        self.assertTrue([w for w in plan["warnings"] if w["id"].startswith("calendar_")])

    def test_a_plan_without_recorded_loads_reports_the_cap_only(self):
        plan = plan_for(fit(("run", "bike"), 6.0), pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, [], loads=False))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertFalse(plan["acwr"]["enforced"])
        self.assertIn("acwr_cap", [x["id"] for x in plan["invariants"]["not_enforced"]])

    def test_the_same_inputs_give_the_same_hash_and_the_fitness_rules_version_counts(self):
        a, b = plan_for(fit(), self.SNAP), plan_for(fit(), self.SNAP)
        self.assertEqual(a["content_hash"], b["content_hash"])
        self.assertNotEqual(a["content_hash"], pe.content_hash(pe.RULES_VERSION, a["inputs"], a["weeks"]))
        self.assertEqual(
            a["content_hash"],
            pe.content_hash(pe.RULES_VERSION, {**a["inputs"], "fitness_rules": pf.FITNESS_RULES_VERSION}, a["weeks"]),
        )
        self.assertEqual(a["fitness"]["rules"], pf.FITNESS_RULES_VERSION)
        self.assertNotEqual(a["content_hash"], plan_for(fit(hours=4.5), self.SNAP)["content_hash"])


class LongRideBeforeTheLongRun(unittest.TestCase):
    """Owner's decision 6: a fitness plan of runs and rides may hold the triathlon's pair, the long ride the day
    before the long run (plan_tri's long_pair, and nothing wider), so the default long ride is on Saturday
    before Sunday's long run. Until then the long ride of G18 and G19 was on Tuesday or Thursday."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M)

    @staticmethod
    def longs(plan, sport):
        """{week start: the weekday of the week's long session of `sport`}"""
        return {
            w["start"]: D.fromisoformat(s["date"]).weekday()
            for w in plan["weeks"]
            for s in w["sessions"]
            if sport_of(s) == sport and s["role"] == "long"
        }

    @staticmethod
    def adjacent_hard_land(plan):
        """Every (day, next day) pair that holds a hard or long run or ride on both days."""
        hard = {}
        for s in sessions(plan):
            if s["hard_or_long"] and sport_of(s) in ("run", "bike"):
                hard.setdefault(D.fromisoformat(s["date"]), []).append((sport_of(s), s["role"]))
        one = dt.timedelta(days=1)
        return {(d, d + one): (hard[d], hard[d + one]) for d in sorted(hard) if d + one in hard}

    def assert_only_the_pair(self, plan):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        for name in ("no_adjacent_hard", "hard_days_in_a_row", "one_hard_per_day"):
            self.assertIn(name, plan["invariants"]["checked"])
        for (day, _next), (first, second) in self.adjacent_hard_land(plan).items():
            # the long ride, then the long run, each its day's only hard land session: never the other way round
            self.assertEqual((first, second), ([("bike", "long")], [("run", "long")]), day)

    def test_the_goldens_long_rides_are_on_saturday(self):
        for name in ("G18", "G19"):
            plan = answer(name)
            rides, runs = self.longs(plan, "bike"), self.longs(plan, "run")
            self.assertEqual(set(rides.values()), {5}, name)
            self.assertEqual(set(runs.values()), {6}, name)
            self.assertEqual(len(rides), len(plan["weeks"]), name)  # every week has its long ride
            self.assert_only_the_pair(plan)
            self.assertEqual(len(self.adjacent_hard_land(plan)), len(plan["weeks"]), name)

    def test_a_long_ride_day_the_athlete_gives_is_kept(self):
        for day in (1, 2, 3):
            plan = plan_for(dataclasses.replace(fit(("run", "bike"), 6.0), long_ride_day=day), self.SNAP)
            self.assertEqual(set(self.longs(plan, "bike").values()), {day})
            self.assert_only_the_pair(plan)
        # Saturday given, as the default: the same plan
        given = plan_for(dataclasses.replace(fit(("run", "bike"), 6.0), long_ride_day=5), self.SNAP)
        self.assertEqual(given["weeks"], plan_for(fit(("run", "bike"), 6.0), self.SNAP)["weeks"])

    def test_days_that_do_not_allow_it_leave_the_ride_elsewhere(self):
        # no ride on Saturday: the long ride takes one of the ride days, a day apart from the long run
        plan = plan_for(dataclasses.replace(fit(("run", "bike"), 6.0), bike_days=(1, 2, 3)), self.SNAP)
        self.assertLessEqual(set(self.longs(plan, "bike").values()), {1, 2, 3})
        self.assertEqual(self.adjacent_hard_land(plan), {})
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        # the long run on Saturday: the ride's default day is taken, and the pair never turns round (no long run
        # the day before the long ride)
        sat = plan_for(dataclasses.replace(fit(("run", "bike"), 6.0), long_run_day=5), self.SNAP)
        self.assertEqual(set(self.longs(sat, "run").values()), {5})
        rides = self.longs(sat, "bike")
        self.assertTrue(rides)
        self.assertNotIn(6, set(rides.values()))
        self.assert_only_the_pair(sat)

    def test_only_a_fitness_plan_of_runs_and_rides(self):
        self.assertTrue(pm.long_pair_allowed(fit(("run", "bike"), 6.0)))
        self.assertTrue(pm.long_pair_allowed(fit(("run", "bike", "swim"), 8.0)))
        self.assertFalse(pm.long_pair_allowed(fit(("run", "swim"), 5.0)))
        self.assertFalse(pm.long_pair_allowed(fit(("bike",), 4.0)))
        # a race with a supporting ride keeps its long sessions a day apart
        half = pe.PlanInputs(race_date=D(2028, 3, 12), race_distance="half", plan_sports=("run", "bike"))
        self.assertFalse(pm.long_pair_allowed(half))
        plan = plan_for(half, self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertEqual(self.adjacent_hard_land(plan), {})
        self.assertTrue(
            pm.long_pair_allowed(
                pe.PlanInputs(race_date=D(2028, 3, 12), sport="tri", race_distance="sprint", tri_preset="sprint")
            )
        )

    def test_the_pair_costs_no_session(self):
        # Saturday is tried with the same quality counts and long sessions as any other day: with the ride's
        # long day searched as before (Saturday closed to it), the plan has no more sessions of any role
        for sports, hours in ((("run", "bike"), 6.0), (("run", "bike", "swim"), 8.0)):
            now = plan_for(fit(sports, hours), self.SNAP)
            with (
                unittest.mock.patch.object(pm.layout, "long_pair_allowed", lambda i: i.sport == "tri"),
                unittest.mock.patch.object(pm.weeks, "long_pair_allowed", lambda i: i.sport == "tri"),
            ):
                before = plan_for(fit(sports, hours), self.SNAP)
            self.assertNotEqual(self.longs(before, "bike"), self.longs(now, "bike"))
            self.assertNotIn(5, set(self.longs(before, "bike").values()))

            def count(plan):
                return (
                    sum(1 for s in sessions(plan) if s["role"] == "long"),
                    sum(1 for s in sessions(plan) if s["hard_or_long"] and s["role"] != "long"),
                )

            self.assertGreaterEqual(count(now)[0], count(before)[0], sports)
            self.assertGreaterEqual(count(now)[1], count(before)[1], sports)


class Invariants(unittest.TestCase):
    """The fitness plan's own checks fail on a plan that breaks them (each on a copy of G18's answer)."""

    def check(self, change):
        plan = dict(built("G18"))
        plan["weeks"] = json.loads(json.dumps(plan["weeks"]))
        change(plan)
        return {x["id"]: x for x in pe.check_invariants(plan)}

    def test_a_race_session_week_or_field_fails_no_race(self):
        def race_session(plan):
            plan["weeks"][-1]["sessions"].append({"key": "20280220-race", "date": "2028-02-20", "role": "race"})

        def taper_week(plan):
            plan["weeks"][-1]["kind"] = "taper"

        def peak_phase(plan):
            plan["weeks"][-2]["phase"] = "peak"

        def after_end(plan):
            plan["weeks"][-1]["sessions"].append({"key": "20280222-run", "date": "2028-02-22", "role": "easy"})

        def race_block(plan):
            plan["race"] = {"date": "2028-03-05"}

        for change, word in (
            (race_session, "a race session"),
            (taper_week, "kind taper"),
            (peak_phase, "phase peak"),
            (after_end, "after the block's last day 2028-02-20"),
            (race_block, "the answer has race"),
        ):
            with self.subTest(change=change.__name__):
                got = self.check(change)["fitness.no_race"]
                self.assertFalse(got["ok"])
                self.assertIn(word, got["detail"])

    def test_four_normal_weeks_in_a_row_fail_the_block(self):
        def no_deload(plan):
            plan["weeks"][3]["kind"] = "normal"

        got = self.check(no_deload)["fitness.block"]
        self.assertFalse(got["ok"])
        self.assertIn("normal weeks in a row", got["detail"])

    def test_a_week_over_the_target_fails(self):
        def big_run_week(plan):
            plan["weeks"][8]["target_km"] = 60.0

        def big_ride_week(plan):
            plan["weeks"][8]["sports"]["bike"]["planned"] = 500

        for change, word in ((big_run_week, "targets 60 km of run"), (big_ride_week, "plans 500 min of bike")):
            got = self.check(change)["fitness.target"]
            self.assertFalse(got["ok"])
            self.assertIn(word, got["detail"])

    def test_the_unchanged_plan_passes_all_three(self):
        got = self.check(lambda plan: None)
        self.assertTrue(all(got[k]["ok"] for k in ("fitness.no_race", "fitness.block", "fitness.target")))


class FeasibilityAndWhatIf(unittest.TestCase):
    def test_the_verdict_is_feasible_or_ambitious_never_unrealistic(self):
        self.assertEqual(answer("G19")["feasibility"]["verdict"], "feasible")
        feas = answer("G17")["feasibility"]
        self.assertEqual(feas["verdict"], "ambitious")
        self.assertEqual([(c["id"], c["sport"], c["ok"]) for c in feas["checks"]], [("target_reached", "run", False)])
        run = answer("G17")["fitness"]["by_sport"]["run"]
        self.assertEqual((feas["checks"][0]["value"], feas["checks"][0]["limit"]), (run["block_peak"], run["target"]))
        self.assertNotIn("corrected_goal_s", feas)

    def test_the_variants_move_the_target_one_hour_each_way(self):
        variants = {v["variant"]: v for v in answer("G18")["what_if"]}
        self.assertEqual(sorted(variants), ["hours_minus_1", "hours_plus_1"])
        self.assertEqual(
            (variants["hours_minus_1"]["target_hours"], variants["hours_plus_1"]["target_hours"]), (7.0, 9.0)
        )
        base = answer("G18")["fitness"]["by_sport"]
        for sport in base:
            self.assertLess(variants["hours_minus_1"]["by_sport"][sport]["target"], base[sport]["target"])
            self.assertGreater(variants["hours_plus_1"]["by_sport"][sport]["target"], base[sport]["target"])
        self.assertTrue(all(v["invariants_ok"] for v in variants.values()))
        self.assertTrue(all(v["verdict"] in ("feasible", "ambitious") for v in variants.values()))

    def test_a_given_split_is_scaled_and_a_variant_out_of_bounds_is_left_out(self):
        variants = {v["variant"]: v for v in answer("G19")["what_if"]}
        self.assertEqual(
            (variants["hours_minus_1"]["target_hours"], variants["hours_plus_1"]["target_hours"]), (5.5, 7.5)
        )
        snap = pm.sample_snapshot(TODAY, RUN_KM, [], [])
        low = pe.plan_answer(pe.build_plan(fit(hours=1.5), snap))
        self.assertEqual([v["variant"] for v in low["what_if"]], ["hours_plus_1"])

    def test_assess_answers_the_block_without_a_race(self):
        case = GOLDEN["G18"]
        out = pe.assess(case["inputs"], case["snapshot"])
        self.assertEqual(out["kind"], "plan_assessment")
        self.assertNotIn("race", out)
        self.assertNotIn("weeks_to_race", out)
        self.assertEqual((out["weeks"], out["fitness"]["end_date"]), (12, block().isoformat()))
        self.assertEqual(out["fitness"], answer("G18")["fitness"])
        self.assertEqual(set(out["per_sport"]), {"run", "bike", "swim"})
        self.assertIn("history", out["per_sport"]["run"])
        self.assertEqual(out["feasibility"]["verdict"], "feasible")

    def test_assess_of_a_plan_that_cannot_be_built_lists_why(self):
        over = dataclasses.replace(GOLDEN["G18"]["snapshot"], today=block() + dt.timedelta(days=3))
        out = pe.assess(fit(("run", "bike"), 6.0), over)
        self.assertIn("plan: the block must end after this week", out["missing"])
        self.assertEqual(
            (out["fitness"]["target_hours"], out["fitness"]["end_date"], out["weeks"]), (6.0, block().isoformat(), None)
        )
        self.assertEqual(out["per_sport"], {})


class Rebuild(unittest.TestCase):
    """The block rolls on: plan_preview with the plan's plan_id builds it again from the numbers of the day, on
    the same week grid (born), to a new last day."""

    def test_a_later_build_keeps_the_grid_and_plans_to_the_new_last_day(self):
        case = GOLDEN["G19"]
        first = pe.plan_answer(built("G19"))
        later = TODAY + dt.timedelta(days=7 * 6 + 2)  # Wednesday of week 7
        snap = pm.sample_snapshot(later, [30.5] * 8, [3.05] * 8, [])
        inputs = dataclasses.replace(case["inputs"], race_date=pf.horizon(block(8, later)))
        prior = {**first, "basis": pe.plan_basis(built("G19"))}
        plan = pe.build_plan(inputs, snap, what_if_runs=False, born=TODAY, history=prior)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = [w for w in plan["weeks"] if w["kind"] != "week0"]
        self.assertEqual(weeks[0]["week"], 7)
        self.assertEqual(weeks[-1]["end"], block(8, later).isoformat())
        was = {w["week"]: (w["start"], w["kind"], w["phase"]) for w in first["weeks"]}
        for w in weeks:
            if w["week"] in was:
                self.assertEqual((w["start"], w["kind"], w["phase"]), was[w["week"]])
        kinds = [w["kind"] for w in weeks]
        self.assertEqual(kinds[:2], ["normal", "deload"])  # weeks 7 and 8 of the grid
        self.assertEqual(plan["fitness"]["end_date"], block(8, later).isoformat())
        # the current week is planned whole, as a plan of several sports rebuilds it; no week before it is
        self.assertFalse([s for s in sessions(plan) if s["date"] < pe.monday(later).isoformat()])


RACE_TERM = re.compile(r"\brac(e|es|ing)\b|taper|marathon|\bB (race|window)|b_race|peak week", re.I)


def fuzzed_case(seed):
    """A fictional fitness plan's (inputs, snapshot) from `seed`: any of the sports, day sets, block lengths,
    blocked dates, calendar sessions and histories (none, a few weeks, steady)."""
    r = random.Random(seed)
    top = pf.FITNESS_RULES["sport_hours_max"]

    def history(high):
        kind = r.randint(0, 5)
        if kind == 0:
            return []
        if kind == 1:
            return [0] * 4 + [high * r.uniform(0.05, 1)] * 4
        if kind == 2:
            return [high * r.uniform(0.05, 1)] * 4 + [0] * 4
        level = r.uniform(0.02, 1.0) * high
        return [level * r.uniform(0.5, 1.4) for _ in range(8)]

    today = D(2027, 11, 22) + dt.timedelta(days=r.randint(0, 6))
    sports = tuple(sorted(r.sample(["run", "bike", "swim"], r.randint(1, 3))))
    hours = r.randint(len(sports) * 10, int(min(14.0, sum(float(top[s]) for s in sports)) * 10)) / 10
    days = sorted(r.sample(range(7), r.randint(2, 7)))
    fields = {"run_days": tuple(days), "rest_days": tuple(d for d in range(7) if d not in days)}
    if "bike" in sports and r.random() < 0.5:
        fields["bike_days"] = tuple(sorted(r.sample(days, r.randint(1, len(days)))))
    if "swim" in sports:
        fields["swim_days"] = tuple(sorted(r.sample(days, r.randint(1, len(days)))))
    if "run" in sports and r.random() < 0.5:
        fields["long_run_day"] = r.choice(days)
    weeks = r.choice([4, 5, 8, 12, 12, 16, 24])
    if r.random() < 0.3:
        first = pe.week1_start(today)
        fields["blocked_dates"] = tuple(
            sorted({first + dt.timedelta(days=r.randint(-3, weeks * 7 - 1)) for _ in range(r.randint(1, 6))})
        )
    fixed = [
        pe.FixedSession(
            today + dt.timedelta(days=r.randint(0, 40)),
            r.choice(["run", "bike", "swim"]),
            hard=r.random() < 0.5,
            long=r.random() < 0.4,
            minutes=r.choice([None, 45, 120]),
        )
        for _ in range(r.randint(1, 5) if r.random() < 0.25 else 0)
    ]
    snap = pm.sample_snapshot(
        today,
        history(r.choice([20, 70, 110])),
        history(r.choice([4, 12, 18])),
        history(r.choice([3000, 9000, 14000])),
        lt_pace_s=r.choice([None, 240.0, 300.0, 380.0]),
        ftp_w=r.choice([None, 210]),
        swim_pace_s=r.choice([95.0, 120.0, 170.0]),
        loads=r.random() < 0.75,
        fixed=fixed,
    )
    return make_inputs(pf.end_for(today, weeks), sports, hours, **fields), snap


def every_string(value, path=""):
    """(path, text) of every key and string in a JSON value."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield path + "/key", str(k)
            yield from every_string(v, f"{path}/{k}")
    elif isinstance(value, list):
        for v in value:
            yield from every_string(v, path + "/*")


class NoRaceWordInAnyFitnessAnswer(unittest.TestCase):
    """1.2.2 review: about 40% of the fitness plans of several sports said a race term somewhere ("the race's own
    sport keeps its long session", "in a B window or too close to the race", "the race distance and
    max_long_km", "a B race's modelled load", "without the race's part"), `missing` listed marathon_pace, and
    the inputs echo showed a race plan's defaults. No key and no string of a fitness answer, an assessment, a
    refusal or a rebuilt plan names a race, a B race or window, a taper or a marathon."""

    SEEDS = range(90)

    def test_no_text_of_a_fuzzed_plan_names_a_race(self):
        built = 0
        texts = collections.defaultdict(set)
        for seed in self.SEEDS:
            inputs, snap = fuzzed_case(seed)
            try:
                plan = pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=seed % 10 == 0))
            except pe.PlanError as exc:
                self.assertIsNone(RACE_TERM.search(str(exc)), (seed, str(exc)))
                continue
            built += 1
            for answer_ in [plan] + ([pe.assess(inputs, snap)] if seed % 5 == 0 else []):
                for path, text in every_string(answer_):
                    self.assertIsNone(RACE_TERM.search(text), (seed, path, text))
            for w in plan["warnings"]:
                texts[w["id"]].add(re.sub(r"\d[\d.:-]*", "N", w["detail"]))
        self.assertGreaterEqual(built, 80)
        # the set reaches the warnings that had the race terms, in their new words
        self.assertIn(
            "N week(s) without a long bike session: the runs are laid out first (the plan's order: run, "
            "bike, swim) and keep their long session and as many quality sessions as fit, so the long "
            "bike session yields (one hard session a day and the hard-day spacing)",
            texts["long_dropped"],
        )
        self.assertTrue(
            any(
                t.endswith("no open swim day for the technique swim (next to a hard swim or blocked)")
                for t in texts["swim_quality_dropped"]
            ),
            texts["swim_quality_dropped"],
        )
        self.assertTrue(
            any("the longest long run a fitness plan and max_long_km allow (N km)" in t for t in texts["long_held"]),
            texts["long_held"],
        )
        self.assertTrue(
            any(
                "at its own share of the week (N min) it is under one easy ride" in t
                for t in texts["long_ride_dropped"]
            ),
            texts["long_ride_dropped"],
        )
        self.assertTrue(texts["volume_capped"] and texts["long_swim_dropped"])

    def test_the_default_run_count_still_steps_down(self):
        """Two shared days, Monday and Sunday, for three sports: no week holds the long run, the long ride and a
        quality run a day apart, so the default quality run steps down. With the count stored as a given 1 (the
        first form of the echo fix) the plan was refused: "no day fits the run quality session"."""
        inputs = make_inputs(
            block(today=D(2027, 11, 24)),
            ("run", "bike", "swim"),
            8.0,
            run_days=(0, 6),
            rest_days=(1, 2, 3, 4, 5),
            bike_days=(0, 6),
            swim_days=(0,),
        )
        plan = pe.build_plan(
            inputs, pm.sample_snapshot(D(2027, 11, 24), [25] * 8, [3] * 8, [3000] * 8), what_if_runs=False
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertTrue(
            any(" run quality session" in w["detail"] for w in plan["warnings"] if w["id"] == "quality_reduced")
        )
        self.assertEqual(plan["inputs"]["quality_per_week"], 1)

    def test_the_load_caps_warning_names_no_b_race(self):
        over = [(D(2027, 12, 20), 1.62)]
        self.assertEqual(
            pe.acwr_unplanned_warning(over, [], 1.5, "session", False)["detail"],
            (
                "the planned acute:chronic ratio passes 1.5 on 1 day(s) with no planned session in the 7 days ending "
                "on them: the recorded load or the Garmin calendar's sessions take it there and no cut of the plan "
                "lowers it: 2027-12-20 (1.62)"
            ),
        )
        self.assertIn(
            "the recorded load, the Garmin calendar's sessions or a B race's modelled load take it there and no cut",
            pe.acwr_unplanned_warning(over, [], 1.5, "session")["detail"],
        )

    def test_a_race_plan_keeps_its_words(self):
        half = pe.PlanInputs(
            race_date=D(2028, 3, 12),
            race_distance="half",
            plan_sports=("bike", "run"),
            run_days=(1, 3, 5),
            bike_days=(2, 6),
            rest_days=(0, 4),
        )
        plan = pe.build_plan(half, pm.sample_snapshot(TODAY, [25] * 8, [3] * 8, []), what_if_runs=False)
        self.assertTrue(
            any(
                "so the race's own sport keeps its long session" in w["detail"]
                for w in plan["warnings"]
                if w["id"] == "long_dropped"
            )
        )
        self.assertTrue(pe.has_race(pe.RULES))
        self.assertFalse(pe.has_race(pf.fitness_rules(pe.RULES, fit(), pf.split(fit(), self.snap()))))

    @staticmethod
    def snap():
        return pm.sample_snapshot(TODAY, RUN_KM, [], [])

    def test_missing_and_the_echo_are_the_fitness_plans_own(self):
        for name in GOLDEN:
            with self.subTest(plan=name):
                plan = answer(name)
                self.assertEqual(plan["missing"], [])
                self.assertEqual((plan["inputs"]["quality_per_week"], plan["inputs"]["max_long_km"]), (1, 20.0))
                self.assertEqual(plan["quality_resolved"]["run"], plan["inputs"]["quality_per_week"])
                longest = max(s["km"] for s in sessions(plan) if s["role"] == "long" and "sport" not in s)
                self.assertLessEqual(longest, plan["inputs"]["max_long_km"])
        self.assertEqual(
            pf.RUN_LONG_MAX_KM, pe.by_distance(pe.RULES, pm.MULTI_RULES["support_run_distance"], "max_long_km")
        )
        # the default count is still the default inside (the week layout may step it down); only the echo says 1
        self.assertEqual((fit().quality_per_week, fit().echo()["quality_per_week"]), (2, 1))
        self.assertTrue(pm._defaulted(fit())["run"])
        self.assertEqual(pr.inputs_from_echo(json.loads(json.dumps(fit().echo()))), fit())
        # a count given is echoed as given, a long-run limit at most the plan's own; no runs: neither number
        own = make_inputs(block(), ("run",), 4.0, quality_per_week=0, quality_given=("run",), max_long_km=12.0)
        self.assertEqual((own.echo()["quality_per_week"], own.echo()["max_long_km"]), (0, 12.0))
        self.assertEqual(make_inputs(block(), ("run",), 4.0, max_long_km=30.0).echo()["max_long_km"], 20.0)
        rides = make_inputs(block(), ("bike", "swim"), 5.0)
        self.assertNotIn("quality_per_week", rides.echo())
        self.assertNotIn("max_long_km", rides.echo())
        self.assertEqual(pr.inputs_from_echo(json.loads(json.dumps(rides.echo()))), rides)


if __name__ == "__main__":
    unittest.main()
