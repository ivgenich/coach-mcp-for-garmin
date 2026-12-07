"""plan_dto: the Garmin workout JSON of the plan's sessions, checked by upstream's validators and by
daily_status' classifier. The upstream checks are skipped without upstream garmin_mcp."""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
import os
import unittest
from unittest import mock

import mcp2_compat
import plan_dto
import plan_engine as pe

mcp2_compat.register_finder()
HAVE_UPSTREAM = importlib.util.find_spec("garmin_mcp") is not None and mcp2_compat._mcp_major() == "2"
UPSTREAM_SKIP = "needs upstream garmin_mcp on mcp 2.x"


def sample_plan(lt=3.55):
    snap = pe.sample_snapshot()
    if lt is None:
        import dataclasses

        snap = dataclasses.replace(snap, lt_speed_mps=None)
    inputs = pe.PlanInputs(
        race_date=dt.date(2028, 2, 25), goal_time_s=13920, b_races=(pe.BRace(dt.date(2028, 1, 28), "tri_half"),)
    )
    return pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))


def first(plan, role):
    return next(s for w in plan["weeks"] for s in w["sessions"] if s["role"] == role)


class Dto(unittest.TestCase):
    def setUp(self):
        self.plan = sample_plan()

    def test_ids_are_upstreams(self):
        dto = plan_dto.workout_dto(first(self.plan, "threshold"))
        self.assertEqual(dto["sportType"], {"sportTypeId": 1, "sportTypeKey": "running"})
        steps = dto["workoutSegments"][0]["workoutSteps"]
        self.assertEqual(steps[0]["stepType"], {"stepTypeId": 1, "stepTypeKey": "warmup"})
        self.assertEqual(steps[-1]["stepType"], {"stepTypeId": 2, "stepTypeKey": "cooldown"})
        self.assertEqual(steps[0]["endCondition"], {"conditionTypeId": 3, "conditionTypeKey": "distance"})
        repeat = next(s for s in steps if s["type"] == "RepeatGroupDTO")
        self.assertEqual(repeat["endCondition"]["conditionTypeId"], 7)
        work = repeat["workoutSteps"][0]
        self.assertEqual(work["targetType"]["workoutTargetTypeId"], 6)
        self.assertLess(work["targetValueOne"], work["targetValueTwo"])
        orders = []

        def walk(items):
            for s in items:
                orders.append(s["stepOrder"])
                walk(s.get("workoutSteps") or [])

        walk(steps)
        self.assertEqual(orders, list(range(1, len(orders) + 1)))

    def test_names_carry_no_free_text(self):
        for _s, dto in plan_dto.session_dtos(self.plan):
            self.assertRegex(dto["workoutName"], r"^Coach [A-Za-z +]+$")
            self.assertNotIn("description", dto)
        self.assertEqual(plan_dto.workout_dto(first(self.plan, "easy"), marker="tag")["description"], "tag")

    def test_races_are_not_workouts(self):
        roles = {s["role"] for s, _ in plan_dto.session_dtos(self.plan)}
        self.assertFalse(roles & {"race", "b_race"})

    def test_no_lt_means_no_target(self):
        plan = sample_plan(lt=None)

        def leaves(items):
            for step in items:
                if step["type"] == "RepeatGroupDTO":
                    yield from leaves(step["workoutSteps"])
                else:
                    yield step

        for _s, dto in plan_dto.session_dtos(plan):
            for step in leaves(dto["workoutSegments"][0]["workoutSteps"]):
                self.assertEqual(step["targetType"]["workoutTargetTypeId"], 1)
                self.assertNotIn("targetValueOne", step)

    def test_render_reads_the_dto(self):
        text = plan_dto.render(plan_dto.workout_dto(first(self.plan, "strides")))
        self.assertTrue(text.startswith("Coach Easy + strides: "))
        self.assertIn("6 x (100 m run at ", text)
        self.assertIn("60 s recovery", text)

    def test_hash_is_stable_and_does_not_change_the_dto(self):
        dto = plan_dto.workout_dto(first(self.plan, "long"))
        before = copy.deepcopy(dto)
        self.assertRegex(plan_dto.dto_hash(dto), r"^[0-9a-f]{64}$")
        self.assertEqual(plan_dto.dto_hash(dto), plan_dto.dto_hash(before))
        self.assertEqual(dto, before)


