"""plan_tri: triathlon presets, custom legs, race-time estimate, peak split, bricks and the week layout search
(plan rules v4, step D).

Standard library only.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import itertools
import math
import sys
import time
import unittest
from typing import Dict, List, Optional

import plan_tri as tri
from plan_engine import Meters, MetersPerSecond, Seconds

W = dt.date(2026, 11, 30)  # a Monday
SPORTS3 = ("swim", "bike", "run")
MON, TUE, WED, THU, FRI, SAT, SUN = range(7)


def day(i: int) -> dt.date:
    return W + dt.timedelta(days=i)


def brute_force_layouts(spec: tri.WeekSpec) -> List[tri.WeekLayout]:
    """Every layout of `spec` that layout_problems accepts, by trying every day for every session (small specs
    only): the search's answer is checked against it."""
    items = tri._items(spec)
    found: List[tri.WeekLayout] = []
    for days in itertools.product(range(7), repeat=len(items)):
        longs: Dict[str, int] = {}
        quality: Dict[str, List[int]] = {}
        brick: Optional[int] = None
        for item, d in zip(items, days):
            if item.kind in ("long", "long+brick"):
                longs[item.sport] = d
            if item.kind in ("brick", "long+brick"):
                brick = d
            if item.kind == "quality":
                quality.setdefault(item.sport, []).append(d)
        if any(len(set(v)) != len(v) or v != sorted(v) for v in quality.values()):
            continue
        layout = tri.WeekLayout(longs, {s: tuple(v) for s, v in quality.items()}, brick)
        if not tri.layout_problems(spec, layout):
            found.append(layout)
    return found


class Presets(unittest.TestCase):
    def test_table(self):
        got = {
            n: ((p.legs.swim_m, p.legs.bike_m, p.legs.run_m), tuple(p.share[s] for s in SPORTS3), p.peak_hours)
            for n, p in tri.TRI_PRESETS.items()
        }
        self.assertEqual(
            got,
            {
                "sprint": ((750, 20000, 5000), (0.20, 0.45, 0.35), 7),
                "olympic": ((1500, 40000, 10000), (0.20, 0.45, 0.35), 9),
                "70.3": ((1900, 90000, 21100), (0.15, 0.50, 0.35), 11),
                "full": ((3800, 180000, 42200), (0.15, 0.55, 0.30), 14),
            },
        )
        self.assertEqual(tri.PRESET_NAMES, ("sprint", "olympic", "70.3", "full"))
        for p in tri.TRI_PRESETS.values():
            self.assertAlmostEqual(sum(p.share.values()), 1.0)
            tri.validate_legs(p.legs)  # every preset is within the custom bounds
        with self.assertRaises(tri.TriInputError):
            tri.preset("ironman")


class ParseLegs(unittest.TestCase):
    def test_parses_km_to_metres(self):
        self.assertEqual(tri.parse_legs("1.9,90,21.1"), tri.Legs(Meters(1900.0), Meters(90000.0), Meters(21100.0)))
        self.assertEqual(tri.parse_legs(" 0.75 , 20 , 5 "), tri.TRI_PRESETS["sprint"].legs)
        self.assertEqual(tri.parse_legs("3.8,180,42.195").run_m, 42195.0)
        # whole metres stay whole (km x 1000 in binary floating point: 1.001 -> 1000.9999999999999 before)
        self.assertEqual(tri.parse_legs("0.2,5,1.001"), tri.Legs(Meters(200.0), Meters(5000.0), Meters(1001.0)))

    def test_bad_shapes_have_one_plain_text(self):
        for text in (
            "",
            "1.9,90",
            "1.9,90,21.1,5",
            "1.9,,21.1",
            "a,b,c",
            "-1.9,90,21.1",
            "1e3,90,21.1",
            "nan,90,21.1",
            "inf,90,21.1",
            "1.9;90;21.1",
            "1..9,90,21.1",
            "1" * 70,
            None,
            1.9,
        ):
            with self.subTest(text=text), self.assertRaises(tri.TriInputError) as caught:
                tri.parse_legs(text)  # type: ignore[arg-type]
            self.assertEqual(
                str(caught.exception), "legs must be three distances in km, swim,bike,run, for example 1.9,90,21.1"
            )

    def test_bounds_per_leg(self):
        cases = {
            "0.1,40,10": "the swim leg must be from 0.2 to 5 km",
            "5.1,40,10": "the swim leg must be from 0.2 to 5 km",
            "1.5,4,10": "the bike leg must be from 5 to 200 km",
            "1.5,201,10": "the bike leg must be from 5 to 200 km",
            "1.5,40,0.5": "the run leg must be from 1 to 42.2 km",
            "1.5,40,50": "the run leg must be from 1 to 42.2 km",
        }
        for text, message in cases.items():
            with self.subTest(text=text), self.assertRaises(tri.TriInputError) as caught:
                tri.parse_legs(text)
            self.assertEqual(str(caught.exception), message)
            self.assertNotIn(text.split(",")[0], str(caught.exception).replace("0.2", "").replace("5 km", ""))
        tri.parse_legs("0.2,5,1")
        tri.parse_legs("5,200,42.2")

    def test_validate_refuses_not_finite(self):
        with self.assertRaises(tri.TriInputError):
            tri.validate_legs(tri.Legs(Meters(math.nan), Meters(40000.0), Meters(10000.0)))


