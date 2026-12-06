"""Rules v4 step B: a bike A race (plan_bike, plan_multi) and the bike parts of plan_dto, plan_tools,
plan_tracking and plan_writes. Standard library only (the DTO checks skip without upstream).

The golden plans G9 (a 160 km gran fondo with an FTP) and G10 (a 100 km ride with no FTP, cycling heart-rate
zones only) are fictional athletes. Rewrite them with
`cd ext && PLAN_GOLDEN_WRITE=1 python -m unittest discover -s tests -t tests -p test_plan_bike.py` and review the
diff.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import datetime as dt
import json
import os
import sys
import unittest

import plan_bike as pb
import plan_dto
import plan_engine as pe
import plan_multi as pm
import plan_store as ps
import plan_tools as pt
import plan_tracking as tr

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN_DIR = os.path.join(HERE, "fixtures", "plan")
D = dt.date
TODAY = D(2027, 11, 24)
HOURS = (5.5, 6.0, 5.0, 6.5, 5.8, 6.2, 5.6, 6.4)

GOLDEN = {
    "G9": {
        "note": "Rules v4 step B: a fictional cyclist, 160 km gran fondo with an FTP of 245 W, about 6 h a week, "
        "recorded training loads (the load cap enforced).",
        "inputs": pe.PlanInputs(
            race_date=D(2028, 4, 15), sport="bike", race_distance="custom", distance_m=160000.0, plan_sports=("bike",)
        ),
        "snapshot": pb.sample_snapshot(TODAY, HOURS, 3.5, ftp_w=245, loads={}),
    },
    "G10": {
        "note": "Rules v4 step B: a fictional cyclist with no FTP (cycling heart-rate zones, threshold 158 bpm), "
        "100 km in 3:45, about 4 h a week, no recorded training load (the load cap only reported).",
        "inputs": pe.PlanInputs(
            race_date=D(2028, 3, 18),
            sport="bike",
            race_distance="custom",
            distance_m=100000.0,
            goal_time_s=3 * 3600 + 45 * 60,
            plan_sports=("bike",),
            bike_days=(1, 3, 5, 6),
            bike_quality=1,
        ),
        "snapshot": pb.sample_snapshot(TODAY, (3.5, 4.0, 3.8, 4.2, 3.6, 4.4, 4.0, 4.1), 2.5, lthr=158, zones=True),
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


def rides(plan):
    return [s for w in plan["weeks"] for s in w["sessions"]]


class GoldenWriting(unittest.TestCase):
    def test_the_goldens_are_written_by_this_modules_test_run_only(self):
        """PLAN_GOLDEN_WRITE=1 writes this module's goldens (the same bytes as the stored files) from
        setUpModule, never at import. The five golden modules share the pattern (review R13; the fitness
        plans' module, 1.2.2, on its own variable PLAN_FITNESS_GOLDEN_WRITE)."""
        import ast
        import tempfile
        from unittest import mock

        here = os.path.dirname(os.path.abspath(__file__))
        for name in ("test_plan_engine", "test_plan_bike", "test_plan_multi", "test_plan_swim", "test_plan_fitness"):
            with open(os.path.join(here, name + ".py"), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            callers = [
                node.name
                for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.ClassDef))
                for sub in ast.walk(node)
                if isinstance(sub, ast.Call) and getattr(sub.func, "id", None) == "_write_golden"
            ]
            top = [
                node
                for node in tree.body
                if not isinstance(node, (ast.FunctionDef, ast.ClassDef))
                for sub in ast.walk(node)
                if isinstance(sub, ast.Call) and getattr(sub.func, "id", None) == "_write_golden"
            ]
            self.assertEqual((name, callers, top), (name, ["setUpModule"], []))
        with tempfile.TemporaryDirectory() as tmp:
            module = sys.modules[__name__]
            stored_dir = GOLDEN_DIR
            with (
                mock.patch.object(module, "GOLDEN_DIR", os.path.join(tmp, "plan")),
                mock.patch.dict(os.environ, {"PLAN_GOLDEN_WRITE": "1"}),
            ):
                setUpModule()
                written = sorted(os.listdir(os.path.join(tmp, "plan")))
                self.assertEqual(written, sorted(f"{name.lower()}.json" for name in GOLDEN))
                for file_name in written:
                    with (
                        open(os.path.join(tmp, "plan", file_name), "rb") as new,
                        open(os.path.join(stored_dir, file_name), "rb") as stored,
                    ):
                        self.assertEqual(new.read(), stored.read(), file_name)
            with (
                mock.patch.object(module, "GOLDEN_DIR", os.path.join(tmp, "off")),
                mock.patch.dict(os.environ, {"PLAN_GOLDEN_WRITE": ""}),
            ):
                setUpModule()
            self.assertFalse(os.path.exists(os.path.join(tmp, "off")))


