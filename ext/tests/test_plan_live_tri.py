"""The owner's live test of the 1.2.0 release candidate: triathlon plans that carried no quality in a sport or did
not build up. Standard library only; the athletes are fictional (sample_snapshot), shaped like the findings."""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_bike as pb
import plan_engine as pe
import plan_multi as pm
import plan_swim
import plan_tools as pt

D = dt.date
TODAY = D(2027, 11, 24)
RUN_KM = [40, 42, 38, 44, 40, 43, 41, 42]
BIKE_H = [4, 4.5, 4, 5, 4, 4.5, 4, 4.5]


def _tri(preset, race, snap, **kw):
    return pe.plan_answer(
        pe.build_plan(
            pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset, **kw),
            snap,
            what_if_runs=False,
        )
    )


def _sessions(plan, sport, roles):
    return [
        s for w in plan["weeks"] for s in w["sessions"] if (s.get("sport") or "run") == sport and s["role"] in roles
    ]


class SwimThresholdAtTheHeldStart(unittest.TestCase):
    """B1: a triathlete swimming 4420 m a week, slowly (3:20/100 m), so every preset's swim share is under the
    start and the swim targets 4400 m (the start in whole 100 m): 18% of 4400 m is 792 m, under the 8 x 100 m
    threshold set, so no tri plan had a threshold swim and the run never gave the swim a turn."""

    SNAP = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, [4420] * 8, swim_pace_s=200.0)

    def test_every_preset_swims_threshold_sets(self):
        for preset, race in (("sprint", D(2028, 3, 12)), ("olympic", D(2028, 5, 14)), ("70.3", D(2028, 6, 4))):
            with self.subTest(preset=preset):
                plan = _tri(preset, race, self.SNAP)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                hard = _sessions(plan, "swim", plan_swim.QUALITY_SWIMS)
                self.assertTrue(hard, "no threshold or interval swim in the whole plan")
                # the quality run and swim still take turns: the run keeps quality in the other build weeks
                self.assertTrue(_sessions(plan, "run", pe.QUALITY_ROLES))

    def test_the_set_takes_fewer_reps_when_the_dose_cap_holds_under_eight(self):
        setup = plan_swim.SwimSetup(25.0, 1.0, "input", None)
        steps = plan_swim.quality_steps("threshold", 2400.0, 792.0, setup, pe.RULES)
        self.assertIsNotNone(steps)
        rep = next(st for st in steps if st.kind == "repeat")
        self.assertEqual((rep.times, rep.children[0].value), (7, 100.0))
        self.assertIsNone(plan_swim.quality_steps("threshold", 2400.0, 590.0, setup, pe.RULES))  # under 6 x 100
        full = next(
            st for st in plan_swim.quality_steps("threshold", 3000.0, 1200.0, setup, pe.RULES) if st.kind == "repeat"
        )
        self.assertEqual(full.times, 12)  # a cap that holds 8 or more keeps the most reps it holds


class ShortTriathlonLongRideLeavesRoom(unittest.TestCase):
    """B2: a triathlete riding about 4 h a week whose longest recent ride was 3.5 h: the long ride's floor (the
    longest recent ride) took most of the sprint's and olympic's ride time, so the plan rode that one ride
    every normal week and no quality ride at all (quality_too_small every week)."""

    SNAP = dataclasses.replace(
        pm.sample_snapshot(TODAY, RUN_KM, [4.0] * 8, [3600] * 8), longest_ride_8w_s=pe.Seconds(3.5 * 3600)
    )

    def test_sprint_and_olympic_ride_quality_beside_a_long_ride_the_leg_needs(self):
        for preset, race in (("sprint", D(2028, 3, 12)), ("olympic", D(2028, 5, 14))):
            with self.subTest(preset=preset):
                plan = _tri(preset, race, self.SNAP)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                build = [w for w in plan["weeks"] if w["kind"] == "normal" and w["phase"] in ("build", "peak")]
                with_q = [w for w in build if _sessions({"weeks": [w]}, "bike", pb.QUALITY_ROLES)]
                self.assertGreaterEqual(len(with_q), len(build) - 1, [w["start"] for w in build])
                cut = next(x for x in plan["warnings"] if x["id"] == "long_ride_shortened")
                self.assertIn("under your longest ride of the last 8 weeks (210 min)", cut["detail"])
                longs = [s["minutes"] for s in _sessions(plan, "bike", ("long",))]
                self.assertLess(max(longs), 210)

    def test_a_long_race_builds_to_the_longest_recent_ride(self):
        # the 70.3's leg cap (twice its 90 km leg) never cuts the floor; the week's quality ride may while the
        # weekly ride time ramps up (B4), so the long ride builds to the longest recent ride and keeps it
        plan = _tri("70.3", D(2028, 6, 4), self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        longs = [
            w["sports"]["bike"]["long"]
            for w in plan["weeks"]
            if w["kind"] == "normal" and (w.get("sports") or {}).get("bike") and w["sports"]["bike"]["long"]
        ]
        self.assertEqual(longs[1:], sorted(longs[1:]), longs)
        self.assertEqual(longs[-2:], [210, 210], longs)
        cut = next(x for x in plan["warnings"] if x["id"] == "long_ride_shortened")
        self.assertNotIn("bike leg", cut["detail"])


class GivenQualityIsSaid(unittest.TestCase):
    """B3: bike_quality given was not recorded in quality_given, and a count given that the sport's size rules
    turned into easy rides or technique swims week after week was said only week by week, never as the count the
    athlete asked for (the plan was feasible, its invariants ok)."""

    def _plan(self, swim_m, bike_h, swim_quality, bike_quality):
        snap = pm.sample_snapshot(TODAY, RUN_KM, [bike_h] * 8, [swim_m] * 8, swim_pace_s=200.0)
        inputs = pt.plan_inputs(
            TODAY,
            "2028-03-12",
            sport="tri",
            tri_preset="sprint",
            swim_quality=swim_quality,
            bike_quality=bike_quality,
            swim_days="tue,wed,thu,sat,sun",
        )
        return inputs, pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))

    def test_bike_quality_given_is_recorded(self):
        inputs = pt.plan_inputs(TODAY, "2028-03-12", sport="tri", tri_preset="sprint", bike_quality=1)
        self.assertEqual(inputs.quality_given, ("bike",))
        self.assertEqual(pt.plan_inputs(TODAY, "2028-03-12", sport="tri", tri_preset="sprint").quality_given, ())
        pe.check_inputs(inputs)
        with self.assertRaisesRegex(pe.PlanError, "quality_given is for a plan of several sports"):
            pe.check_inputs(dataclasses.replace(inputs, bike_quality=None))

    def test_a_count_the_size_rules_do_not_keep_is_said(self):
        for sport, args in (("bike", (4420, 1.5, "", 2)), ("swim", (1800, 4.0, "1", None))):
            with self.subTest(sport=sport):
                inputs, plan = self._plan(*args)
                self.assertIn(sport, inputs.quality_given)
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                said = [x for x in plan["warnings"] if x["id"] == "quality_not_kept"]
                self.assertEqual(len(said), 1, said)
                self.assertTrue(said[0]["detail"].startswith(f"{pm.QUALITY_FIELDS[sport]} "), said[0]["detail"])
                self.assertTrue(said[0]["dates"])

    def test_a_count_kept_says_nothing(self):
        _inputs, plan = self._plan(4420, 4.0, "1", 1)
        self.assertFalse(
            [x for x in plan["warnings"] if x["id"] == "quality_not_kept" and x["detail"].startswith("bike_quality")]
        )