class RaceTime(unittest.TestCase):
    def test_sum_of_legs_and_transitions(self):
        legs = tri.TRI_PRESETS["olympic"].legs
        est = tri.race_estimate(legs, 120.0, MetersPerSecond(10.0), MetersPerSecond(4.0), Seconds(240.0))
        self.assertEqual((est.swim_s, est.bike_s, est.run_s, est.transitions_s), (1800.0, 4000.0, 2500.0, 240.0))
        self.assertEqual(est.total_s, 8540.0)
        self.assertEqual(est.fallbacks, ())
        self.assertEqual(
            tri.estimate_race_s(legs, 120.0, MetersPerSecond(10.0), MetersPerSecond(4.0), Seconds(240.0)), 8540.0
        )

    def test_fallbacks_are_named_and_documented_values(self):
        legs = tri.TRI_PRESETS["70.3"].legs
        est = tri.race_estimate(legs)
        self.assertEqual(est.fallbacks, ("swim_pace_s_per_100m", "bike_mps", "run_mps", "transitions_s"))
        self.assertAlmostEqual(est.swim_s, 19 * 130.0)
        self.assertAlmostEqual(est.bike_s, 90000 / 8.0)
        self.assertAlmostEqual(est.run_s, 21.1 * 345.0)
        self.assertEqual(est.transitions_s, 300.0)
        for bad in (0.0, -1.0, math.nan, math.inf):
            self.assertIn("bike_mps", tri.race_estimate(legs, bike_mps=MetersPerSecond(bad)).fallbacks)
        self.assertEqual(tri.race_estimate(legs, transitions=Seconds(0.0)).transitions_s, 0.0)
        self.assertIn("transitions_s", tri.race_estimate(legs, transitions=Seconds(-5.0)).fallbacks)

    def test_nearest_preset(self):
        for name, p in tri.TRI_PRESETS.items():
            self.assertEqual(tri.nearest_preset(p.legs), name)
            self.assertEqual(tri.nearest_preset(p.legs, 95.0, MetersPerSecond(11.0), MetersPerSecond(4.5)), name)
        self.assertEqual(tri.nearest_preset(tri.parse_legs("1,30,7.5")), "olympic")
        self.assertEqual(tri.nearest_preset(tri.parse_legs("0.4,10,2.5")), "sprint")
        self.assertEqual(tri.nearest_preset(tri.parse_legs("2,120,30")), "70.3")
        self.assertEqual(tri.nearest_preset(tri.parse_legs("4,200,42.195")), "full")
        self.assertEqual(tri.nearest_preset(tri.parse_legs("3,150,35")), "full")