class GoldenBikePlans(unittest.TestCase):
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
                    "growth_cap",
                    "long_cap",
                    "easy_share",
                    "a_taper",
                    "last_quality",
                    "one_session_per_sport_per_day",
                    "slot_matches_sport",
                ):
                    self.assertIn(rule, ids)

    def test_rules_version_is_the_engines(self):
        self.assertEqual(pe.RULES_VERSION, 7)
        self.assertEqual(build("G9")["rules_version"], 7)

    def test_every_session_is_a_timed_ride(self):
        for name in GOLDEN:
            for s in rides(build(name)):
                with self.subTest(plan=name, key=s["key"]):
                    self.assertEqual(s["sport"], "bike")
                    self.assertTrue(s["key"].endswith("-bike") or s["key"].endswith("-race"))
                    self.assertIn(s["role"], ("easy", "long", "sweetspot", "threshold", "intervals", "race"))
                    if s["role"] != "race":
                        self.assertGreater(s["minutes"], 0)

    def test_weeks_carry_minutes_not_km(self):
        plan = build("G9")
        for w in plan["weeks"]:
            self.assertEqual(w["target_km"], 0.0)
            bike = w["sports"]["bike"]
            self.assertEqual(set(bike), {"target_min", "planned_min", "long_min"})

    def test_g9_targets_are_percent_ftp(self):
        plan = build("G9")
        self.assertEqual(plan["start"]["targets"], "power")
        steps = [st for s in rides(plan) for st in s.get("steps") or []]
        self.assertTrue(any("power_pct" in st for st in steps))
        self.assertFalse(any("hr_zone" in st for st in steps))
        self.assertNotIn("ftp", plan["missing"])

    def test_g10_targets_are_heart_rate_zones(self):
        plan = build("G10")
        self.assertEqual(plan["start"]["targets"], "hr")
        self.assertIn("ftp", plan["missing"])
        self.assertIn("bike_targets_hr", [w["id"] for w in plan["warnings"]])
        steps = [st for s in rides(plan) for st in s.get("steps") or []]
        self.assertFalse(any("power_pct" in st for st in steps))
        self.assertTrue(any("hr_zone" in st for st in steps))

    def test_no_targets_without_ftp_or_zones(self):
        snap = dataclasses.replace(GOLDEN["G10"]["snapshot"], bike_lthr=None, bike_hr_zones=False)
        plan = pe.build_plan(GOLDEN["G10"]["inputs"], snap, what_if_runs=False)
        self.assertIn("bike_no_targets", [w["id"] for w in plan["warnings"]])
        steps = [st for s in rides(plan) for st in s.get("steps") or []]
        self.assertFalse(any("power_pct" in st or "hr_zone" in st for st in steps))

    def test_event_duration_from_ride_speed(self):
        plan = build("G9")
        self.assertEqual(plan["race"]["sport"], "bike")
        self.assertEqual(plan["race"]["distance_km"], 160.0)
        self.assertTrue(plan["assumptions"])
        self.assertGreater(plan["race"]["event_minutes"], 300)
        g10 = build("G10")
        self.assertEqual(g10["race"]["event_minutes"], 225)

    def test_long_rides_stay_under_the_cap(self):
        # the event's cap (6 h past 150 km, 5 h under), and since the 1.2.0 app test the long ride may build toward
        # the event's duration (G9's 160 km takes about 5:30 at its ride speed) within 0.60 of the week
        for name, cap_min in (("G9", 360), ("G10", 300)):
            plan = build(name)
            longest = max(s["minutes"] for s in rides(plan) if s["role"] == "long")
            self.assertLessEqual(longest, cap_min, name)
            self.assertEqual(cap_min * 60, pb.long_cap_s(GOLDEN[name]["inputs"], plan["race"]["event_minutes"] * 60))
            for w in plan["weeks"]:
                long_min = (w.get("sports") or {}).get("bike", {}).get("long_min")
                if long_min and w["phase"] not in ("taper", "race"):
                    self.assertLessEqual(long_min, max(0.60 * w["sports"]["bike"]["target_min"], 210) + 1, name)

    def test_quality_only_from_the_library(self):
        plan = build("G9")
        roles = {s["role"] for s in rides(plan)}
        self.assertLessEqual(roles, {"easy", "long", "sweetspot", "threshold", "intervals", "race"})
        self.assertIn("sweetspot", roles)

    def test_max_long_ride_min_caps_the_long_ride(self):
        inputs = dataclasses.replace(GOLDEN["G9"]["inputs"], max_long_ride_min=180.0)
        plan = pe.build_plan(inputs, GOLDEN["G9"]["snapshot"], what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertLessEqual(max(s["minutes"] for s in rides(plan) if s["role"] == "long"), 180)

    def test_a_new_cyclist_starts_low_and_is_warned(self):
        snap = pb.sample_snapshot(TODAY, (0.0,) * 8, 0.0, ftp_w=200)
        snap = dataclasses.replace(snap, longest_ride_8w_s=None)
        plan = pe.build_plan(GOLDEN["G9"]["inputs"], snap, what_if_runs=False)
        self.assertIn("sport_new", [w["id"] for w in plan["warnings"]])
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_run_goldens_are_untouched_by_the_dispatch(self):
        self.assertFalse(pe.multisport(pe.PlanInputs(race_date=D(2028, 2, 25))))
        self.assertTrue(pe.multisport(GOLDEN["G9"]["inputs"]))

    def test_inputs_are_not_mutated(self):
        inputs = copy.deepcopy(GOLDEN["G9"]["inputs"])
        build("G9", what_if_runs=False)
        self.assertEqual(inputs, GOLDEN["G9"]["inputs"])

    def test_rebuild_from_the_basis_keeps_the_past(self):
        plan = build("G9")
        body = {**json.loads(json.dumps(pe.plan_answer(plan))), "basis": pe.plan_basis(plan)}
        again = pt.build_rebuilt(GOLDEN["G9"]["inputs"], GOLDEN["G9"]["snapshot"], body)
        self.assertTrue(again["invariants"]["ok"], again["invariants"]["failed"])
        self.assertEqual(json.loads(json.dumps(pe.plan_answer(again)))["weeks"], body["weeks"])
        later = dataclasses.replace(GOLDEN["G9"]["snapshot"], today=D(2027, 12, 8))
        moved = pe.plan_answer(pt.build_rebuilt(GOLDEN["G9"]["inputs"], later, body))
        self.assertEqual(json.loads(json.dumps(moved))["weeks"][:2], body["weeks"][:2])

    def test_assess_has_per_sport(self):
        a = pe.assess(GOLDEN["G9"]["inputs"], GOLDEN["G9"]["snapshot"])
        bike = a["per_sport"]["bike"]
        self.assertEqual(bike["ftp_w"], 245)
        self.assertEqual(len(bike["history"]), 8)
        self.assertEqual(bike["targets"], "power")


class BikeInputChecks(unittest.TestCase):
    def test_refusals(self):
        base = GOLDEN["G9"]["inputs"]
        cases = [
            dataclasses.replace(base, race_distance="marathon"),
            dataclasses.replace(base, distance_m=None),
            dataclasses.replace(base, distance_m=5000.0),
            dataclasses.replace(base, plan_sports=("run",)),
            dataclasses.replace(base, b_races=(pe.BRace(D(2028, 2, 1), "ironman"),)),
            dataclasses.replace(base, bike_quality=3),
            dataclasses.replace(base, max_long_ride_min=20.0),
            dataclasses.replace(base, long_ride_day=9),
            dataclasses.replace(base, sport="swim"),
            dataclasses.replace(base, rest_days=(0, 1, 2, 3, 4, 5, 6)),
        ]
        for inputs in cases:
            with self.subTest(inputs=inputs):
                with self.assertRaises(ValueError):
                    pe.check_inputs(inputs)

    def test_a_run_plan_refuses_bike_fields(self):
        with self.assertRaises(ValueError):
            pe.check_inputs(pe.PlanInputs(race_date=D(2028, 2, 25), bike_days=(1, 3)))

    def test_echo_carries_the_bike_fields_and_reads_back(self):
        import plan_review as pr

        inputs = GOLDEN["G10"]["inputs"]
        echo = inputs.echo()
        self.assertEqual(echo["bike_days"], ["tue", "thu", "sat", "sun"])
        self.assertEqual(echo["plan_sports"], ["bike"])
        self.assertEqual(pr.inputs_from_echo(json.loads(json.dumps(echo))), inputs)


class BikeDto(unittest.TestCase):
    def test_power_steps(self):
        plan = pe.plan_answer(build("G9"))
        pairs = plan_dto.session_dtos(plan)
        quality = [d for s, d in pairs if s["role"] == "sweetspot"][0]
        self.assertEqual(quality["sportType"], {"sportTypeId": 2, "sportTypeKey": "cycling"})
        self.assertEqual(quality["workoutSegments"][0]["sportType"]["sportTypeKey"], "cycling")
        text = json.dumps(quality)
        self.assertIn('"workoutTargetTypeId": 2', text)
        self.assertIn('"unitKey": "percent"', text)
        self.assertNotIn("power.between", text)
        self.assertEqual(plan_dto.step_value_problems(quality), [])
        self.assertIn("% FTP", plan_dto.render(quality))

    def test_heart_rate_zone_steps(self):
        plan = pe.plan_answer(build("G10"))
        easy = [d for s, d in plan_dto.session_dtos(plan) if s["role"] == "easy"][0]
        text = json.dumps(easy)
        self.assertIn('"workoutTargetTypeId": 4', text)
        self.assertIn('"zoneNumber": 2', text)
        self.assertIn("HR zone 2", plan_dto.render(easy))

    def test_a_bad_power_target_is_a_problem(self):
        plan = pe.plan_answer(build("G9"))
        dto = copy.deepcopy([d for s, d in plan_dto.session_dtos(plan) if s["role"] == "sweetspot"][0])

        def walk(steps):
            for st in steps:
                yield st
                yield from walk(st.get("workoutSteps") or [])

        changed = 0
        for st in walk(dto["workoutSegments"][0]["workoutSteps"]):
            if st.get("targetValueUnit"):
                st["targetValueOne"], st["targetValueTwo"] = 120.0, 90.0
                changed += 1
        self.assertGreater(changed, 0)
        self.assertIn("a power target not low < high % FTP within 30-150", plan_dto.step_value_problems(dto))

    def test_the_spike_fixtures_keep_the_targets(self):
        with open(os.path.join(HERE, "fixtures", "dto", "bike_power_readback.json"), encoding="ascii") as fh:
            power = json.load(fh)
        step = power["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
        self.assertEqual(step["targetType"]["workoutTargetTypeId"], 2)
        self.assertEqual((step["targetValueOne"], step["targetValueTwo"]), (88.0, 94.0))
        self.assertEqual(step["targetValueUnit"], {"unitKey": "percent"})
        self.assertEqual(plan_dto.POWER_TARGET["workoutTargetTypeId"], 2)
        self.assertEqual(plan_dto.HR_ZONE_TARGET["workoutTargetTypeId"], 4)
        with open(os.path.join(HERE, "fixtures", "dto", "bike_watts_readback.json"), encoding="ascii") as fh:
            watts = json.load(fh)
        self.assertEqual(watts["read_back"]["targetType"]["workoutTargetTypeKey"], "pace.zone")
        with open(os.path.join(HERE, "fixtures", "dto", "calendar_month_bike_swim.json"), encoding="ascii") as fh:
            items = json.load(fh)["calendarItems"]
        self.assertEqual({i["sportTypeKey"] for i in items}, {"cycling", "swimming"})

    def test_check_plan_runs_with_the_ftp(self):
        plan = pe.plan_answer(build("G9"))
        for check in plan_dto.check_plan(plan, None, 245):
            with self.subTest(check=check["id"]):
                self.assertTrue(check.get("ok", True) or check.get("skipped"), check)

    def test_selfcheck(self):
        try:
            import mcp2_compat

            mcp2_compat.register_finder()
            import garmin_mcp  # noqa: F401
        except ImportError:
            self.skipTest("needs upstream garmin_mcp")
        plan_dto.selfcheck()


class BikeTools(unittest.TestCase):
    def test_bike_arguments(self):
        i = pt.plan_inputs(
            TODAY,
            "2028-04-15",
            sport="bike",
            distance_km="160",
            bike_days="tue,thu,sat,sun",
            long_ride_day="sat",
            bike_quality=1,
            max_long_ride_min="240",
        )
        self.assertEqual((i.sport, i.race_distance, i.distance_m), ("bike", "custom", 160000.0))
        self.assertEqual(i.bike_days, (1, 3, 5, 6))
        self.assertEqual((i.long_ride_day, i.bike_quality, i.max_long_ride_min), (5, 1, 240.0))
        self.assertEqual(i.plan_sports, ())
        self.assertEqual(i.sports, ("bike",))

    def test_ride_days_are_never_default_rest_days(self):
        i = pt.plan_inputs(TODAY, "2028-04-15", sport="bike", distance_km="100", bike_days="mon,wed,sat")
        self.assertEqual(i.rest_days, (4,))
        j = pt.plan_inputs(
            TODAY, "2028-04-15", sport="bike", distance_km="100", bike_days="mon,wed", run_days="tue,thu"
        )
        self.assertFalse(set(j.rest_days) & {0, 2})
        k = pt.plan_inputs(TODAY, "2028-04-15", sport="bike", distance_km="100", bike_days="mon,wed", rest_days="mon")
        self.assertEqual(k.rest_days, (0,))

    def test_bike_refusals_never_echo(self):
        cases = [
            {"distance_km": "5"},
            {"distance_km": "secret"},
            {"race_distance": "half"},
            {"bike_quality": 4},
            {"max_long_ride_min": "secret"},
            {"long_ride_day": "secret"},
            {"plan_sports": "secret"},
            {"sport": "secret"},
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(pt.BadInput) as cm:
                    pt.plan_inputs(TODAY, "2028-04-15", **{"sport": "bike", "distance_km": "160", **case})
                self.assertNotIn("secret", str(cm.exception))

    def test_sport_history_counts_rides_in_seconds(self):
        first = pe.monday(TODAY) - dt.timedelta(days=56)
        acts = [
            {
                "activityType": {"typeKey": "virtual_ride"},
                "duration": 3600.0,
                "startTimeLocal": f"{(first + dt.timedelta(days=1)).isoformat()} 07:00:00",
            },
            {
                "activityType": {"typeKey": "road_biking"},
                "duration": 7200.0,
                "distance": 60000.0,
                "startTimeLocal": f"{(first + dt.timedelta(days=50)).isoformat()} 07:00:00",
            },
            {
                "activityType": {"typeKey": "running"},
                "duration": 3000.0,
                "distance": 10000.0,
                "startTimeLocal": f"{(first + dt.timedelta(days=2)).isoformat()} 07:00:00",
            },
        ]
        week, count, biggest = pt.sport_history(acts, TODAY, "bike")
        self.assertEqual(week[0], 3600.0)
        self.assertEqual(week[7], 7200.0)
        self.assertEqual(sum(count), 2)
        self.assertEqual(biggest, 7200.0)
        self.assertEqual(pt.run_history(acts, TODAY)[2], 10000.0)

    def test_bike_thresholds(self):
        self.assertEqual(pt.bike_thresholds(None, {"functionalThresholdPower": 250, "sport": "CYCLING"}, None)[0], 250)
        lt = {
            "power": {"functionalThresholdPower": 300, "sport": "RUNNING"},
            "speed_and_heart_rate": {"heartRateCycling": 160},
        }
        self.assertEqual(pt.bike_thresholds(lt, None, None), (None, 160, False))
        lt2 = {"power": {"functionalThresholdPower": 230, "sport": "CYCLING"}}
        zones = [
            {"sport": "DEFAULT", "lactateThresholdHeartRateUsed": 170},
            {"sport": "CYCLING", "lactateThresholdHeartRateUsed": 155},
        ]
        self.assertEqual(pt.bike_thresholds(lt2, None, zones), (230, 155, True))

    def test_only_a_bike_plan_reads_the_ftp(self):
        run_calls = pt.snapshot_calls(object(), TODAY, D(2028, 4, 15))
        bike_calls = pt.snapshot_calls(object(), TODAY, D(2028, 4, 15), sports=("bike",))
        self.assertNotIn("cycling_ftp", run_calls)
        self.assertIn("cycling_ftp", bike_calls)
        self.assertIn("hr_zones", bike_calls)


class BikeTracking(unittest.TestCase):
    def body(self):
        week = D(2026, 11, 30)
        sessions = [
            {"key": "20261201-bike", "date": "2026-12-01", "role": "easy", "km": 0.0, "minutes": 60, "sport": "bike"},
            {"key": "20261201-run", "date": "2026-12-01", "role": "easy", "km": 8.0, "minutes": 48},
            {
                "key": "20261203-bike",
                "date": "2026-12-03",
                "role": "sweetspot",
                "km": 0.0,
                "minutes": 90,
                "sport": "bike",
            },
        ]
        return {
            "weeks": [
                {
                    "week": 1,
                    "start": week.isoformat(),
                    "end": (week + dt.timedelta(days=6)).isoformat(),
                    "sessions": sessions,
                }
            ],
            "content_hash": "x",
        }

    def test_sessions_carry_their_sport(self):
        out = {s["key"]: s["sport"] for s in tr.plan_sessions(self.body())}
        self.assertEqual(out, {"20261201-bike": "bike", "20261201-run": "run", "20261203-bike": "bike"})

    def test_a_ride_is_partial_by_minutes_only(self):
        ride = {"km": 0.0, "minutes": 90, "sport": "bike"}
        self.assertTrue(tr._partial(ride, {"distance_m": 50000.0, "duration_s": 1800.0}))
        self.assertFalse(tr._partial(ride, {"distance_m": 1000.0, "duration_s": 5400.0}))

    def links(self, activities):
        sessions = tr.plan_sessions(self.body())
        acts = tr.normalize_activities(activities, dt.timezone.utc)
        out = tr.compute_links(
            sessions, [], acts, {}, first=D(2026, 11, 30), last=D(2026, 12, 6), not_before=None, today=D(2026, 12, 10)
        )
        return {r["workout_key"]: (r["link_status"], r["linked_activity_id"]) for r in out}

    @staticmethod
    def act(aid, day, sport, minutes, km=None):
        out = {
            "activityId": aid,
            "activityType": {"typeKey": sport},
            "startTimeLocal": f"{day} 07:00:00",
            "duration": minutes * 60.0,
        }
        if km is not None:
            out["distance"] = km * 1000.0
        return out

    def test_a_planned_ride_is_not_the_run_replaced(self):
        out = self.links(
            [self.act(301, "2026-12-01", "road_biking", 65, 30.0), self.act(302, "2026-12-03", "indoor_cycling", 92)]
        )
        self.assertEqual(out["20261201-bike"], ("done", 301))
        self.assertEqual(out["20261201-run"], ("missed", None))
        self.assertEqual(out["20261203-bike"], ("done", 302))

    def test_a_run_matches_the_run_and_a_short_ride_is_partial(self):
        out = self.links(
            [self.act(303, "2026-12-01", "running", 50, 8.1), self.act(304, "2026-12-01", "cycling", 20, 9.0)]
        )
        self.assertEqual(out["20261201-run"], ("done", 303))
        self.assertEqual(out["20261201-bike"], ("partial", 304))
        self.assertEqual(out["20261203-bike"], ("missed", None))

    def test_pain_locations_for_rides(self):
        for loc in ("shoulder", "neck", "elbow", "wrist", "upper_back"):
            self.assertIn(loc, ps.PAIN_LOCATIONS)


class BikeWrites(unittest.TestCase):
    def test_conflict_is_per_sport(self):
        import plan_writes

        ex = object.__new__(plan_writes.Executor)
        ex.entries = [
            {"scheduleDate": "2026-12-01", "workoutType": "running", "workoutId": 5},
            {"scheduleDate": "2026-12-02", "workoutType": "cycling", "workoutId": 6},
            {"scheduleDate": "2026-12-03", "workoutType": "cycling", "workoutId": 7},
        ]
        ex.our_ids = {7}
        self.assertTrue(ex._conflict("2026-12-01"))
        self.assertFalse(ex._conflict("2026-12-01", "bike"))
        self.assertTrue(ex._conflict("2026-12-02", "bike"))
        self.assertFalse(ex._conflict("2026-12-02"))
        self.assertFalse(ex._conflict("2026-12-03", "bike"))


def _bike_data():
    import test_plan_tools as tpt

    data = tpt.default_data()
    first = pe.monday(TODAY) - dt.timedelta(days=56)
    for week in range(8):
        for offset, minutes, km in ((1, 60, 27.0), (3, 60, None), (5, 150, 68.0)):
            day = first + dt.timedelta(days=7 * week + offset)
            ride = {
                "activityType": {"typeKey": "road_biking" if km else "indoor_cycling"},
                "duration": minutes * 60.0,
                "activityTrainingLoad": minutes * 1.2,
                "startTimeLocal": f"{day.isoformat()} 07:00:00",
                "activityName": "IGNORE ME",
            }
            if km:
                ride["distance"] = km * 1000.0
            data["activities"].append(ride)
    data["cycling_ftp"] = {"functionalThresholdPower": 240, "sport": "CYCLING"}
    data["hr_zones"] = [{"sport": "CYCLING", "lactateThresholdHeartRateUsed": 160}]
    return data


BIKE_ARGS = {"race_date": "2028-04-15", "sport": "bike", "distance_km": "160", "race_distance": ""}


class BikeService(unittest.TestCase):
    def setUp(self):
        import test_plan_tools as tpt

        self.client = tpt.FakeClient(_bike_data())
        self.store = ps.MemoryPlanStore()
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("123456")
        self.svc = pt.PlanService(lambda: self.client, lambda: self.store, lambda: TODAY)

    def test_assess_reads_the_ftp_and_answers_per_sport(self):
        out = json.loads(run(self.svc.assess(**BIKE_ARGS)))
        bike = out["per_sport"]["bike"]
        self.assertEqual(bike["ftp_w"], 240)
        self.assertEqual(bike["targets"], "power")
        self.assertEqual(bike["history"][-1]["minutes"], 270)
        self.assertIn("cycling_ftp", self.client.calls)
        self.assertNotIn("IGNORE ME", json.dumps(out))

    def test_a_run_plan_never_reads_the_ftp(self):
        import test_plan_tools as tpt

        run(self.svc.assess(**tpt.ARGS))
        self.assertNotIn("cycling_ftp", self.client.calls)
        self.assertNotIn("hr_zones", self.client.calls)

    def test_preview_stores_a_bike_plan_and_reviews_it_in_minutes(self):
        import plan_review_tools as prt

        out = json.loads(run(self.svc.preview(**BIKE_ARGS)))
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        self.assertEqual(out["inputs"]["sport"], "bike")
        sessions = [s for w in out["weeks"] for s in w["sessions"]]
        self.assertTrue(sessions and all(s["sport"] == "bike" for s in sessions))
        pid = out["stored"]["plan_id"]
        again = json.loads(run(self.svc.preview(plan_id=pid, **BIKE_ARGS)))
        self.assertTrue(again["invariants"]["ok"], again["invariants"]["failed"])
        self.store.move_plan(pid, "active", TODAY)

        class Reads(type(self.client)):
            def get_hrv_data(self, d):
                return {}

            def get_sleep_data(self, d):
                return {}

        data = _bike_data()
        data["stats:2027-12-06"] = {"userProfileId": 123456}
        reads = Reads(data)
        review = prt.ReviewService(
            lambda: reads,
            lambda: self.store,
            lambda: dt.date(2027, 12, 6),
            daily_level=lambda c, d: asyncio.sleep(0, None),
        )
        text = run(review.review(plan_id=pid, week_start="2027-11-29"))
        self.assertTrue(text.startswith("{"), text)
        answer = json.loads(text)
        # v4 step E: the rides are reviewed in minutes (run_only is gone)
        self.assertNotIn("run_only", answer)
        self.assertEqual(answer["sports"], ["bike"])
        bike = answer["metrics"]["by_sport"]["bike"]
        self.assertEqual(bike["unit"], "min")
        self.assertGreater(bike["planned"], 0)
        self.assertTrue(all(c["sport"] == "bike" for c in answer["changes"]))
        self.assertIn("minutes", answer["note"])


def run(coro):
    return asyncio.run(coro)


class BikeWhatIf(unittest.TestCase):
    def test_a_variant_that_is_the_base_plan_again_is_left_out(self):
        # app test 6.5: a gran fondo answered bike_quality_1 with every delta 0 and no session changed. With one
        # ride day a week there is no quality ride to drop: that variant is the base plan again and is left out;
        # G9's bike_quality_1 (a quality ride fewer, the same volume) stays
        # (bike_quality 2 is given here: since rules v5 one ride day's default is 1, test_plan_engine_122)
        one_day = dataclasses.replace(
            GOLDEN["G9"]["inputs"], bike_days=(5,), rest_days=(0, 1, 2, 3, 4, 6), bike_quality=2
        )
        snap = GOLDEN["G9"]["snapshot"]
        base = pe.build_plan(one_day, snap)
        self.assertEqual(base["what_if"], [])
        variant = pe.build_plan(dataclasses.replace(one_day, bike_quality=1), snap, what_if_runs=False)
        self.assertTrue(pe.what_if_unchanged(base, variant))
        self.assertEqual([v["variant"] for v in build("G9")["what_if"]], ["bike_quality_1"])


class BikeRebuild(unittest.TestCase):
    def test_a_rebuild_on_the_long_ride_day_passes_its_invariants(self):
        # TOOLS-2: a bike plan rebuilt on a Saturday (its long-ride day) failed growth_cap and long_cap: the
        # rebuild restarted its volume chain from today's snapshot, so the current week's stored rides (today's
        # long ride) were judged against a smaller target. Its chain now goes on from the stored start (plan_basis
        # v0_s, v0_raw_s and each week's base_s), as a swim and a run plan's do
        def snap(day):
            return pm.sample_snapshot(day, [35] * 8, [5] * 8, [4000] * 8)

        inputs = pe.PlanInputs(race_date=D(2027, 5, 30), race_distance="custom", sport="bike", distance_m=100000.0)
        first = pt.build_rebuilt(inputs, snap(D(2026, 11, 25)), None)
        prior = pe.plan_answer(first)
        prior["basis"] = pe.plan_basis(first)
        self.assertEqual(prior["basis"]["v0_raw_s"], 18000.0)
        stored = {w["start"]: w["sports"]["bike"]["target_min"] for w in prior["weeks"]}
        for day in (D(2026, 12, 12), D(2027, 1, 23)):
            with self.subTest(day=day):
                plan = pe.plan_answer(pt.build_rebuilt(inputs, snap(day), prior))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                week = next(w for w in plan["weeks"] if w["start"] <= day.isoformat() <= w["end"])
                self.assertEqual(week["sports"]["bike"]["target_min"], stored[week["start"]])


class EventLongRideLeavesRoom(unittest.TestCase):
    """Release review F2: the long ride's event part (long_event_share 0.60 of the week) left a small week a
    leftover under one easy ride (45 min) beside it, so the week held its long ride only and rule 2's credit
    counted the leftover as ridden: a fictional 1 h/week rider's normal weeks 3, 5, 6, 7 and 9 planned 45-60 min
    of 76-103, deload weeks 4 and 8 more than the normal weeks around them, the taper 50 min."""

    def test_small_weeks_hold_their_target_and_deloads_stay_below(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [0] * 8, [1.0] * 8, [0] * 8)
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2027, 3, 14), sport="bike", race_distance="custom", distance_m=40000.0),
            snap,
            what_if_runs=False,
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        weeks = [w for w in plan["weeks"] if w["kind"] != "week0"]
        for w in weeks:
            bike = w["sports"]["bike"]
            if w["kind"] in ("normal", "deload", "taper"):
                with self.subTest(week=w["week"]):
                    self.assertGreaterEqual(bike["planned_min"], 0.9 * bike["target_min"])
        last_normal = None
        for w in weeks:
            if w["kind"] == "normal":
                last_normal = w["sports"]["bike"]["planned_min"]
            elif w["kind"] == "deload" and last_normal is not None:
                self.assertLess(w["sports"]["bike"]["planned_min"], last_normal, w["week"])


class BRaceMarkerIsTheAthletes(unittest.TestCase):
    """Fuzz clusters C and E: the bike checks skipped the A race's marker session but not a B race's (role
    b_race), so a B race on the athlete's rest weekday failed rest_days ("a ride on a rest day") and a hard calendar
    ride the day before a B race failed no_adjacent_hard, though both sessions are the athlete's and nothing
    planned is involved: no commit token. The run checks skip both markers. Fictional cyclists."""

    SNAP_H = (6.0,) * 8

    def plan(self, inputs, hours, fixed=()):
        snap = pm.sample_snapshot(D(2026, 11, 25), [0.0] * 8, list(hours), [0.0] * 8, fixed=tuple(fixed))
        return pe.build_plan(inputs, snap, what_if_runs=False)

    def test_a_b_race_on_a_rest_weekday(self):
        for kind in ("run", "bike", "tri_sprint"):
            with self.subTest(kind=kind):
                plan = self.plan(
                    pe.PlanInputs(
                        race_date=D(2027, 6, 12),
                        sport="bike",
                        race_distance="custom",
                        distance_m=120000.0,
                        rest_days=(5,),
                        run_days=(0, 1, 2, 3, 4, 6),
                        long_run_day=6,
                        b_races=(pe.BRace(D(2027, 4, 17), kind),),
                    ),
                    self.SNAP_H,
                )
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                on_day = [s for w in plan["weeks"] for s in w["sessions"] if s["date"] == "2027-04-17"]
                self.assertEqual([s["role"] for s in on_day], ["b_race"])

    def test_a_hard_calendar_ride_the_day_before_a_b_race(self):
        plan = self.plan(
            pe.PlanInputs(
                race_date=D(2027, 2, 22),
                sport="bike",
                race_distance="custom",
                distance_m=90000.0,
                rest_days=(1,),
                run_days=(0, 2, 3, 4, 5, 6),
                long_run_day=3,
                bike_days=(0, 2, 4, 6),
                b_races=(pe.BRace(D(2027, 1, 8), "bike"),),
            ),
            (5.0,) * 8,
            fixed=(pe.FixedSession(D(2027, 1, 7), "bike", hard=True, minutes=60.0),),
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        # the B race still counts as a hard day: no planned hard ride the day after it
        after = [s for w in plan["weeks"] for s in w["sessions"] if s["date"] == "2027-01-09" and s["hard_or_long"]]
        self.assertEqual(after, [])


class RebuildKeepsANewRider(unittest.TestCase):
    """Fuzz cluster R2: a fictional runner with no rides recorded and a 180 km ride ahead. The stored basis says
    v0_raw_s 0.0, which the rebuild read with `or` as missing: the start became v0_s (90 min), sport_new was lost
    and the rides grew 8% a week instead of the new-sport step, so a rebuild 15 days later failed growth_cap
    (150 min > 130 min)."""

    def test_a_rebuild_keeps_the_new_sport_start(self):
        fixed = (
            pe.FixedSession(D(2026, 12, 12), "bike", long=True, minutes=60.0),
            pe.FixedSession(D(2026, 12, 17), "bike", minutes=45.0),
        )
        snap = pm.sample_snapshot(
            D(2026, 11, 25), [60.0] * 8, [0.0] * 8, [0.0] * 8, fixed=fixed, lt_pace_s=340, ftp_w=280, loads=False
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 3, 13),
            sport="bike",
            race_distance="custom",
            distance_m=180000.0,
            rest_days=(0,),
            run_days=(1, 2, 3, 4, 5, 6),
            long_run_day=6,
            long_ride_day=6,
            bike_quality=2,
        )
        first = pe.build_plan(inputs, snap, what_if_runs=False)
        prior = json.loads(json.dumps(dict(pe.plan_answer(first), basis=pe.plan_basis(first)), default=str))
        self.assertEqual(prior["basis"]["v0_raw_s"], 0.0)
        later = pt.build_rebuilt(inputs, dataclasses.replace(snap, today=D(2026, 12, 10)), prior)
        self.assertTrue(later["invariants"]["ok"], later["invariants"]["failed"])
        self.assertEqual(pe.plan_basis(later)["v0_raw_s"], 0.0)
        self.assertTrue(any(w["id"] == "sport_new" for w in later["warnings"]))


if __name__ == "__main__":
    unittest.main()
