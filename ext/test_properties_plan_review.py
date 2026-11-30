"""Property-based tests (Hypothesis) for plan_review.inputs_from_echo:

    python3 -m unittest discover -s ext -p "test_properties_plan_review.py" -v

Skipped ("needs hypothesis") where hypothesis is not installed. Runs are derandomized, keep no example
database and stay bounded (max_examples), so CI sees the same examples every time. The property: any PlanInputs
of any sport (run, bike, swim, triathlon by preset or legs, a plan of several sports), with every field drawn,
comes back equal from its echo stored as JSON (review 1.2.0 RUN-4/TW-4: the triathlon fields were dropped).
The engine is not run; the inputs need not be plannable, only canonical (days sorted, without repeats, as
echo() writes them).
"""

import datetime as dt
import json
import unittest

import plan_engine as pe
import plan_review as pr

try:
    from hypothesis import HealthCheck, given, settings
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

NEEDS_HYPOTHESIS = "needs hypothesis"
PROPS = dict(max_examples=40, deadline=None, derandomize=True, database=None,
             suppress_health_check=[HealthCheck.too_slow])
START = dt.date(2027, 1, 4)

dates = st.integers(0, 400).map(lambda n: START + dt.timedelta(days=n))
weekday = st.integers(0, 6)
weekdays = st.sets(weekday, max_size=7).map(lambda s: tuple(sorted(s)))
amount = st.floats(0.5, 100000.0, allow_nan=False, allow_infinity=False)
maybe_amount = st.none() | amount


@st.composite
def override(draw):
    return pe.Override(
        kind=draw(st.sampled_from(pe.OVERRIDE_KINDS)),
        key=draw(st.sampled_from(["", "20270105-run", "20270106-bike", "20270107-swim", "20270109-brick"])),
        date=draw(st.none() | dates), date_b=draw(st.none() | dates), week_start=draw(st.none() | dates),
        km=draw(maybe_amount), weekday=draw(st.none() | weekday),
        sport=draw(st.sampled_from([None, "run", "bike", "swim"])), minutes=draw(maybe_amount), m=draw(maybe_amount))


@st.composite
def plan_inputs(draw):
    sport = draw(st.sampled_from(["run", "bike", "swim", "tri"]))
    by_legs = sport == "tri" and draw(st.booleans())
    return pe.PlanInputs(
        race_date=draw(dates),
        race_distance=draw(st.sampled_from(pe.RACE_DISTANCES + ("sprint", "olympic", "70.3", "full"))),
        goal_time_s=draw(st.none() | st.integers(600, 60000)),
        b_races=tuple(pe.BRace(d, k) for d, k in draw(st.lists(st.tuples(dates, st.sampled_from(pe.B_RACE_KINDS)),
                                                               max_size=3))),
        run_days=draw(weekdays), rest_days=draw(weekdays), long_run_day=draw(weekday),
        quality_per_week=draw(st.integers(0, 3)), max_long_km=draw(st.floats(6.0, 32.0, allow_nan=False)),
        blocked_dates=tuple(sorted(draw(st.sets(dates, max_size=4)))),
        overrides=tuple(draw(st.lists(override(), max_size=3))),
        long_share=draw(st.sampled_from([0.5, 0.4, 0.45, 0.6])), course_id=draw(st.none() | st.integers(1, 10 ** 9)),
        easy_band_slowdown=draw(st.sampled_from([0.0, 0.03, 0.06])), sport=sport, distance_m=draw(maybe_amount),
        plan_sports=draw(st.sampled_from([(), ("run",), ("bike",), ("swim",), ("run", "bike"), ("run", "swim"),
                                          ("swim", "bike", "run")])),
        bike_days=draw(weekdays), long_ride_day=draw(st.none() | weekday), bike_quality=draw(st.none() | st.integers(0, 2)),
        max_long_ride_min=draw(maybe_amount), swim_days=draw(weekdays), long_swim_day=draw(weekday),
        swim_quality=draw(st.integers(0, 2)), max_long_swim_m=draw(st.sampled_from([4200.0, 3000.0, 1500.0])),
        swim_threshold_s=draw(st.none() | st.floats(60.0, 240.0, allow_nan=False)),
        pool_length_m=draw(st.sampled_from([None, 25.0, 50.0, 22.86])),
        tri_preset=draw(st.sampled_from([None, "sprint", "olympic", "70.3", "full"])) if not by_legs else None,
        legs_m=(draw(amount), draw(amount), draw(amount)) if by_legs else None,
        brick_day=draw(st.none() | weekday) if sport == "tri" else None,
        quality_given=draw(st.sampled_from([(), ("run",), ("swim",), ("run", "swim")])))


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class EchoRoundTrip(unittest.TestCase):
    """test_plan_review's test_inputs_round_trip_every_field_every_sport holds that every field is covered."""

    @settings(**PROPS)
    @given(plan_inputs())
    def test_echo_stored_as_json_gives_the_same_inputs(self, inputs):
        stored = json.loads(json.dumps(inputs.echo()))
        back = pr.inputs_from_echo(stored)
        self.assertEqual(back, inputs)
        self.assertEqual(back.echo(), inputs.echo())


if __name__ == "__main__":
    unittest.main()