class SplitPeak(unittest.TestCase):
    def test_share_binds_when_history_is_big(self):
        out = tri.split_peak(
            "70.3", {"swim": 3, "bike": 8, "run": 6}, 1.3, swim_pace_s_per_100m=120.0, run_mps=MetersPerSecond(3.0)
        )
        self.assertEqual(out.total_hours, 11.0)
        self.assertEqual(dict(out.limited_by), {"swim": "share", "bike": "share", "run": "share"})
        self.assertAlmostEqual(out.hours["bike"], 5.5)
        self.assertAlmostEqual(out.bike_s or 0, 5.5 * 3600)
        self.assertAlmostEqual(out.swim_m or 0, 0.15 * 11 * 3600 / 120 * 100)
        self.assertAlmostEqual(out.run_m or 0, 0.35 * 11 * 3600 * 3.0)
        self.assertEqual(out.new_sports, ())

    def test_history_binds_total_and_sport(self):
        # all-sport history 6 h x 1.2 = 7.2 h < 9 h; run share 0.35 x 7.2 = 2.52 h, own 1 h x 1.2 = 1.2 h
        out = tri.split_peak("olympic", {"swim": 1.5, "bike": 3.5, "run": 1.0}, 1.2)
        self.assertAlmostEqual(out.total_hours, 7.2)
        self.assertEqual(out.limited_by["run"], "history")
        self.assertAlmostEqual(out.hours["run"], 1.2)
        self.assertAlmostEqual(out.hours["bike"], 0.45 * 7.2)
        self.assertAlmostEqual(out.run_m or 0, 1.2 * 3600 * 1000 / 345)  # the run fallback speed

    def test_all_key_and_unplanned_sport(self):
        out = tri.split_peak("full", {"swim": 0, "bike": 9, "run": 5, "all": 20}, 1.3, sports=("bike", "run"))
        self.assertEqual(out.total_hours, 14.0)
        self.assertNotIn("swim", out.hours)
        self.assertIsNone(out.swim_m)
        self.assertEqual(out.new_sports, ())
        self.assertAlmostEqual(out.hours["bike"], 0.55 * 14)

    def test_new_sport_gets_zero_and_is_listed(self):
        out = tri.split_peak("sprint", {"bike": 4, "run": 4}, 1.3)
        self.assertEqual(out.hours["swim"], 0.0)
        self.assertEqual(out.new_sports, ("swim",))
        self.assertEqual(out.swim_m, 0.0)

    def test_bad_arguments(self):
        with self.assertRaises(ValueError):
            tri.split_peak("sprint", {}, 0.0)
        with self.assertRaises(ValueError):
            tri.split_peak("sprint", {}, math.nan)
        with self.assertRaises(ValueError):
            tri.split_peak("sprint", {}, 1.2, sports=("row",))
        with self.assertRaises(tri.TriInputError):
            tri.split_peak("half", {}, 1.2)
        out = tri.split_peak("sprint", {"swim": math.nan, "bike": -3, "run": 2}, 1.0)
        self.assertEqual((out.hours["swim"], out.hours["bike"]), (0.0, 0.0))


