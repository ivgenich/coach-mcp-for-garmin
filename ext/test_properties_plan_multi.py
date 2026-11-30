"""Property-based tests (Hypothesis) for a bike A race (plan_multi, plan_bike, rules v4 step B):

    python3 -m unittest discover -s ext -p "test_properties_plan_multi.py" -v

Skipped ("needs hypothesis") where hypothesis is not installed. Runs are derandomized, keep no example
database and stay bounded (max_examples), so CI sees the same examples every time. The properties: no
invariant fails for any bike race the engine accepts (any history from none to 14 h a week, with or without an
FTP, heart-rate zones or recorded loads, any ride days and quality), the same inputs give the same
content_hash, a ride never outlasts the long-ride cap, and a tighter max_long_ride_min never lengthens a ride.
"""

import dataclasses
import datetime as dt
import unittest

import plan_bike as pb
import plan_engine as pe
import plan_multi as pm
import plan_tools as pt

try:
    from hypothesis import HealthCheck, assume, given, settings
    from hypothesis import strategies as st
    HAVE_HYPOTHESIS = True
except ImportError:  # the classes below are skipped; the shim only lets the module load
    HAVE_HYPOTHESIS = False

    class _Absent:
        """Stands in for hypothesis.strategies: every attribute, call and | is itself."""

        def __getattr__(self, name):
            return self

        def __call__(self, *args, **kwargs):
            return self

        def __or__(self, other):
            return self

    st = HealthCheck = _Absent()

    def given(*args, **kwargs):
        def keep(fn):
            return fn
        return keep

    settings = given

    def assume(condition):
        return True