class TriathlonBuildsUp(unittest.TestCase):
    """B4: a triathlete under the preset's peak hours reached each sport's peak within the first weeks (growth
    10% a week) and then held identical base, build and peak weeks for months, the same threshold run every week,
    and a full's longest swim far short of its 3.8 km leg with no word."""

    SNAP = pm.sample_snapshot(
        TODAY, [30, 32, 29, 31, 30, 32, 31, 30], [3.0, 3.5, 3.0, 3.2, 3.0, 3.4, 3.1, 3.2], [4000] * 8, swim_pace_s=120.0
    )

    def _targets(self, plan, sport):
        return [
            (w["phase"], w["target_km"] if sport == "run" else w["sports"][sport]["target"])
            for w in plan["weeks"]
            if w["kind"] == "normal"
        ]

    def test_each_sport_ramps_from_the_start_to_the_peak(self):
        plan = _tri("70.3", D(2028, 6, 4), self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        for sport in ("run", "bike", "swim"):
            with self.subTest(sport=sport):
                targets = self._targets(plan, sport)
                values = [t for _p, t in targets]
                self.assertEqual(values, sorted(values), targets)
                base = [t for p, t in targets if p == "base"]
                build = [t for p, t in targets if p == "build"]
                peak = [t for p, t in targets if p == "peak"]
                # the build spreads over the phases: the last base week is under the build's last, the peak above
                self.assertLess(base[-1], build[-1], targets)
                self.assertLess(build[0], peak[0], targets)
                self.assertLess(values[5], values[-1], targets)

    def test_one_quality_run_a_week_rotates_its_kinds(self):
        plan = _tri("70.3", D(2028, 6, 4), self.SNAP)
        kinds = [
            s["role"]
            for w in plan["weeks"]
            if w["kind"] == "normal" and w["phase"] in ("build", "peak")
            for s in w["sessions"]
            if (s.get("sport") or "run") == "run" and s["role"] in pe.QUALITY_ROLES
        ]
        self.assertEqual({"threshold", "intervals"}, set(kinds), kinds)

    def test_a_full_with_a_short_longest_swim_says_so(self):
        plan = _tri("full", D(2028, 7, 2), self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = [x["detail"] for x in plan["warnings"] if x["id"] == "long_short_of_race"]
        self.assertTrue(any(d.startswith("the plan's longest swim session") and "(3800 m)" in d for d in said), said)
        self.assertFalse(
            [
                x
                for x in _tri("70.3", D(2028, 6, 4), self.SNAP)["warnings"]
                if x["id"] == "long_short_of_race" and "swim" in x["detail"]
            ]
        )

    def test_a_preset_under_the_recent_weeks_says_why_it_holds(self):
        big = pm.sample_snapshot(TODAY, [50] * 8, [6.0] * 8, [5000] * 8, swim_pace_s=120.0)
        plan = _tri("sprint", D(2028, 3, 12), big)
        capped = [x["detail"] for x in plan["warnings"] if x["id"] == "peak_capped"]
        self.assertTrue(capped)
        self.assertTrue(all("a peak week no bigger than your recent weeks" in d for d in capped), capped)
        self.assertFalse(
            [
                x
                for x in _tri("70.3", D(2028, 6, 4), self.SNAP)["warnings"]
                if x["id"] == "peak_capped" and "no bigger than your recent weeks" in x["detail"]
            ]
        )


if __name__ == "__main__":
    unittest.main()