class Bricks(unittest.TestCase):
    def test_minutes_by_phase_and_preset(self):
        self.assertEqual([tri.brick_run("build", "olympic", i) for i in range(5)], [15, 20, 25, 30, 30])
        self.assertEqual([tri.brick_run("peak", "olympic", i) for i in range(3)], [30, 30, 30])
        self.assertEqual([tri.brick_run("peak", "sprint", i) for i in range(2)], [30, 30])
        # V2-F5: from the build's last brick (a 6-week build's 30 min; none: 15 min), +5 a peak week
        self.assertEqual([tri.brick_run("peak", "70.3", i, build_weeks=4) for i in range(4)], [35, 40, 45, 45])
        self.assertEqual([tri.brick_run("peak", "full", i, build_weeks=4) for i in range(4)], [35, 40, 45, 45])
        self.assertEqual([tri.brick_run("peak", "70.3", i) for i in range(4)], [15, 20, 25, 30])

    def test_a_long_race_build_keeps_growing_its_brick_run(self):
        # owner's Claude-app test, 2d: a 70.3's build held its brick run at 30 min for 10 weeks, then 35 and 40
        # in two peak weeks; after 30 a 70.3's and a full's build adds 5 min every other week up to 45, and a
        # peak week never runs less than the build's last
        for dist in ("70.3", "full"):
            self.assertEqual(
                [tri.brick_run("build", dist, i) for i in range(12)], [15, 20, 25, 30, 30, 35, 35, 40, 40, 45, 45, 45]
            )
            self.assertEqual([tri.brick_run("peak", dist, i, 8) for i in range(2)], [45, 45])
            self.assertEqual([tri.brick_run("peak", dist, i, 4) for i in range(3)], [35, 40, 45])
            self.assertEqual(tri.brick_cap("build", dist), 45)
        self.assertEqual([tri.brick_run("build", "olympic", i) for i in range(8)], [15, 20, 25] + [30] * 5)
        self.assertEqual([tri.brick_run("peak", "olympic", i, 8) for i in range(2)], [30, 30])
        for phase in ("base", "taper", "race", "b_race"):
            self.assertEqual(tri.brick_run(phase, "full", 2), 0)
            self.assertEqual(tri.brick_cap(phase, "full"), 0)
        self.assertEqual(tri.brick_run("build", "full", -3), 15)
        with self.assertRaises(tri.TriInputError):
            tri.brick_run("build", "half", 0)

    def test_checker(self):
        d = day(5)
        self.assertEqual(tri.brick_problems([(d, "bike", 180), (d, "brick", 30)], 30), [])
        self.assertEqual(
            tri.brick_problems([(d, "brick", 20)], 30), ["2026-12-05: a brick run without a ride the same day"]
        )
        self.assertEqual(
            tri.brick_problems([(d, "bike", 90), (d, "brick", 31)], 30), ["2026-12-05: a brick run longer than 30 min"]
        )
        self.assertEqual(
            tri.brick_problems([(d, "bike", 90), (d, "brick", 20), (d, "run", 40)], 30),
            ["2026-12-05: a brick run and another run the same day"],
        )
        self.assertEqual(
            tri.brick_problems([(d, "bike", 90), (d, "brick", 20), (d, "brick", 20)], 30),
            ["2026-12-05: more than one brick run"],
        )
        # no brick, nothing to check
        self.assertEqual(tri.brick_problems([(d, "run", 60), (day(6), "bike", 60)], 0), [])


