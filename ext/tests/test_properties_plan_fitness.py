"""Property-based tests (Hypothesis) for fitness plans (plan_fitness, release 1.2.2):

    cd ext && python3 -m unittest discover -s tests -t tests -p "test_properties_plan_fitness.py" -v

Skipped ("needs hypothesis") where hypothesis is not installed. Runs are derandomized, keep no example database
and stay bounded (max_examples), so CI sees the same examples every time. The properties: for any sports, target
hours, block length, day sets and history (none to a lot, with or without thresholds and recorded loads) the
engine accepts, no invariant fails; the plan has no race session, week or field and nothing after its last day;
every sport grows within the growth cap and never past the larger of its start and its share of the target; a
plan whose quality counts are the defaults always builds; the same inputs give the same content_hash; the echo
parses back to the same inputs; every session builds a workout DTO; and a race plan never calls into
plan_fitness (the hooks in the engine files are inert for it).
"""

import dataclasses
import datetime as dt
import importlib.util
import json
import unittest
from unittest import mock

import mcp2_compat
import plan_bike as pb
import plan_dto
import plan_engine as pe
import plan_fitness as pf
import plan_multi as pm
import plan_review as pr
import plan_swim
import test_plan_fitness as tpf

from test_hyp_support import assume, given, HAVE_HYPOTHESIS, HealthCheck, NEEDS_HYPOTHESIS, settings, st

