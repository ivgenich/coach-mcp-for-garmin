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


if __name__ == "__main__":
    unittest.main()