class Layout(unittest.TestCase):
    def check(self, spec: tri.WeekSpec) -> tri.WeekLayout:
        result = tri.week_layout_candidates(spec)
        self.assertIsNotNone(result.layout, result.reason)
        assert result.layout is not None
        self.assertEqual(tri.layout_problems(spec, result.layout), [])
        self.assertIsNone(result.reason)
        return result.layout

    def test_triathlon_week_with_brick(self):
        spec = tri.WeekSpec(W, SPORTS3, quality={"swim": 1, "bike": 1, "run": 1}, brick=True)
        layout = self.check(spec)
        self.assertEqual(layout.brick_day, layout.long_days["bike"])
        self.assertEqual(layout, tri.week_layout_candidates(spec).layout)  # deterministic
        kinds = [k for _, _, k in layout.sessions()]
        self.assertEqual(kinds.count("brick"), 1)
        self.assertNotIn("brick_ride", kinds)

    def test_fixed_order_first_layout(self):
        # the long ride Saturday first, the long run Sunday first: both fit with no quality
        layout = self.check(tri.WeekSpec(W, ("bike", "run")))
        self.assertEqual(dict(layout.long_days), {"bike": SAT, "run": MON})  # Sat/Sun would be adjacent
        layout = self.check(tri.WeekSpec(W, ("bike", "run"), long_day={"run": SUN}))
        self.assertEqual(dict(layout.long_days), {"bike": MON, "run": SUN})
        layout = self.check(tri.WeekSpec(W, ("run",), quality={"run": 2}))
        self.assertEqual((layout.long_days["run"], layout.quality_days["run"]), (SUN, (MON, WED)))

    def test_a_long_swim_may_share_a_land_quality_day(self):
        # the default triathlon week: swims Tuesday, Thursday and the weekend, rest Monday and Friday
        spec = tri.WeekSpec(
            W,
            SPORTS3,
            quality={"bike": 1, "run": 1},
            rest_days=(MON, FRI),
            allowed_days={"swim": (TUE, THU, SAT, SUN)},
            long_pair=True,
        )
        self.assertIsNone(tri.week_layout_candidates(spec).layout)  # one hard session a day: no room
        shared = dataclasses.replace(spec, swim_share=True)
        layout = self.check(shared)
        self.assertEqual(dict(layout.long_days), {"bike": SAT, "run": SUN, "swim": TUE})
        self.assertEqual(dict(layout.quality_days), {"bike": (TUE,), "run": (THU,)})
        self.assertNotEqual(tri.layout_problems(spec, layout), [])  # only with swim_share
        # never a quality swim, a long ride or run, or a calendar session beside the long swim
        swim_q = dataclasses.replace(shared, quality={"swim": 1, "bike": 1, "run": 1})
        result = tri.week_layout_candidates(swim_q)
        self.assertIsNone(result.layout, result.reason)
        busy = dataclasses.replace(
            shared,
            fixed=(
                tri.FixedSession(W + dt.timedelta(days=TUE), "other", True),
                tri.FixedSession(W + dt.timedelta(days=THU), "other", True),
            ),
        )
        self.assertIsNone(tri.week_layout_candidates(busy).layout)

    def test_first_places_one_sport_before_the_others(self):
        # a run race with rides: the run's long session and quality sessions take their days first
        spec = tri.WeekSpec(W, ("bike", "run"), quality={"run": 1}, rest_days=(MON, FRI), first="run")
        layout = self.check(spec)
        self.assertEqual(dict(layout.long_days), {"run": SUN, "bike": THU})
        self.assertEqual(dict(layout.quality_days), {"run": (TUE,)})
        plain = self.check(dataclasses.replace(spec, first=None))  # the long ride takes Saturday first
        self.assertEqual(
            (dict(plain.long_days), dict(plain.quality_days)), ({"bike": SAT, "run": TUE}, {"run": (THU,)})
        )
        with self.assertRaises(ValueError):
            tri.week_layout_candidates(dataclasses.replace(spec, first="swim"))

    def test_swims_only_against_swims(self):
        layout = self.check(tri.WeekSpec(W, ("swim", "run"), quality={"swim": 2, "run": 2}, long_day={"run": SUN}))
        hard_days = sorted(
            [
                layout.long_days["run"],
                *layout.quality_days["run"],
                layout.long_days["swim"],
                *layout.quality_days["swim"],
            ]
        )
        self.assertEqual(len(hard_days), len(set(hard_days)))  # one hard a day
        swims = sorted([layout.long_days["swim"], *layout.quality_days["swim"]])
        self.assertTrue(all(b - a > 1 for a, b in zip(swims, swims[1:])))

    def test_brick_on_its_own_day(self):
        spec = tri.WeekSpec(W, SPORTS3, long_sports=("run",), brick=True, brick_day=WED, long_day={"run": SAT})
        layout = self.check(spec)
        self.assertEqual(layout.brick_day, WED)
        self.assertIn((WED, "bike", "brick_ride"), layout.sessions())
        self.assertIn((WED, "brick", "brick"), layout.sessions())
        spec = tri.WeekSpec(W, SPORTS3, brick=True, brick_day=SUN, long_day={"bike": SUN})
        self.assertEqual(self.check(spec).brick_day, SUN)

    def test_no_hard_beside_a_brick(self):
        spec = tri.WeekSpec(
            W, ("bike", "run", "swim"), long_sports=("bike",), quality={"swim": 1}, brick=True, long_day={"bike": WED}
        )
        layout = self.check(spec)
        self.assertNotIn(layout.quality_days["swim"][0], (TUE, THU))

    def test_rest_and_allowed_days(self):
        spec = tri.WeekSpec(
            W,
            ("bike", "run"),
            quality={"run": 1},
            rest_days=(MON, FRI),
            allowed_days={"bike": (SAT, SUN), "run": (TUE, WED, THU, SUN)},
        )
        layout = self.check(spec)
        self.assertIn(layout.long_days["bike"], (SAT, SUN))
        for d, _slot, _ in layout.sessions():
            self.assertNotIn(d, (MON, FRI))

    def test_fixed_sessions_count(self):
        fixed = (
            tri.FixedSession(day(SAT), "bike", True),
            tri.FixedSession(day(-1), "run", True),
            tri.FixedSession(day(WED), "other", False),
            tri.FixedSession(day(WED), "swim", False),
        )
        spec = tri.WeekSpec(W, ("run",), quality={"run": 1}, fixed=fixed)
        layout = self.check(spec)
        self.assertNotIn(layout.long_days["run"], (FRI, SAT, SUN, MON, WED))  # SAT ride, last Sunday's run
        self.assertNotIn(layout.quality_days["run"][0], (FRI, SAT, SUN, MON, WED))

    def test_fixed_facts_alone_are_not_layout_problems(self):
        fixed = (
            tri.FixedSession(day(MON), "run", True),
            tri.FixedSession(day(TUE), "bike", True),
            tri.FixedSession(day(TUE), "swim", True),
            tri.FixedSession(day(TUE), "other", True),
        )
        spec = tri.WeekSpec(W, ("swim",), long_sports=(), fixed=fixed)
        self.assertEqual(tri.layout_problems(spec, tri.WeekLayout({}, {}, None)), [])

    def test_no_week_layout(self):
        spec = tri.WeekSpec(W, SPORTS3, quality={"swim": 2, "bike": 2, "run": 2}, brick=True)
        result = tri.week_layout_candidates(spec)
        self.assertIsNone(result.layout)
        self.assertTrue((result.reason or "").startswith("no_week_layout: no day fits the "))
        result = tri.week_layout_candidates(tri.WeekSpec(W, ("run",), rest_days=tuple(range(7))))
        self.assertEqual(
            result.reason,
            "no_week_layout: no day fits the long run with the rest days, allowed "
            "days, calendar sessions, 2 sessions a day, one hard session a day and the hard-day spacing",
        )
        result = tri.week_layout_candidates(tri.WeekSpec(W, ("run",), quality={"run": 3}, long_day={"run": TUE}))
        self.assertEqual(result.layout, None)
        result = tri.week_layout_candidates(tri.WeekSpec(W, SPORTS3, quality={"swim": 1}), max_nodes=1)
        self.assertEqual(result.reason, "no_week_layout: the search stopped after 1 placements")
        self.assertEqual(result.nodes, 1)

    def test_empty_week(self):
        result = tri.week_layout_candidates(tri.WeekSpec(W, ("run",), long_sports=()))
        self.assertEqual(result.layout, tri.WeekLayout({}, {}, None))

    def test_iter_layouts_all_valid_and_distinct(self):
        spec = tri.WeekSpec(W, ("bike", "run"), quality={"bike": 1, "run": 1}, brick=True)
        layouts = list(tri.iter_week_layouts(spec))
        self.assertTrue(layouts)
        self.assertEqual(layouts[0], tri.week_layout_candidates(spec).layout)
        for layout in layouts:
            self.assertEqual(tri.layout_problems(spec, layout), [])
        self.assertEqual(len({repr(x) for x in layouts}), len(layouts))

    def test_search_matches_brute_force(self):
        specs = [
            tri.WeekSpec(W, ("bike", "run"), quality={"bike": 1, "run": 1}),
            tri.WeekSpec(W, ("bike", "run"), quality={"run": 1}, brick=True),
            tri.WeekSpec(W, SPORTS3, quality={"swim": 1}, long_sports=("swim", "run", "bike")),
            tri.WeekSpec(W, ("run", "swim"), quality={"run": 2}, rest_days=(MON, FRI)),
            tri.WeekSpec(W, ("run",), quality={"run": 3}),
            tri.WeekSpec(W, ("bike", "run"), quality={"bike": 2}, brick=True, brick_day=TUE),
            tri.WeekSpec(
                W,
                ("bike", "run"),
                quality={"bike": 1, "run": 1},
                fixed=(tri.FixedSession(day(THU), "swim", True), tri.FixedSession(day(SAT), "run", False)),
            ),
            tri.WeekSpec(W, ("bike", "run"), quality={"bike": 1, "run": 1}, brick=True, long_pair=True),
            tri.WeekSpec(
                W,
                ("bike", "run"),
                quality={"bike": 1},
                brick=True,
                brick_day=WED,
                long_pair=True,
                long_day={"bike": SAT},
                fixed=(tri.FixedSession(day(SUN), "swim", False),),
            ),
        ]
        for spec in specs:
            with self.subTest(spec=spec):
                brute = brute_force_layouts(spec)
                found = list(tri.iter_week_layouts(spec, max_nodes=10**6))
                self.assertEqual({repr(x) for x in found}, {repr(x) for x in brute})

    def test_malformed_specs(self):
        bad = [
            dict(week_start=W + dt.timedelta(days=1)),
            dict(sports=()),
            dict(sports=("run", "run")),
            dict(sports=("row",)),
            dict(quality={"run": 4}),
            dict(quality={"bike": 1}),
            dict(long_sports=("bike",)),
            dict(long_day={"run": 7}),
            dict(long_day={"run": True}),
            dict(allowed_days={"run": (8,)}),
            dict(rest_days=(-1,)),
            dict(brick=True),
            dict(brick_day=9),
            dict(fixed=(tri.FixedSession(W, "rowing", True),)),
            dict(long_pair="yes"),
        ]
        for change in bad:
            args = dict(week_start=W, sports=("run",))
            args.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                tri.week_layout_candidates(tri.WeekSpec(**args))  # type: ignore[arg-type]

    def test_layout_problems_reports(self):
        spec = tri.WeekSpec(W, ("bike", "run"), quality={"run": 1}, rest_days=(TUE,), brick=True)
        bad = tri.WeekLayout({"bike": SAT, "run": SUN}, {"run": (TUE,)}, FRI)
        problems = tri.layout_problems(spec, bad)
        self.assertIn("tue: a session on a rest day", problems)
        self.assertIn("brick not on brick_day (or the long ride's day)", problems)
        self.assertIn("days 4 and 5: hard run or bike days adjacent", problems)
        spec = tri.WeekSpec(W, ("swim",), quality={"swim": 1})
        problems = tri.layout_problems(spec, tri.WeekLayout({"swim": MON}, {"swim": (TUE,)}, None))
        self.assertEqual(problems, ["days 0 and 1: hard swims adjacent"])
        problems = tri.layout_problems(spec, tri.WeekLayout({}, {}, None))
        self.assertEqual(problems, ["long sessions do not match long_sports", "swim: wrong number of quality sessions"])