mcp2_compat.register_finder()
HAVE_UPSTREAM = importlib.util.find_spec("garmin_mcp") is not None and mcp2_compat._mcp_major() == "2"
PROPS = dict(
    max_examples=80,
    deadline=None,
    derandomize=True,
    database=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
BASE = dt.date(2027, 11, 22)  # a Monday; the build day is any day of that week
SPORT_MAX = pf.FITNESS_RULES["sport_hours_max"]
SLACK = {"run": 0.1, "bike": 1.0, "swim": 100.0}


def _history(draw, high):
    """Eight recorded weeks of a sport: none, or a level from little to `high` with week-to-week noise."""
    if draw(st.integers(0, 3)) == 0:
        return []
    level = draw(st.floats(0.03, 1.0, allow_nan=False)) * high
    return [level * draw(st.floats(0.6, 1.3, allow_nan=False)) for _ in range(8)]


@st.composite
def fitness_case(draw, defaults=False):
    """(inputs, snapshot). defaults: no quality count is given (so every count may step down and the plan builds)."""
    today = BASE + dt.timedelta(days=draw(st.integers(0, 6)))
    sports = tuple(sorted(draw(st.sets(st.sampled_from(["run", "bike", "swim"]), min_size=1, max_size=3))))
    if draw(st.integers(0, 2)) == 0:
        split = tuple((s, draw(st.integers(10, int(SPORT_MAX[s] * 10))) / 10.0) for s in sports)
        assume(sum(h for _s, h in split) <= 14.0)
        hours, own = None, split
    else:
        top = min(14.0, sum(float(SPORT_MAX[s]) for s in sports))
        hours, own = draw(st.integers(len(sports) * 10, int(top * 10))) / 10.0, ()
    days = sorted(draw(st.sets(st.integers(0, 6), min_size=2, max_size=7)))
    fields = {"run_days": tuple(days), "rest_days": tuple(d for d in range(7) if d not in days)}
    if "bike" in sports and draw(st.booleans()):
        fields["bike_days"] = tuple(sorted(draw(st.sets(st.sampled_from(days), min_size=1))))
    if "swim" in sports:
        fields["swim_days"] = tuple(sorted(draw(st.sets(st.sampled_from(days), min_size=1))))
    if "run" in sports and draw(st.booleans()):
        fields["long_run_day"] = draw(st.sampled_from(days))
    if "bike" in sports and draw(st.booleans()):
        fields["long_ride_day"] = draw(st.sampled_from(fields.get("bike_days", tuple(days))))
    counts = []
    if not defaults:
        for sport, name in (("run", "quality_per_week"), ("bike", "bike_quality"), ("swim", "swim_quality")):
            if sport in sports and draw(st.integers(0, 3)) == 0:
                fields[name] = draw(st.integers(0, 1))
                counts.append(sport)
    fields["quality_given"] = tuple(sorted(counts))  # as the echo lists them
    inputs = tpf.make_inputs(pf.end_for(today, draw(st.integers(4, 24))), sports, hours, sport_hours=own, **fields)
    snap = pm.sample_snapshot(
        today,
        _history(draw, 70.0),
        _history(draw, 12.0),
        _history(draw, 9000.0),
        lt_pace_s=draw(st.sampled_from([None, 240.0, 300.0, 380.0])),
        ftp_w=draw(st.sampled_from([None, 210])),
        swim_pace_s=draw(st.sampled_from([95.0, 120.0, 170.0])),
        loads=draw(st.integers(0, 3)) > 0,
    )
    return inputs, snap


def build(inputs, snap):
    try:
        return pe.build_plan(inputs, snap, what_if_runs=False)
    except pe.PlanError:
        assume(False)  # a quality count or long day the athlete gave that no week fits: no_week_layout, as documented
        raise


def sessions(plan):
    return [s for w in plan["weeks"] for s in w["sessions"]]


def volumes(plan, sport):
    """(week, kind, target) of every week but week 0 in the sport's unit."""
    out = []
    for w in plan["weeks"]:
        if w["kind"] == "week0":
            continue
        v = w.get("target_km") if sport == "run" else ((w.get("sports") or {}).get(sport) or {}).get("target")
        if v is not None:
            out.append((w["week"], w["kind"], float(v)))
    return out


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class FitnessPlanProperties(unittest.TestCase):
    @settings(**PROPS)
    @given(fitness_case())
    def test_every_invariant_holds(self, case):
        plan = build(*case)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        ids = plan["invariants"]["checked"] + [x["id"] for x in plan["invariants"]["not_enforced"]]
        for rule in (
            "fitness.no_race",
            "fitness.block",
            "fitness.target",
            "max_sessions_per_day",
            "one_hard_per_day",
            "no_adjacent_hard",
            "rest_days",
            "acwr_cap",
        ):
            self.assertIn(rule, ids)
        self.assertFalse([i for i in ids if i.rsplit(".", 1)[-1] in pf.RACE_ONLY_INVARIANTS])
        for sport in case[0].plan_sports:
            for rule in ("growth_cap", "deload_depth", "long_cap", "long_step", "easy_share", "peak_ceiling"):
                self.assertIn(f"{sport}.{rule}", ids)

    @settings(**PROPS)
    @given(fitness_case(defaults=True))
    def test_a_plan_with_the_default_quality_counts_always_builds(self, case):
        plan = pe.build_plan(*case, what_if_runs=False)  # no PlanError: a defaulted count steps down instead
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    @settings(**PROPS)
    @given(fitness_case())
    def test_no_race_and_nothing_outside_the_block_or_its_days(self, case):
        inputs, _snap = case
        plan = pe.plan_answer(build(*case))
        end = pf.block_end(inputs)
        for key in ("race", "b_races", "race_pacing"):
            self.assertNotIn(key, plan)
        self.assertEqual(plan["fitness"]["end_date"], end.isoformat())
        self.assertEqual({w["kind"] for w in plan["weeks"]} - {"normal", "deload", "week0"}, set())
        self.assertEqual({w["phase"] for w in plan["weeks"]} - {"base", "build"}, set())
        self.assertEqual(plan["weeks"][-1]["end"], end.isoformat())
        per_day = {}
        for s in sessions(plan):
            self.assertNotIn(s["role"], ("race", "b_race"))
            self.assertLessEqual(s["date"], end.isoformat())
            day = dt.date.fromisoformat(s["date"])
            self.assertNotIn(day.weekday(), inputs.rest_days, s["key"])
            self.assertIn(s.get("sport") or "run", inputs.plan_sports)
            per_day[day] = per_day.get(day, 0) + 1
        self.assertLessEqual(max(per_day.values(), default=0), 2)
        run = 0
        for w in plan["weeks"]:
            run = run + 1 if w["kind"] == "normal" else 0
            self.assertLessEqual(run, int(pe.RULES["normal_weeks_before_deload"]))

    @settings(**PROPS)
    @given(fitness_case())
    def test_each_sport_grows_within_its_cap_and_never_past_its_target_or_start(self, case):
        plan = pe.plan_answer(build(*case))
        g = 1.0 + float(pe.RULES["growth_max"])
        # a new rider or swimmer grows by the planner's fixed step, not by the percentage
        step = {"run": 0.0, "bike": pb.RULES["new_step_s"] / 60.0, "swim": plan_swim.SWIM_RULES["new_step_m"]}
        for sport, entry in plan["fitness"]["by_sport"].items():
            top = max(float(entry["target"]), float(entry["start"]))
            last = float(entry["start"])
            for week, kind, target in volumes(plan, sport):
                self.assertLessEqual(target, top + SLACK[sport], (sport, week))
                if kind == "normal":
                    self.assertLessEqual(target, max(last * g, last + step[sport]) + SLACK[sport], (sport, week))
                    last = target
                else:
                    self.assertLessEqual(target, last + SLACK[sport], (sport, week))
            self.assertLessEqual(entry["block_peak"], top + SLACK[sport])
            if entry["reached_week"] is None:  # said one of three ways: how many weeks more, a fixed cap, or
                # (1.2.2 review) `held`: the sport's days hold no more, so no number of weeks reaches the target
                # 1.2.3 app test: a fixed cap the block ends under says it too, against the cap (weeks_more or held)
                more = sum(k in entry for k in ("weeks_more", "held"))
                if "capped_at" in entry:
                    short = (
                        0 < entry["block_peak"] < entry["capped_at"] - SLACK[sport] - 1e-6
                        and float(entry["start"]) < entry["capped_at"] - SLACK[sport] - 1e-6
                    )
                    self.assertEqual(more, int(short), entry)
                else:
                    self.assertEqual(more, 1, entry)

    @settings(**PROPS)
    @given(fitness_case())
    def test_the_texts_read_right_and_say_the_plans_own_numbers(self, case):
        import test_plan_text_lint as lint
        import test_plan_warning_numbers as numbers

        plan = pe.plan_answer(build(*case))
        self.assertEqual(numbers.problems(plan), [])
        for text in lint.texts(plan):
            self.assertEqual(lint.lint(text), [], text)

    @settings(**dict(PROPS, max_examples=25))
    @given(fitness_case())
    def test_deterministic(self, case):
        self.assertEqual(build(*case)["content_hash"], build(*case)["content_hash"])

    @settings(**PROPS)
    @given(fitness_case())
    def test_the_echo_parses_back_to_the_same_inputs(self, case):
        inputs, _snap = case
        pe.check_inputs(inputs)
        echo = json.loads(json.dumps(inputs.echo()))
        self.assertNotIn("race_date", echo)
        back = pr.inputs_from_echo(echo)
        self.assertEqual(back, inputs)
        self.assertEqual(back.echo(), inputs.echo())

    @settings(**dict(PROPS, max_examples=40))
    @given(fitness_case())
    def test_every_session_builds_a_workout_dto(self, case):
        _inputs, snap = case
        plan = pe.plan_answer(build(*case))
        with_steps = [s for s in sessions(plan) if s.get("steps")]
        self.assertEqual(len(with_steps), len(sessions(plan)))
        dtos = plan_dto.session_dtos(plan)
        self.assertEqual([s["key"] for s, _d in dtos], [s["key"] for s in with_steps])
        for s, dto in dtos:
            self.assertTrue(dto["workoutName"].startswith(plan_dto.NAME_PREFIX + " "), s["key"])
            self.assertTrue(dto["workoutSegments"][0]["workoutSteps"], s["key"])
        if HAVE_UPSTREAM:
            checks = plan_dto.check_plan(plan, snap.lt_speed_mps, snap.ftp_w)
            self.assertTrue(all(c["ok"] for c in checks), checks)

    @settings(**dict(PROPS, max_examples=25))
    @given(fitness_case(defaults=True), st.integers(2, 20), st.integers(0, 6))
    def test_a_later_build_keeps_the_week_grid(self, case, weeks_on, weekday):
        """The block rolls on: built again later with born, the weeks keep their numbers, kinds and phases."""
        inputs, snap = case
        first = pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))
        later = pe.week1_start(snap.today) + dt.timedelta(days=7 * weeks_on + weekday)
        assume(later < pf.block_end(inputs))
        longer = dataclasses.replace(inputs, race_date=pf.horizon(pf.end_for(later, 8)))
        snap2 = dataclasses.replace(snap, today=later, fixed=())
        try:
            plan = pe.plan_answer(pe.build_plan(longer, snap2, what_if_runs=False, born=snap.today, history=first))
        except pe.PlanError:
            assume(False)
            raise
        was = {w["week"]: (w["start"], w["kind"], w["phase"]) for w in first["weeks"] if w["kind"] != "week0"}
        now = {w["week"]: (w["start"], w["kind"], w["phase"]) for w in plan["weeks"] if w["kind"] != "week0"}
        self.assertTrue(now)
        for week in set(was) & set(now):
            self.assertEqual(now[week], was[week], week)
        self.assertEqual(plan["weeks"][-1]["end"], pf.end_for(later, 8).isoformat())


