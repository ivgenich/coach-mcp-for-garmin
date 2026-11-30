"""Property-based tests (Hypothesis) for plan_swim (plan rules v4, step C):

    python3 -m unittest discover -s ext -p "test_properties_plan_swim.py" -v

Skipped ("needs hypothesis") where hypothesis is not installed. Derandomized, no example database, and a bounded
max_examples (the CI full leg is close to its time limit). For random swim distances, day sets, pools, thresholds,
B races, blocked dates, fixed calendar sessions and recorded loads: no invariant fails, the same inputs give the same
content_hash, each normal week grows within the swim's own cap, each day holds at most two sessions, each session
key's slot matches its sport, every swim's steps add up to its metres (whole pool lengths in its pool) and every swim
DTO passes the step checks.
"""

import dataclasses
import datetime as dt
import unittest

import plan_dto
import plan_engine as pe
import plan_sports
import plan_swim
from test_plan_swim import swim_snapshot

try:
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st
    HAVE_HYPOTHESIS = True
except ImportError:  # the classes below are skipped; the shim only lets the module load
    HAVE_HYPOTHESIS = False

    class _Absent:
        def __getattr__(self, name):
            return self

        def __call__(self, *args, **kwargs):
            return self

    st = HealthCheck = _Absent()

    def given(*args, **kwargs):
        def keep(fn):
            return fn
        return keep

    settings = given

NEEDS_HYPOTHESIS = "needs hypothesis"
PROPS = dict(max_examples=40, deadline=None, derandomize=True, database=None,
             suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
TODAY = dt.date(2026, 11, 25)


@st.composite
def swim_case(draw):
    today = TODAY + dt.timedelta(days=draw(st.integers(0, 6)))
    weeks = draw(st.integers(3, 20))
    first = pe.week1_start(today)
    race = first + dt.timedelta(days=7 * (weeks - 1) + draw(st.integers(0, 6)))
    swim_days = tuple(sorted(draw(st.sets(st.integers(0, 6), min_size=2, max_size=7))))
    rest = tuple(sorted(set(range(7)) - set(swim_days)))
    long_day = draw(st.one_of(st.sampled_from(swim_days), st.integers(0, 6)))
    distance = draw(st.sampled_from((400.0, 750.0, 1500.0, 1900.0, 3800.0, 5000.0, 10000.0)))
    per_week = draw(st.sampled_from(((0, 0, 0), (800, 1000, 0), (1500, 2000, 2500), (3000, 3500, 4000),
                                     (2500, 3000, 3500))))
    pool = draw(st.sampled_from((25.0, 50.0, 22.86)))
    open_water = draw(st.booleans())
    loads = draw(st.sampled_from((None, 0.0, 0.1, 0.3)))
    snap = swim_snapshot(today, [per_week] * 8, pool_m=pool, pace_s=draw(st.floats(80, 160)),
                         open_water=open_water, gap=loads)
    b_races = ()
    if draw(st.booleans()) and weeks >= 5:
        b_day = first + dt.timedelta(days=draw(st.integers(7, 7 * (weeks - 2))))
        b_races = (pe.BRace(b_day, draw(st.sampled_from(pe.B_RACE_KINDS))),)
    blocked = tuple(first + dt.timedelta(days=draw(st.integers(0, 7 * weeks))) for _ in range(draw(st.integers(0, 4))))
    fixed = tuple(pe.FixedSession(first + dt.timedelta(days=draw(st.integers(0, 7 * weeks))),
                                  draw(st.sampled_from(("bike", "swim", "run"))), draw(st.booleans()),
                                  draw(st.booleans()), draw(st.one_of(st.none(), st.floats(20, 300))))
                  for _ in range(draw(st.integers(0, 5))))
    snap = dataclasses.replace(snap, fixed=fixed)
    threshold = draw(st.one_of(st.none(), st.floats(70, 200)))
    goal_pace = draw(st.one_of(st.none(), st.integers(70, 200)))
    inputs = pe.PlanInputs(race_date=race, race_distance="custom", distance_m=distance, sport="swim",
                           goal_time_s=int(goal_pace * distance / 100) if goal_pace else None, b_races=b_races,
                           swim_days=swim_days, rest_days=rest, run_days=swim_days, long_swim_day=long_day,
                           swim_quality=draw(st.integers(0, 2)),
                           max_long_swim_m=draw(st.sampled_from((1500.0, 3000.0, 4200.0))), blocked_dates=blocked,
                           swim_threshold_s=round(threshold) if threshold else None,
                           pool_length_m=draw(st.sampled_from((None, 25.0, 50.0, 22.86))))
    return inputs, snap


def _sessions(plan):
    return [s for w in plan["weeks"] for s in w["sessions"]]


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class SwimPlanProperties(unittest.TestCase):
    @settings(**PROPS)
    @given(swim_case())
    def test_no_invariant_fails_and_the_plan_is_deterministic(self, case):
        inputs, snap = case
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        again = pe.build_plan(dataclasses.replace(inputs), dataclasses.replace(snap), what_if_runs=False)
        self.assertEqual(plan["content_hash"], again["content_hash"])

    @settings(**PROPS)
    @given(swim_case())
    def test_growth_days_keys_and_steps(self, case):
        inputs, snap = case
        plan = pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))
        basis = pe.plan_basis(pe.build_plan(inputs, snap, what_if_runs=False))
        sr = plan_swim.SWIM_RULES
        last = basis["v0_m"]
        new = basis["v0_raw_m"] < sr["min_v0_m"]
        for w in plan["weeks"]:
            planned = w["sports"]["swim"]["planned"]
            if w["kind"] == "normal":
                allowed = last + sr["new_step_m"] if new else last * (1 + pe.RULES["growth_max"])
                self.assertLessEqual(planned, allowed + 1.0, w["week"])
                last = min(basis["weeks"][w["start"]]["base_m"], allowed)
        per_day = {}
        for s in _sessions(plan):
            per_day[s["date"]] = per_day.get(s["date"], 0) + (0 if s["role"] in ("race", "b_race") else 1)
            slot = s["key"].split("-", 1)[1]
            # a B race's sport can be "tri" (app test 8a), which has no slot: the race keys come first
            expected = ({"race": "race", "b_race": "b"}[s["role"]] if s["role"] in ("race", "b_race") else
                        plan_sports.slot_of(s.get("sport", "run")))
            self.assertEqual(slot, expected)
            if s.get("sport") == "swim" and s["role"] not in ("race", "b_race"):   # a swim B race: sport only (8a)
                total = 0.0
                for st_ in s["steps"]:
                    reps = st_.get("times", 1)
                    for leaf in st_.get("steps", [st_]):
                        total += reps * leaf.get("distance_m", 0)
                        if "distance_m" in leaf:
                            pool = s["pool"]["length"] * (plan_swim.YARD_M if s["pool"]["unit"] == "yd" else 1.0)
                            lengths = leaf["distance_m"] / pool
                            self.assertAlmostEqual(lengths, round(lengths), places=2)
                self.assertAlmostEqual(total, s["m"], delta=1.0)
                self.assertEqual(plan_dto.step_value_problems(plan_dto.workout_dto(s)), [])
        for day in per_day:
            fixed = sum(1 for f in snap.fixed if f.date.isoformat() == day)
            self.assertLessEqual(per_day[day] + fixed, 2 if per_day[day] else 99)


if __name__ == "__main__":
    unittest.main()
