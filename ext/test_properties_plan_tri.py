"""Property-based tests (Hypothesis) for plan_tri:

    python3 -m unittest discover -s ext -p "test_properties_plan_tri.py" -v

Skipped ("needs hypothesis") where hypothesis is not installed. Runs are derandomized, keep no example database
and are bounded (max_examples), so CI sees the same examples every time. The properties: legs written in km
parse back to the same metres and out-of-bound legs are refused; the race estimate grows with distance and
shrinks with speed, and a preset is its own nearest preset; the peak split never passes a sport's share, its own
history ceiling or the total, and the total never passes the preset's hours; the brick run stays in its bounds
and never shortens within a phase; every layout the search returns passes layout_problems, the search is
deterministic, and on small specs it finds a layout exactly when trying every day does.
"""

import datetime as dt
import math
import unittest

import plan_tri as tri
from plan_engine import Meters, MetersPerSecond, Seconds
from test_plan_tri import brute_force_layouts

try:
    from hypothesis import HealthCheck, example, given, settings
    from hypothesis import strategies as st
    HAVE_HYPOTHESIS = True
except ImportError:  # the class below is skipped; the shim only lets the module load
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

    settings = example = given

NEEDS_HYPOTHESIS = "needs hypothesis"
PROPS = dict(max_examples=80, deadline=None, derandomize=True, database=None,
             suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
W = dt.date(2026, 11, 30)
SPORTS3 = ("swim", "bike", "run")
BOUNDS = tri.RULES["triathlon"]["leg_bounds_m"]

days = st.integers(min_value=0, max_value=6)
day_sets = st.sets(days, max_size=7).map(lambda s: tuple(sorted(s)))
speeds = st.floats(min_value=0.5, max_value=20.0, allow_nan=False)
paces = st.floats(min_value=60.0, max_value=300.0, allow_nan=False)


def legs_in_bounds():
    def leg(sport):
        lo, hi = BOUNDS[sport]
        return st.integers(min_value=int(lo), max_value=int(hi))   # whole metres
    return st.tuples(leg("swim"), leg("bike"), leg("run"))


@st.composite
def week_specs(draw, max_items=None):
    sports = tuple(s for s in SPORTS3 if draw(st.booleans())) or ("run",)
    quality = {s: draw(st.integers(min_value=0, max_value=2)) for s in sports}
    long_sports = tuple(s for s in sports if draw(st.booleans()))
    brick = {"bike", "run"} <= set(sports) and draw(st.booleans())
    brick_day = draw(st.none() | days) if brick else None
    long_day = {s: draw(days) for s in long_sports if draw(st.integers(min_value=0, max_value=3)) == 0}
    rest = draw(st.sets(days, max_size=2).map(lambda s: tuple(sorted(s))))
    allowed = {s: draw(day_sets) for s in sports if draw(st.booleans())}
    fixed = tuple(tri.FixedSession(W + dt.timedelta(days=draw(st.integers(min_value=-1, max_value=7))),
                                   draw(st.sampled_from(("run", "bike", "swim", "other"))), draw(st.booleans()))
                  for _ in range(draw(st.integers(min_value=0, max_value=3))))
    pair = draw(st.booleans())   # a triathlon's long ride and long run may be on adjacent days
    spec = tri.WeekSpec(W, sports, quality=quality, long_sports=long_sports, long_day=long_day, brick=brick,
                        brick_day=brick_day, rest_days=rest, allowed_days=allowed, fixed=fixed, long_pair=pair)
    if max_items is not None:
        while len(tri._items(spec)) > max_items:   # trim quality sessions, then long sessions
            q = {s: n for s, n in spec.quality.items()}
            busy = [s for s in q if q[s]]
            if busy:
                q[busy[-1]] -= 1
                spec = tri.WeekSpec(W, sports, quality=q, long_sports=spec.long_sports, long_day=spec.long_day,
                                    brick=spec.brick, brick_day=spec.brick_day, rest_days=rest,
                                    allowed_days=allowed, fixed=fixed, long_pair=pair)
            else:
                spec = tri.WeekSpec(W, sports, quality=q, long_sports=(), brick=False, rest_days=rest,
                                    allowed_days=allowed, fixed=fixed, long_pair=pair)
    return spec


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class TriProperties(unittest.TestCase):
    @settings(**PROPS)
    @given(legs_in_bounds())
    def test_legs_round_trip(self, legs):
        text = ",".join(f"{m / 1000:.3f}" for m in legs)
        parsed = tri.parse_legs(text)
        self.assertEqual((parsed.swim_m, parsed.bike_m, parsed.run_m), tuple(float(m) for m in legs))

    @settings(**PROPS)
    @given(st.sampled_from(SPORTS3), st.floats(min_value=0.0, max_value=1000.0, allow_nan=False))
    def test_out_of_bounds_refused(self, sport, km):
        lo, hi = BOUNDS[sport]
        legs = dict(swim=1.5, bike=40.0, run=10.0)
        legs[sport] = km
        text = ",".join(f"{legs[s]:.4f}" for s in SPORTS3)
        inside = lo <= round(km, 4) * 1000 <= hi
        if inside:
            tri.parse_legs(text)
        else:
            with self.assertRaises(tri.TriInputError):
                tri.parse_legs(text)

    @settings(**PROPS)
    @given(legs_in_bounds(), paces, speeds, speeds, st.floats(min_value=0, max_value=900, allow_nan=False),
           st.sampled_from(SPORTS3), st.floats(min_value=1.01, max_value=2.0))
    def test_estimate_monotone(self, legs, pace, bike, run, trans, sport, factor):
        base = tri.Legs(*(Meters(float(m)) for m in legs))
        args = (pace, MetersPerSecond(bike), MetersPerSecond(run), Seconds(trans))
        t0 = tri.estimate_race_s(base, *args)
        longer = dict(swim_m=base.swim_m, bike_m=base.bike_m, run_m=base.run_m)
        longer[f"{sport}_m"] = Meters(longer[f"{sport}_m"] * factor)
        self.assertGreater(tri.estimate_race_s(tri.Legs(**longer), *args), t0)
        self.assertGreater(tri.estimate_race_s(base, pace * factor, *args[1:]), t0)
        self.assertLess(tri.estimate_race_s(base, pace, MetersPerSecond(bike * factor), *args[2:]), t0)
        self.assertTrue(math.isfinite(t0) and t0 > 0)

    @settings(**PROPS)
    @given(st.sampled_from(tri.PRESET_NAMES), st.none() | paces, st.none() | speeds, st.none() | speeds)
    def test_preset_is_its_own_nearest(self, name, pace, bike, run):
        self.assertEqual(tri.nearest_preset(tri.TRI_PRESETS[name].legs, pace, bike, run), name)

    @settings(**PROPS)
    @given(st.sampled_from(tri.PRESET_NAMES),
           st.fixed_dictionaries({s: st.floats(min_value=0, max_value=20, allow_nan=False) for s in SPORTS3}),
           st.floats(min_value=1.0, max_value=1.5), st.sets(st.sampled_from(SPORTS3), min_size=1))
    def test_split_bounds(self, name, history, ceiling, sports):
        p = tri.TRI_PRESETS[name]
        out = tri.split_peak(name, history, ceiling, sports=tuple(s for s in SPORTS3 if s in sports))
        self.assertLessEqual(out.total_hours, p.peak_hours + 1e-9)
        self.assertLessEqual(out.total_hours, sum(history.values()) * ceiling + 1e-9)
        self.assertLessEqual(sum(out.hours.values()), out.total_hours + 1e-9)
        for s, h in out.hours.items():
            self.assertLessEqual(h, p.share[s] * out.total_hours + 1e-9)
            self.assertLessEqual(h, history[s] * ceiling + 1e-9)
            self.assertGreaterEqual(h, 0.0)
            self.assertAlmostEqual(h, min(p.share[s] * out.total_hours, history[s] * ceiling))

    @settings(**PROPS)
    @given(st.sampled_from(("base", "build", "peak", "taper", "race", "b_race")), st.sampled_from(tri.PRESET_NAMES),
           st.integers(min_value=0, max_value=20))
    @example("build", "70.3", 5)    # CI 1.2.0 final7: 35 min, D-brick's build step after 30 (was read as > 30)
    @example("build", "full", 20)
    @example("build", "olympic", 20)
    @example("peak", "sprint", 20)
    def test_brick_bounds(self, phase, name, i):
        # D-brick (docs/training-plan.md, CHANGELOG 1.2.0): build 15 min +5 a week to 30; a 70.3 and a full then
        # +5 every other build week up to 45, their peak up to 45; a sprint and an olympic stop at 30
        m = tri.brick_run(phase, name, i)
        cap = tri.brick_cap(phase, name)
        self.assertLessEqual(m, cap)
        self.assertLessEqual(tri.brick_run(phase, name, i), tri.brick_run(phase, name, i + 1))
        long_preset = name in ("70.3", "full")
        if phase in ("build", "peak"):
            self.assertGreaterEqual(m, 15)
            self.assertLessEqual(m, 45 if long_preset else 30)
            if phase == "build":
                self.assertEqual(m, min(45, 30 + 5 * ((i - 3) // 2)) if long_preset and i > 3 else min(30, 15 + 5 * i))
        else:
            self.assertEqual(m, 0)

    @settings(**PROPS)
    @given(week_specs())
    def test_layouts_valid_and_deterministic(self, spec):
        result = tri.week_layout_candidates(spec)
        self.assertEqual(result, tri.week_layout_candidates(spec))
        if result.layout is not None:
            self.assertEqual(tri.layout_problems(spec, result.layout), [])
        else:
            self.assertTrue((result.reason or "").startswith("no_week_layout: "))
        self.assertLessEqual(result.nodes, tri.RULES["triathlon"]["layout"]["max_nodes"])

    @settings(**dict(PROPS, max_examples=40))
    @given(week_specs(max_items=4))
    def test_search_finds_a_layout_exactly_when_one_exists(self, spec):
        result = tri.week_layout_candidates(spec, max_nodes=10**6)
        self.assertEqual(result.layout is not None, bool(brute_force_layouts(spec)))


if __name__ == "__main__":
    unittest.main()