class LongPair(unittest.TestCase):
    """long_pair (a triathlon's weekend): the long ride, with its brick, and the long run may be on adjacent days;
    nothing else is: D5 and the brick rule hold for every other hard session."""

    check = Layout.check

    def test_the_long_run_goes_on_sunday_after_the_long_ride(self):
        layout = self.check(tri.WeekSpec(W, ("bike", "run"), long_pair=True))
        self.assertEqual(dict(layout.long_days), {"bike": SAT, "run": SUN})
        # the default rest days (Monday and Friday), one quality session per sport and the brick with the long ride
        spec = tri.WeekSpec(
            W,
            SPORTS3,
            quality={"swim": 1, "bike": 1, "run": 1},
            long_sports=("bike", "run"),
            brick=True,
            rest_days=(MON, FRI),
            long_pair=True,
        )
        layout = self.check(spec)
        self.assertEqual((layout.long_days["bike"], layout.brick_day, layout.long_days["run"]), (SAT, SAT, SUN))
        self.assertEqual((layout.quality_days["bike"], layout.quality_days["run"]), ((TUE,), (THU,)))
        # without long_pair the long run moves into the week (the old Tuesday)
        layout = self.check(dataclasses.replace(spec, long_pair=False, quality={"swim": 1, "bike": 1}))
        self.assertEqual((layout.long_days["bike"], layout.long_days["run"]), (SAT, TUE))

    def test_only_the_two_long_sessions_pair(self):
        # a quality ride is never next to the long run
        layout = self.check(
            tri.WeekSpec(
                W, ("bike", "run"), quality={"bike": 2}, long_sports=("run",), long_day={"run": SUN}, long_pair=True
            )
        )
        self.assertNotIn(SAT, layout.quality_days["bike"])
        # a brick on a day of its own keeps the brick rule: no long run the day after it
        result = tri.week_layout_candidates(
            tri.WeekSpec(
                W,
                ("bike", "run"),
                long_sports=("run",),
                brick=True,
                brick_day=SAT,
                long_day={"run": SUN},
                long_pair=True,
            )
        )
        self.assertIsNone(result.layout)
        # a hard ride on the calendar is no long ride of the plan
        fixed = (tri.FixedSession(day(SAT), "bike", True),)
        result = tri.week_layout_candidates(
            tri.WeekSpec(W, ("run",), long_day={"run": SUN}, fixed=fixed, long_pair=True)
        )
        self.assertIsNone(result.layout)
        # the long swim is not part of the pair
        layout = self.check(tri.WeekSpec(W, ("swim", "run"), long_day={"swim": SAT, "run": SUN}, long_pair=True))
        self.assertEqual(dict(layout.long_days), {"swim": SAT, "run": SUN})  # water and land: D5 allows it anyway

    def test_layout_problems_knows_the_pair(self):
        pair = tri.WeekLayout({"bike": SAT, "run": SUN}, {}, SAT)
        spec = tri.WeekSpec(W, ("bike", "run"), brick=True, long_pair=True)
        self.assertEqual(tri.layout_problems(spec, pair), [])
        self.assertEqual(
            tri.layout_problems(dataclasses.replace(spec, long_pair=False), pair),
            ["days 5 and 6: hard run or bike days adjacent"],
        )
        # a hard calendar session on the long run's day breaks the pair
        spec = dataclasses.replace(spec, fixed=(tri.FixedSession(day(SUN), "swim", True),))
        self.assertIn("sun: more than one hard session", tri.layout_problems(spec, pair))
        self.assertIn("days 5 and 6: hard run or bike days adjacent", tri.layout_problems(spec, pair))

    def test_the_long_ride_takes_the_brick_day_when_nothing_else_fits(self):
        # 10x Hypothesis (test_search_finds_a_layout_exactly_when_one_exists, also 1.2.0's rc): a brick on a
        # brick_day of its own and the long ride's day searched. The search only tried the long ride elsewhere and
        # a brick of its own on Thursday (two sessions there); the one layout brute force finds has the long ride
        # itself on Thursday with the brick run after it
        spec = tri.WeekSpec(
            W,
            ("swim", "bike", "run"),
            quality={"run": 1},
            long_sports=("swim", "bike"),
            brick=True,
            brick_day=3,
            rest_days=(0, 1),
        )
        found = tri.week_layout_candidates(spec, max_nodes=10**6)
        self.assertEqual(found.layout is not None, bool(brute_force_layouts(spec)))
        assert found.layout is not None
        self.assertEqual((found.layout.long_days["bike"], found.layout.brick_day), (3, 3))
        self.assertEqual(tri.layout_problems(spec, found.layout), [])