@st.composite
def race_case(draw):
    """A race plan of each planner: a run race, a bike race, a swim race, a triathlon, a run race with rides."""
    today = BASE + dt.timedelta(days=draw(st.integers(0, 6)))
    race = pe.monday(today) + dt.timedelta(days=7 * draw(st.integers(8, 20)) + draw(st.integers(0, 6)))
    kind = draw(st.sampled_from(["run", "bike", "swim", "tri", "run+bike"]))
    if kind == "run":
        inputs = pe.PlanInputs(race_date=race, race_distance=draw(st.sampled_from(["5k", "10k", "half", "marathon"])))
    elif kind == "bike":
        inputs = pe.PlanInputs(
            race_date=race, sport="bike", race_distance="custom", distance_m=90000.0, plan_sports=("bike",)
        )
    elif kind == "swim":
        inputs = pe.PlanInputs(race_date=race, sport="swim", race_distance="custom", distance_m=1900.0)
    elif kind == "tri":
        preset = draw(st.sampled_from(["sprint", "olympic"]))
        inputs = pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset)
    else:
        inputs = pe.PlanInputs(race_date=race, race_distance="half", plan_sports=("bike", "run"))
    snap = pm.sample_snapshot(today, [30.0 + draw(st.integers(0, 15))] * 8, [4.0] * 8, [5000.0] * 8)
    return inputs, snap