class StepValues(unittest.TestCase):
    """dto_valid's own value checks (upstream checks ids and keys only)."""

    def steps(self, dto):
        return dto["workoutSegments"][0]["workoutSteps"]

    def test_every_sample_dto_has_sane_values(self):
        for _s, dto in plan_dto.session_dtos(sample_plan()):
            self.assertEqual(plan_dto.step_value_problems(dto), [])

    def test_bad_values_are_reported(self):
        plan = sample_plan()
        easy = plan_dto.workout_dto(first(plan, "easy"))
        strides = plan_dto.workout_dto(first(plan, "strides"))
        edits = {
            "zero distance": (easy, lambda d: self.steps(d)[0].update(endConditionValue=0.0)),
            "51 km": (easy, lambda d: self.steps(d)[0].update(endConditionValue=51_000.0)),
            "pace min = max": (
                easy,
                lambda d: self.steps(d)[0].update(targetValueTwo=self.steps(d)[0]["targetValueOne"]),
            ),
            "pace over 7 m/s": (easy, lambda d: self.steps(d)[0].update(targetValueTwo=7.5)),
            "no steps": (easy, lambda d: d["workoutSegments"][0].update(workoutSteps=[])),
            "zero repeats": (
                strides,
                lambda d: next(s for s in self.steps(d) if s["type"] == "RepeatGroupDTO").update(numberOfIterations=0),
            ),
            "zero-second jog": (
                strides,
                lambda d: next(s for s in self.steps(d) if s["type"] == "RepeatGroupDTO")["workoutSteps"][1].update(
                    endConditionValue=0.0
                ),
            ),
        }
        for name, (dto, edit) in edits.items():
            with self.subTest(edit=name):
                bad = copy.deepcopy(dto)
                edit(bad)
                self.assertTrue(plan_dto.step_value_problems(bad))