NEEDS_HYPOTHESIS = "needs hypothesis"
PROPS = dict(max_examples=60, deadline=None, derandomize=True, database=None,
             suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
TODAY = dt.date(2026, 11, 25)


@st.composite
def bike_case(draw):
    weeks = draw(st.integers(7, 30))
    race = pe.monday(TODAY) + dt.timedelta(days=7 * weeks + draw(st.integers(0, 6)))
    by_km = draw(st.booleans())
    km = draw(st.integers(40, 300)) if by_km else None
    goal = None if by_km else draw(st.integers(3600, 36000))
    days = tuple(sorted(draw(st.sets(st.integers(0, 6), min_size=2, max_size=7))))
    inputs = pe.PlanInputs(
        race_date=race, sport="bike", race_distance="custom", distance_m=float(km * 1000) if km else None,
        goal_time_s=goal, plan_sports=("bike",), run_days=days,
        long_ride_day=draw(st.sampled_from(days)), bike_quality=draw(st.integers(0, 2)),
        max_long_ride_min=draw(st.none() | st.sampled_from([90.0, 150.0, 240.0, 360.0])))
    hours = tuple(draw(st.lists(st.floats(0.0, 14.0, allow_nan=False), min_size=8, max_size=8)))
    longest = draw(st.floats(0.0, 6.0, allow_nan=False))
    targets = draw(st.sampled_from(["power", "hr", "none"]))
    loads = draw(st.sampled_from([None, {}, {"garmin_gap": 0.3}, {"run_min": 45.0}]))
    snap = pb.sample_snapshot(TODAY, hours, longest, ftp_w=230 if targets == "power" else None,
                              lthr=160 if targets == "hr" else None, zones=targets == "hr", loads=loads)
    return inputs, snap


def build(inputs, snap):
    try:
        return pe.build_plan(inputs, snap, what_if_runs=False)
    except pe.PlanError:
        assume(False)
        raise


def ride_minutes(plan, role=None):
    return [s["minutes"] for w in plan["weeks"] for s in w["sessions"]
            if s["role"] != "race" and (role is None or s["role"] == role)]


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class BikePlanProperties(unittest.TestCase):
    @settings(**PROPS)
    @given(bike_case())
    def test_every_invariant_holds(self, case):
        plan = build(*case)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertTrue(all(s["sport"] == "bike" for w in plan["weeks"] for s in w["sessions"]))

    @settings(**dict(PROPS, max_examples=25))
    @given(bike_case())
    def test_deterministic(self, case):
        self.assertEqual(build(*case)["content_hash"], build(*case)["content_hash"])

    @settings(**PROPS)
    @given(bike_case())
    def test_no_ride_outlasts_the_cap(self, case):
        inputs, snap = case
        plan = build(inputs, snap)
        event_s, _why = pb.event_seconds(inputs, snap)
        cap_min = pb.minutes(pb.long_cap_s(inputs, event_s))
        self.assertLessEqual(max(ride_minutes(plan) or [0]), cap_min)

    @settings(**dict(PROPS, max_examples=30))
    @given(bike_case())
    def test_a_tighter_long_ride_limit_never_lengthens_a_ride(self, case):
        inputs, snap = case
        loose = build(dataclasses.replace(inputs, max_long_ride_min=None), snap)
        tight = build(dataclasses.replace(inputs, max_long_ride_min=120.0), snap)
        self.assertLessEqual(max(ride_minutes(tight, "long") or [0]), 120)
        self.assertLessEqual(max(ride_minutes(tight) or [0]), max(max(ride_minutes(loose) or [0]), 120))



# --- multisport plans (step D: the coordinator, plan_multi.build_combined) ----------------------------------------

MULTI_PROPS = dict(PROPS, max_examples=40)
TRI_DAY = dt.date(2027, 11, 24)
SLOT_SPORT = {"run": "run", "bike": "bike", "swim": "swim", "brick": "run"}


@st.composite
def multi_case(draw):
    tri = draw(st.booleans())
    weeks = draw(st.integers(8, 26))
    race = pe.monday(TRI_DAY) + dt.timedelta(days=7 * weeks + draw(st.integers(0, 6)))
    rest = tuple(sorted(draw(st.sets(st.integers(0, 6), min_size=0, max_size=2))))
    run_days = tuple(d for d in range(7) if d not in rest)
    swim_days = tuple(sorted(draw(st.sets(st.integers(0, 6), min_size=2, max_size=5))))
    if not set(swim_days) - set(rest):
        swim_days = run_days
    swim_days = swim_days if swim_days != (1, 3, 5, 6) else run_days
    if tri:
        sports = draw(st.sampled_from([(), ("bike", "run"), ("swim", "bike", "run"), ("swim", "run"),
                                       ("swim", "bike")]))
        preset = draw(st.sampled_from(["sprint", "olympic", "70.3", "full"]))
        inputs = pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset,
                               plan_sports=sports, rest_days=rest, run_days=run_days)
    else:
        sport = draw(st.sampled_from(["run", "bike", "swim"]))
        others = draw(st.sets(st.sampled_from(["run", "bike", "swim"]), min_size=1, max_size=2))
        sports = tuple(s for s in ("swim", "bike", "run") if s in others | {sport})
        if len(sports) < 2:
            sports = tuple(s for s in ("swim", "bike", "run") if s in {sport, "run" if sport != "run" else "bike"})
        dist = {"run": dict(race_distance=draw(st.sampled_from(["10k", "half", "marathon"]))),
                "bike": dict(race_distance="custom", distance_m=float(draw(st.integers(60, 200)) * 1000)),
                "swim": dict(race_distance="custom", distance_m=float(draw(st.sampled_from([1500, 3800]))))}[sport]
        inputs = pe.PlanInputs(race_date=race, sport=sport, plan_sports=sports, rest_days=rest, run_days=run_days,
                               **dist)
    run_km = draw(st.sampled_from([[0] * 8, [20, 22, 21, 24, 22, 25, 23, 24], [40, 42, 38, 45, 41, 44, 43, 46]]))
    bike_h = draw(st.sampled_from([[0] * 8, [3, 3.5, 3, 4, 3.5, 4, 3.5, 4], [7, 8, 7.5, 8, 8.5, 8, 9, 8.5]]))
    swim_m = draw(st.sampled_from([[0] * 8, [3000, 3500, 3200, 3600, 3400, 3500, 3600, 3800]]))
    snap = pm.sample_snapshot(TRI_DAY, run_km, bike_h, swim_m, loads=draw(st.booleans()))
    if "swim" in inputs.sports:
        inputs = dataclasses.replace(inputs, swim_days=swim_days)
    return inputs, snap