class LayoutSpeed(unittest.TestCase):
    """The search is bounded (RULES layout max_nodes) and fast: every spec of 7 days x 3 sports with up to 2
    quality sessions each, a brick or none, and the long sessions, worst case 499 placements and under 50 ms.

    The placements are the exact, machine-independent measure (a real slowdown of the search shows there
    first); the wall clock takes each case's best of 3 runs, so a busy shared runner's one slow run does not
    count, and allows 5x under a tracer (coverage, a debugger), which slows every Python line alike."""

    WORST_NODES = 499  # the docs' worst case ("Week layout"): more means the search itself got slower
    BOUND_S = 0.050

    def test_worst_case_under_50_ms(self):
        traced = sys.gettrace() is not None or "coverage" in sys.modules
        bound = self.BOUND_S * (5 if traced else 1)
        worst, worst_nodes = 0.0, 0
        for qs in itertools.product(range(3), repeat=3):
            for brick in (False, True):
                spec = tri.WeekSpec(W, SPORTS3, quality=dict(zip(SPORTS3, qs)), brick=brick)
                best = math.inf
                for _ in range(3):
                    start = time.perf_counter()
                    result = tri.week_layout_candidates(spec)
                    best = min(best, time.perf_counter() - start)
                worst = max(worst, best)
                worst_nodes = max(worst_nodes, result.nodes)
                if result.layout is not None:
                    self.assertEqual(tri.layout_problems(spec, result.layout), [])
        self.assertLessEqual(worst_nodes, self.WORST_NODES)
        self.assertLess(worst_nodes, tri.RULES["triathlon"]["layout"]["max_nodes"])
        self.assertLess(worst, bound, f"worst case {worst:.4f} s (best of 3), traced={traced}")


if __name__ == "__main__":
    unittest.main()