class WithoutUpstream(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(plan_dto, "_upstream", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_checks_say_skipped(self):
        checks = plan_dto.check_plan(sample_plan(), 3.55)
        self.assertEqual([c["id"] for c in checks], ["dto_valid", "cross_engine"])
        self.assertTrue(all(c["ok"] and c["detail"] == plan_dto.SKIPPED for c in checks))
        self.assertIsNone(plan_dto.validate({}))
        self.assertIsNone(plan_dto.classify({}, {}))


@unittest.skipUnless(HAVE_UPSTREAM, UPSTREAM_SKIP)
class WithUpstream(unittest.TestCase):
    def test_every_sample_dto_passes_upstreams_checks_unchanged(self):
        plan = sample_plan()
        for s, dto in plan_dto.session_dtos(plan):
            with self.subTest(key=s["key"]):
                self.assertEqual(plan_dto.validate(dto), [])

    def test_the_daily_classifier_agrees_with_the_plan(self):
        plan = sample_plan()
        athlete = {"lt_speed_mps": 3.55, "lt_hr": None, "ftp_w": None}
        seen = set()
        for s, dto in plan_dto.session_dtos(plan):
            c = plan_dto.classify(dto, athlete)
            if s["role"] in ("threshold", "intervals"):
                self.assertTrue(c["hard"], s["key"])
            if s["role"] in ("easy", "strides"):
                self.assertFalse(c["hard"] or c["long"], s["key"])
            seen.add(s["role"])
        self.assertTrue({"easy", "strides", "threshold", "long"} <= seen)
        self.assertTrue(all(c["ok"] for c in plan_dto.check_plan(plan, 3.55)))

    def test_a_broken_dto_is_reported(self):
        dto = plan_dto.workout_dto(first(sample_plan(), "easy"))
        dto["workoutSegments"][0]["workoutSteps"][0]["endCondition"] = {
            "conditionTypeId": 3,
            "conditionTypeKey": "time",
        }
        self.assertTrue(plan_dto.validate(dto))

    def test_cross_engine_catches_an_easy_label_on_a_hard_session(self):
        plan = sample_plan()
        for w in plan["weeks"]:
            for s in w["sessions"]:
                if s["role"] == "threshold":
                    s["hard_or_long"] = False
        check = {c["id"]: c for c in plan_dto.check_plan(plan, 3.55)}
        self.assertFalse(check["cross_engine"]["ok"])

    def test_dto_valid_catches_a_distance_step_of_0_m(self):
        plan = sample_plan()
        first(plan, "easy")["steps"][0]["distance_m"] = 0
        check = {c["id"]: c for c in plan_dto.check_plan(plan, 3.55)}
        self.assertFalse(check["dto_valid"]["ok"])
        self.assertIn("distance step", check["dto_valid"]["detail"])

    def test_selfcheck(self):
        plan_dto.selfcheck()


# --- multisport (v4, step D): one DTO path for every sport, the brick ------------------------------------------
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def golden_session(name, role):
    """The first session of `role` (with steps) in golden `name` (ext/tests/fixtures/plan): a real session shape."""
    with open(os.path.join(FIXTURES, "plan", f"{name}.json"), encoding="ascii") as fh:
        plan = json.load(fh)["plan"]
    return copy.deepcopy(next(s for w in plan["weeks"] for s in w["sessions"] if s["role"] == role and s["steps"]))


def rekey(session, day, slot, **changes):
    out = {**copy.deepcopy(session), "key": f"{day:%Y%m%d}-{slot}", "date": day.isoformat(), **changes}
    out["weekday"] = pe.WEEKDAYS[day.weekday()]
    return out


def brick_run(day, minutes=20):
    """The run of a brick as plan_engine.session_json writes a run (no "sport"): an easy timed run, key -brick."""
    return {
        "key": f"{day:%Y%m%d}-brick",
        "date": day.isoformat(),
        "weekday": pe.WEEKDAYS[day.weekday()],
        "role": "easy",
        "km": 3.3,
        "minutes": minutes,
        "pace": "6:14-6:51",
        "hard_or_long": False,
        "structure": f"{minutes} min easy off the bike",
        "steps": [{"type": "interval", "time_s": minutes * 60, "speed_mps": [2.433, 2.671]}],
    }


def power_ride(day, slot="bike"):
    """A ride with % FTP targets (power_pct; plan_bike with an FTP)."""
    return {
        "key": f"{day:%Y%m%d}-{slot}",
        "date": day.isoformat(),
        "weekday": pe.WEEKDAYS[day.weekday()],
        "role": "sweetspot",
        "sport": "bike",
        "km": None,
        "minutes": 60,
        "hard_or_long": True,
        "structure": "2 x 12 min sweet spot",
        "steps": [
            {"type": "warmup", "time_s": 900, "power_pct": [55, 75]},
            {
                "type": "repeat",
                "times": 2,
                "steps": [
                    {"type": "interval", "time_s": 720, "power_pct": [88, 93]},
                    {"type": "recovery", "time_s": 300},
                ],
            },
            {"type": "cooldown", "time_s": 1260, "power_pct": [50, 65]},
        ],
    }


def multisport_sessions(start):
    """Three days of a triathlon week (synthetic, from the goldens' shapes), each day's sessions listed out of
    write order: day 1 a brick (the run listed first, then the long ride), day 2 an easy run and a swim, day 3
    a sweet-spot ride (% FTP) and a threshold swim."""
    d1, d2, d3 = (start + dt.timedelta(days=i) for i in range(3))
    return [
        brick_run(d1),
        rekey(golden_session("g10", "long"), d1, "bike"),
        rekey(golden_session("g1", "easy"), d2, "run"),
        rekey(golden_session("g11", "easy"), d2, "swim"),
        power_ride(d3),
        rekey(golden_session("g11", "threshold"), d3, "swim"),
    ]


def multisport_plan(start=dt.date(2026, 12, 2), sports=("swim", "bike", "run")):
    return {
        "weeks": [{"sessions": multisport_sessions(start)}],
        "invariants": {"ok": True},
        "inputs": {"sport": "tri", "plan_sports": list(sports)},
        "content_hash": "c" * 64,
    }


def leaves(steps):
    for st in steps:
        if st["type"] == "RepeatGroupDTO":
            yield from leaves(st["workoutSteps"])
        else:
            yield st


class Multisport(unittest.TestCase):
    def setUp(self):
        self.plan = multisport_plan()
        self.by_key = {s["key"]: (s, d) for s, d in plan_dto.session_dtos(self.plan)}

    def test_each_sessions_sport_from_its_field_or_its_key(self):
        self.assertEqual(
            {k: plan_dto.session_sport(s) for k, (s, _d) in self.by_key.items()},
            {
                "20261202-brick": "run",
                "20261202-bike": "bike",
                "20261203-run": "run",
                "20261203-swim": "swim",
                "20261204-bike": "bike",
                "20261204-swim": "swim",
            },
        )
        self.assertEqual(plan_dto.session_sport({"key": "20261204-swim"}), "swim")
        self.assertEqual(plan_dto.session_sport({"key": "20261204-bike"}), "bike")
        self.assertEqual(plan_dto.session_sport({"key": "20261204-run", "sport": "rowing"}), "run")
        self.assertEqual(plan_dto.session_slot({"key": "20261204-brick~abcdef12"}), "run")
        self.assertEqual(plan_dto.session_slot({"key": "w03-long"}), "run")

    def test_sport_types_and_names(self):
        names = {k: (d["sportType"]["sportTypeId"], d["workoutName"]) for k, (_s, d) in self.by_key.items()}
        self.assertEqual(
            names,
            {
                "20261202-brick": (1, "Coach Brick run"),
                "20261202-bike": (2, "Coach Long ride"),
                "20261203-run": (1, "Coach Easy"),
                "20261203-swim": (4, "Coach Easy swim"),
                "20261204-bike": (2, "Coach Sweet spot"),
                "20261204-swim": (4, "Coach Threshold swim"),
            },
        )
        for _s, d in self.by_key.values():
            self.assertEqual(d["sportType"], d["workoutSegments"][0]["sportType"])

    def test_a_brick_is_a_ride_and_a_separate_run_the_same_day(self):
        ride = self.by_key["20261202-bike"][1]
        run = self.by_key["20261202-brick"][1]
        self.assertEqual(ride["sportType"]["sportTypeKey"], "cycling")
        self.assertEqual(run["sportType"]["sportTypeKey"], "running")
        self.assertEqual(run["estimatedDurationInSecs"], 20 * 60)
        self.assertTrue(plan_dto.render(run).startswith("Coach Brick run: 20 min run at "))
        # a brick run that is not on a -brick key is an ordinary run
        plain = plan_dto.workout_dto({**brick_run(dt.date(2026, 12, 2)), "key": "20261202-run"})
        self.assertEqual(plain["workoutName"], "Coach Easy")

    def test_spike_s1_facts(self):
        """docs/training-plan.md "Garmin facts": % FTP is power.zone id 2 in percent (low first), a cycling HR zone
        id 4 with zoneNumber, never absolute watts (id 6 on a ride); a swim is sport 4 with poolLength and
        poolLengthUnit at the workout level, strokeType free on its non-rest steps, rest steps on time, pace.zone
        in m/s slower first."""
        power = list(leaves(self.by_key["20261204-bike"][1]["workoutSegments"][0]["workoutSteps"]))
        work = power[1]
        self.assertEqual(work["targetType"], {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.zone"})
        self.assertEqual(
            (work["targetValueOne"], work["targetValueTwo"], work["targetValueUnit"]),
            (88.0, 93.0, {"unitKey": "percent"}),
        )
        zones = list(leaves(self.by_key["20261202-bike"][1]["workoutSegments"][0]["workoutSteps"]))
        self.assertEqual(zones[0]["targetType"], {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"})
        self.assertEqual(zones[0]["zoneNumber"], 2)
        for key in ("20261202-bike", "20261204-bike"):
            for st in leaves(self.by_key[key][1]["workoutSegments"][0]["workoutSteps"]):
                self.assertNotEqual(st["targetType"]["workoutTargetTypeId"], 6, key)
                self.assertNotIn("strokeType", st)
        swim = self.by_key["20261204-swim"][1]
        self.assertEqual(swim["sportType"], {"sportTypeId": 4, "sportTypeKey": "swimming"})
        self.assertEqual((swim["poolLength"], swim["poolLengthUnit"]["unitKey"]), (25.0, "meter"))
        steps = list(leaves(swim["workoutSegments"][0]["workoutSteps"]))
        for st in steps:
            if st["stepType"]["stepTypeKey"] == "rest":
                self.assertNotIn("strokeType", st)
                self.assertEqual(st["endCondition"]["conditionTypeKey"], "time")
            else:
                self.assertEqual(st["strokeType"], {"strokeTypeId": 6, "strokeTypeKey": "free"})
        paced = [st for st in steps if st["targetType"]["workoutTargetTypeKey"] == "pace.zone"]
        self.assertTrue(paced)
        for st in paced:
            self.assertLess(st["targetValueOne"], st["targetValueTwo"])
            self.assertLess(st["targetValueTwo"], 3.0)  # m/s, a swim's speed
        for _s, d in self.by_key.values():
            self.assertEqual(plan_dto.step_value_problems(d), [])

    def test_a_lap_button_rest(self):
        swim = rekey(golden_session("g11", "easy"), dt.date(2026, 12, 3), "swim")
        swim["steps"][1]["steps"][1] = {"type": "rest", "lap_button": True}
        dto = plan_dto.workout_dto(swim)
        rest = dto["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][1]
        self.assertEqual(rest["endCondition"], {"conditionTypeId": 1, "conditionTypeKey": "lap.button"})
        self.assertIsNone(rest["endConditionValue"])
        self.assertNotIn("strokeType", rest)
        self.assertEqual(plan_dto.step_value_problems(dto), [])
        self.assertIn("until lap button rest", plan_dto.render(dto))
        # only a swim's rest may end on the lap button
        run = plan_dto.workout_dto(golden_session("g1", "easy"))
        run["workoutSegments"][0]["workoutSteps"][0]["endCondition"] = dict(rest["endCondition"])
        self.assertTrue(plan_dto.step_value_problems(run))

    @unittest.skipUnless(HAVE_UPSTREAM, UPSTREAM_SKIP)
    def test_dto_valid_and_cross_engine_cover_every_sport(self):
        checks = {c["id"]: c for c in plan_dto.check_plan(self.plan, 3.55, 250)}
        self.assertTrue(checks["dto_valid"]["ok"], checks["dto_valid"]["detail"])
        self.assertTrue(checks["cross_engine"]["ok"], checks["cross_engine"]["detail"])
        athlete = {"lt_speed_mps": 3.55, "lt_hr": None, "ftp_w": 250}
        sports = {k: plan_dto.classify(d, athlete)["sport"] for k, (_s, d) in self.by_key.items()}
        self.assertEqual(set(sports.values()) >= {"run", "bike", "swim"}, True, sports)
        self.assertFalse(plan_dto.classify(self.by_key["20261202-brick"][1], athlete)["hard"])
        # cross_engine sees a ride or a swim the plan calls easy but the daily report calls long or hard
        for key in ("20261202-bike", "20261204-swim"):
            with self.subTest(key=key):
                plan = copy.deepcopy(self.plan)
                for s in plan["weeks"][0]["sessions"]:
                    if s["key"] == key:
                        s["hard_or_long"] = False
                check = {c["id"]: c for c in plan_dto.check_plan(plan, 3.55, 250)}
                self.assertFalse(check["cross_engine"]["ok"])
                self.assertIn(key, check["cross_engine"]["detail"])

    @unittest.skipUnless(HAVE_UPSTREAM, UPSTREAM_SKIP)
    def test_a_lap_button_rest_passes_upstream(self):
        swim = rekey(golden_session("g11", "easy"), dt.date(2026, 12, 3), "swim")
        swim["steps"][1]["steps"][1] = {"type": "rest", "lap_button": True}
        self.assertEqual(plan_dto.validate(plan_dto.workout_dto(swim)), [])


if __name__ == "__main__":
    unittest.main()