def multi_build(inputs, snap):
    try:
        return pe.build_plan(inputs, snap, what_if_runs=False)
    except pe.PlanError as exc:
        if str(exc).startswith("no_week_layout"):   # a week with no layout fails plainly: not a property
            assume(False)
        raise


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class MultisportProperties(unittest.TestCase):
    @settings(**MULTI_PROPS)
    @given(multi_case())
    def test_every_invariant_holds(self, case):
        plan = multi_build(*case)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        ids = set(plan["invariants"]["checked"])
        for rule in ("one_session_per_sport_per_day", "max_sessions_per_day", "one_hard_per_day", "brick_shape",
                     "one_run_per_day", "no_adjacent_hard", "slot_matches_sport"):
            self.assertIn(rule, ids)

    @settings(**MULTI_PROPS)
    @given(multi_case())
    def test_two_sessions_a_day_at_most_and_each_key_slot_matches_its_sport(self, case):
        plan = multi_build(*case)
        per_day = {}
        for w in plan["weeks"]:
            for s in w["sessions"]:
                if s["role"] == "race":
                    continue
                per_day[s["date"]] = per_day.get(s["date"], 0) + 1
                slot = s["key"].split("-", 1)[1]
                self.assertEqual(SLOT_SPORT[slot], s.get("sport", "run"), s["key"])
        self.assertLessEqual(max(per_day.values(), default=0), 2)

    @settings(**dict(PROPS, max_examples=15))
    @given(multi_case())
    def test_deterministic(self, case):
        self.assertEqual(multi_build(*case)["content_hash"], multi_build(*case)["content_hash"])

    @settings(**dict(PROPS, max_examples=40))
    @given(multi_case())
    def test_each_legs_long_check_and_long_short_of_race_agree(self, case):
        # 5d: one basis for the feasibility's long checks and long_short_of_race
        import test_plan_shape
        self.assertEqual(test_plan_shape.long_checks_disagree(multi_build(*case)), [])

    @settings(**dict(PROPS, max_examples=40))
    @given(multi_case())
    def test_long_sessions_build_or_are_said_and_hard_days_never_run_three(self, case):
        # D-long and D-hard (owner's Claude-app test): a long session flat for 6 normal weeks has long_held, a
        # triathlon's long run is at most 0.55 of its week unless a warning says why, and no third hard day in a
        # row stands unsaid
        import test_plan_shape
        plan = multi_build(*case)
        self.assertEqual(test_plan_shape.flat_long_unsaid(plan), [])
        self.assertEqual(test_plan_shape.long_share_unsaid(plan), [])
        self.assertEqual(test_plan_shape.third_hard_days(plan), [])
        self.assertEqual(test_plan_shape.brick_short_unsaid(plan), [])   # D-brick

    @settings(**dict(PROPS, max_examples=40))
    @given(multi_case())
    def test_no_slot_the_layout_dropped_fits_beside_what_was_planned(self, case):
        # 5.1: the counterfactual of slot_unused (test_plan_shape.counterfactual_slots)
        import test_plan_shape
        self.assertEqual(test_plan_shape.counterfactual_slots(multi_build(*case)), [])

    @settings(**dict(PROPS, max_examples=30))
    @given(multi_case(), st.data())
    def test_b_races_and_overrides_keep_every_rule_and_never_add_load(self, case, data):
        # 1.2: random B races (any kind, 0 to 2) and overrides (any of the eight kinds, with or without a sport,
        # on the plan's own sessions): every invariant holds, and no override raises any sport's weekly volume or
        # its long session above the plan with the same B races and no override
        inputs, snap = case
        first, last = pe.week1_start(TRI_DAY), pe.monday(inputs.race_date)
        span = (last - first).days
        b_races = tuple(sorted({pe.BRace(first + dt.timedelta(days=data.draw(st.integers(3, max(3, span - 1)))),
                                         data.draw(st.sampled_from(pe.B_RACE_KINDS)))
                                for _ in range(data.draw(st.integers(0, 2)))}, key=lambda b: b.date))
        assume(len({b.date for b in b_races}) == len(b_races))
        inputs = dataclasses.replace(inputs, b_races=b_races)
        base = multi_build(inputs, snap)
        self.assertTrue(base["invariants"]["ok"], base["invariants"]["failed"])
        mine = [s for w in base["weeks"] for s in w["sessions"]
                if s["role"] not in ("race", "b_race") and s["date"] > TRI_DAY.isoformat()]
        assume(mine)
        edits = []
        for _ in range(data.draw(st.integers(1, 3))):
            s = data.draw(st.sampled_from(mine))
            day = dt.date.fromisoformat(s["date"])
            sport = data.draw(st.sampled_from([None, s.get("sport", "run")]))
            unit = {"run": "km", "bike": "minutes", "swim": "m"}[s.get("sport", "run")]
            size = {"km": s["km"] or 0, "minutes": s["minutes"] or 0, "m": int((s["km"] or 0) * 1000)}[unit]
            amount = {unit: round(size * data.draw(st.sampled_from([0.5, 0.8, 1.2])), 1)}
            other = day + dt.timedelta(days=data.draw(st.integers(-3, 3)))
            kind = data.draw(st.sampled_from(pe.OVERRIDE_KINDS))
            edits.append({
                "move": pe.Override("move", key=s["key"], date=other, sport=sport),
                "swap": pe.Override("swap", date=day, date_b=other, sport=sport),
                "rest": pe.Override("rest", date=day, sport=sport),
                "easy": pe.Override("easy", date=day, sport=sport),
                "cap_week_km": pe.Override("cap_week_km", week_start=pe.monday(day), sport=sport, **amount),
                "long_run_day": pe.Override("long_run_day", week_start=pe.monday(day), weekday=other.weekday(),
                                            sport=sport),
                "cap_km": pe.Override("cap_km", key=s["key"], sport=sport, **amount),
                "cap_long": pe.Override("cap_long", date=day, sport=sport, **amount),
            }[kind])
        plan = multi_build(dataclasses.replace(inputs, overrides=tuple(edits)), snap)
        self.assertTrue(plan["invariants"]["ok"], (plan["invariants"]["failed"], plan["overrides"]))
        self.assertEqual(len(plan["overrides"]["applied"]) + len(plan["overrides"]["refused"]), len(edits))

        def volumes(p):
            out = {}
            for w in p["weeks"]:
                out[(w["start"], "run")] = (w["planned_km"], w["long_km"] or 0)
                for sp, b in (w.get("sports") or {}).items():
                    out[(w["start"], sp)] = (b["planned"] or 0, b["long"] or 0)
            return out

        before = volumes(base)
        for key, (planned, long_) in volumes(plan).items():
            self.assertLessEqual(planned, before[key][0], (key, plan["overrides"]))
            self.assertLessEqual(long_, before[key][1], (key, plan["overrides"]))

    @settings(**dict(PROPS, max_examples=10))
    @given(multi_case())
    def test_every_what_if_variant_keeps_every_rule(self, case):
        inputs, snap = case
        multi_build(inputs, snap)   # a case with no week layout is not one
        plan = pe.build_plan(inputs, snap)
        for v in plan["what_if"]:
            self.assertTrue(v["invariants_ok"], v["variant"])
            self.assertEqual(set(v["by_sport"]), set(inputs.sports))

    @settings(**dict(PROPS, max_examples=30))
    @given(st.sampled_from(["run", "bike", "swim"]), st.sets(st.sampled_from(["run", "bike", "swim"]), min_size=1))
    def test_plan_sports_without_the_race_sport_is_refused(self, sport, others):
        assume(sport not in others)
        sports = tuple(s for s in ("swim", "bike", "run") if s in others)
        inputs = pe.PlanInputs(race_date=dt.date(2028, 5, 1), sport=sport, plan_sports=sports,
                               race_distance="custom" if sport != "run" else "half",
                               distance_m=100000.0 if sport == "bike" else 3800.0 if sport == "swim" else None)
        with self.assertRaises(pe.PlanError) as cm:
            pe.check_inputs(inputs)
        self.assertEqual(str(cm.exception), "plan_sports must include the race's own sport")

    @settings(**dict(PROPS, max_examples=20))
    @given(st.sampled_from(["5k", "10k", "half", "marathon"]), st.integers(10, 24))
    def test_run_only_inputs_keep_their_hash(self, distance, weeks):
        # a run plan never goes through the coordinator: plan_sports run gives the plan without it, byte for byte
        race = pe.monday(TRI_DAY) + dt.timedelta(days=7 * weeks + 6)
        snap = pe.sample_snapshot(TRI_DAY)
        plain = pe.PlanInputs(race_date=race, race_distance=distance)
        same = dataclasses.replace(plain, plan_sports=("run",))
        self.assertFalse(pe.multisport(same))
        a = pe.build_plan(plain, snap, what_if_runs=False)
        self.assertEqual(a["weeks"], pe.build_plan(same, snap, what_if_runs=False)["weeks"])
        # through the tools plan_sports run is the default (), so the hash is the same too
        self.assertEqual(pt.parse_plan_sports("run", "run"), ())
        self.assertNotIn("plan_sports", a["inputs"])


if __name__ == "__main__":
    unittest.main()