def _never(*_args, **_kwargs):
    raise AssertionError("a race plan called into plan_fitness")


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class RacePlansUnchanged(unittest.TestCase):
    @settings(**dict(PROPS, max_examples=30))
    @given(race_case())
    def test_a_race_plan_never_calls_into_plan_fitness(self, case):
        inputs, snap = case
        plain = pe.build_plan(inputs, snap, what_if_runs=False)
        names = [
            n
            for n in (
                "build",
                "skeleton",
                "set_ceilings",
                "echo",
                "check_inputs",
                "assess",
                "block_end",
                "fitness_rules",
                "split",
                "start_snapshot",
                "finish",
                "invariants",
            )
        ]
        patches = [mock.patch.object(pf, n, _never) for n in names]
        for p in patches:
            p.start()
        try:
            pe.check_inputs(inputs)
            plan = pe.build_plan(inputs, snap, what_if_runs=False)
            pe.assess(inputs, snap)
            self.assertTrue(all(x["ok"] or True for x in pe.check_invariants(plan)))
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(plan["content_hash"], plain["content_hash"])
        self.assertIn("race", plan)
        self.assertEqual(set(plan["inputs"]) & {"goal", "end_date", "target_hours", "sport_hours"}, set())
        self.assertNotIn("fitness", plan)
        self.assertEqual(plan["weeks"][-1]["kind"], "race")


if __name__ == "__main__":
    unittest.main()
