"""Tests for daily_status: the workout classes (hard, long, easy) from steps, targets and names."""

from __future__ import annotations

import unittest

from test_daily_status_support import (
    ATHLETE,
    RTL_RUN,
    curated,
    entry,
    repeat,
    setUpModule as setUpModule,
    step,
    tearDownModule as tearDownModule,
)

import daily_status as ds


def classify(steps=(), name="Workout", sport="running", secs=None, meters=None, details=True, athlete=None):
    cur = curated(*steps, sport=sport) if details else None
    return ds.classify_workout(entry(name, sport, secs, meters), cur, athlete=athlete)


# --- workout classes ----------------------------------------------------------


class WorkoutClass(unittest.TestCase):
    def test_primary_zone_4_is_hard(self):
        w = classify([step("warmup"), step("interval", target="heart.rate.zone", zone=4)], secs=3000)
        self.assertEqual((w["class"], w["hard"], w["long"], w["structured"]), ("hard_or_long", True, False, True))
        self.assertIn("HR zone 4", w["reason"])
        self.assertEqual(classify([step("interval", target="heart.rate.zone", zone=3)], secs=3000)["class"], "easy")

    def test_secondary_zone_4_is_hard(self):
        w = classify(
            [step("interval", target="power.zone", zone=2, sec="heart.rate.zone", sec_zone=4)],
            sport="cycling",
            secs=3600,
        )
        self.assertTrue(w["hard"])
        self.assertIn("secondary HR zone 4", w["reason"])

    def test_power_and_pace_zones_count(self):
        self.assertTrue(classify([step("interval", target="power.zone", zone=5)], sport="cycling", secs=3600)["hard"])
        self.assertTrue(classify([step("other", target="pace.zone", zone=4)], secs=1800)["hard"])

    def test_recovery_and_rest_steps_never_count(self):
        steps = [
            step("recovery", target="heart.rate.zone", zone=5),
            step("rest", target="pace.zone", zone=4),
            repeat(4, step("recovery", target="pace.zone", low=3.6, high=3.8)),
        ]
        self.assertFalse(classify(steps, secs=1800, athlete=ATHLETE)["hard"])
        self.assertFalse(classify(steps, secs=1800)["hard"])

    def test_pace_range_against_threshold_speed(self):
        # Threshold 3.7 m/s: hard from a midpoint of 0.90 x 3.7 = 3.33 m/s.
        self.assertEqual(ds.THRESHOLDS["hard_pace_of_lt_speed"], 0.90)
        at = classify([step("interval", target="pace.zone", low=3.26, high=3.40)], secs=1800, athlete=ATHLETE)
        self.assertEqual((at["class"], at["hard"]), ("hard_or_long", True))
        self.assertIn("interval step pace range at 90% of threshold speed", at["reason"])
        below = classify([step("interval", target="speed.zone", low=3.2, high=3.4)], secs=1800, athlete=ATHLETE)
        self.assertFalse(below["hard"])
        self.assertIn("highest pace range at 89% of threshold speed", below["reason"])
        # The TrainingPeaks shape: one easy interval step with a pace range.
        easy = classify([step("interval", target="pace.zone", low=2.9, high=3.1)], secs=3000, athlete=ATHLETE)
        self.assertEqual(easy["class"], "easy")
        self.assertIn("81% of threshold speed", easy["reason"])

    def test_power_range_against_ftp(self):
        # FTP 240 W: hard from a midpoint of 0.91 x 240 = 218.4 W (rides).
        at = classify(
            [step("interval", target="power.between", low=210.0, high=226.8)],
            sport="cycling",
            secs=3600,
            athlete=ATHLETE,
        )
        self.assertTrue(at["hard"])
        self.assertIn("power range at 91% of FTP", at["reason"])
        below = classify(
            [step("interval", target="power.between", low=200, high=230)], sport="cycling", secs=3600, athlete=ATHLETE
        )
        self.assertFalse(below["hard"])
        # A range in % FTP is compared as it is, without fetching FTP.
        pct = [step("other", target="power.zone", low=90, high=95, unit="percent")]
        self.assertTrue(classify(pct, sport="cycling", secs=3600)["hard"])
        self.assertFalse(
            classify([step("other", target="power.zone", low=85, high=95, unit="percent")], sport="cycling", secs=3600)[
                "hard"
            ]
        )
        # Running power in watts: cycling FTP does not apply, the repeat rule decides.
        run_power = step("interval", target="power.zone", low=300, high=340)
        self.assertFalse(classify([run_power], secs=1800, athlete=ATHLETE)["hard"])
        repeated = classify([repeat(3, run_power)], secs=1800, athlete=ATHLETE)
        self.assertTrue(repeated["hard"])
        self.assertIn("inside a repeat (no threshold)", repeated["reason"])

    def test_hr_range_against_lthr(self):
        # LTHR 172: hard from a midpoint of 0.95 x 172 = 163.4 bpm.
        at = classify([step("interval", target="heart.rate.zone", low=160, high=166.8)], secs=1800, athlete=ATHLETE)
        self.assertTrue(at["hard"])
        self.assertIn("HR range at 95% of threshold HR", at["reason"])
        self.assertFalse(
            classify([step("interval", target="heart.rate.zone", low=150, high=160)], secs=1800, athlete=ATHLETE)[
                "hard"
            ]
        )
        secondary = classify(
            [step("interval", target="pace.zone", zone=2, sec="heart.rate.zone", sec_low=165, sec_high=175)],
            sport="cycling",
            secs=1800,
            athlete=ATHLETE,
        )
        self.assertIn("secondary HR range", secondary["reason"])

    def test_without_thresholds_only_repeated_intervals_count(self):
        pace = dict(target="pace.zone", low=3.6, high=3.8)
        self.assertFalse(classify([step("interval", **pace)], secs=1800)["hard"])
        self.assertFalse(classify([repeat(1, step("interval", **pace))], secs=1800)["hard"])
        w = classify([step("warmup"), repeat(2, step("interval", **pace), step("recovery"))], secs=1800)
        self.assertTrue(w["hard"])
        self.assertIn("interval step pace range inside a repeat (no threshold)", w["reason"])
        # Known threshold but not this one (only FTP known): same fallback.
        self.assertTrue(classify([repeat(2, step("interval", **pace))], secs=1800, athlete={"ftp_w": 240})["hard"])

    def test_swim_pace_always_uses_the_repeat_rule(self):
        swim = dict(target="pace.zone", low=1.2, high=1.4)
        self.assertFalse(
            classify([step("interval", "distance", 400.0, **swim)], sport="lap_swimming", secs=1800, athlete=ATHLETE)[
                "hard"
            ]
        )
        w = classify(
            [repeat(8, step("interval", "distance", 200.0, **swim))], sport="lap_swimming", secs=1800, athlete=ATHLETE
        )
        self.assertTrue(w["hard"])
        self.assertIn("(swim pace)", w["reason"])
        self.assertIn("hard work 1600 m", w["reason"])

    def test_more_target_types_carry_ranges_and_zones(self):
        # TrainingPeaks rides arrive as power.3s with watt ranges (FTP 240 W).
        for key in ("power.3s", "power.10s", "power.30s", "power.lap", "power.between", "power.zone"):
            with self.subTest(key=key):
                hard = classify(
                    [step("interval", target=key, low=225, high=245)], sport="cycling", secs=3600, athlete=ATHLETE
                )
                self.assertTrue(hard["hard"])
                self.assertIn("power range at 98% of FTP", hard["reason"])
                self.assertFalse(
                    classify(
                        [step("interval", target=key, low=150, high=170)], sport="cycling", secs=3600, athlete=ATHLETE
                    )["hard"]
                )
                self.assertEqual(
                    ds.thresholds_needed([("bike", curated(step("interval", target=key, low=1, high=2)))]), ["ftp_w"]
                )
                self.assertTrue(classify([step("interval", target=key, zone=4)], sport="cycling", secs=3600)["hard"])
        lap_hr = classify([step("interval", target="heart.rate.lap", low=165, high=175)], secs=1800, athlete=ATHLETE)
        self.assertIn("HR range at 99% of threshold HR", lap_hr["reason"])
        lap_speed = classify([step("interval", target="speed.lap", low=3.5, high=3.7)], secs=1800, athlete=ATHLETE)
        self.assertIn("pace range at 97% of threshold speed", lap_speed["reason"])
        # Cadence says nothing about intensity.
        self.assertFalse(
            classify(
                [repeat(4, step("interval", target="cadence.zone", low=170, high=180))], secs=1800, athlete=ATHLETE
            )["hard"]
        )

    def test_strides_do_not_make_a_run_hard(self):
        fast = dict(target="pace.zone", low=4.4, high=4.8)  # well above threshold speed
        self.assertEqual((ds.THRESHOLDS["hard_min_work_s"], ds.THRESHOLDS["hard_min_work_m"]), (300, 1000))
        strides = classify(
            [
                step("interval", value=1800.0, target="pace.zone", low=2.9, high=3.1),
                repeat(6, step("interval", value=20.0, **fast), step("rest", value=60.0)),
            ],
            secs=2400,
            athlete=ATHLETE,
        )
        self.assertEqual((strides["class"], strides["hard"]), ("easy", False))
        self.assertIn("but only 120 s of hard work (under 300 s and 1000 m)", strides["reason"])
        # Without a threshold the repeat rule qualifies the same strides: still too little work.
        self.assertFalse(classify([repeat(6, step("interval", value=20.0, **fast))], secs=2400)["hard"])
        cases = [
            ([repeat(5, step("interval", value=60.0, **fast))], True, "hard work 300 s"),
            ([repeat(4, step("interval", value=74.0, **fast))], False, "only 296 s"),
            ([repeat(10, step("interval", "distance", 100.0, **fast))], True, "hard work 1000 m"),
            ([repeat(4, step("interval", "distance", 200.0, **fast))], False, "only 800 m"),
            # Seconds and metres are counted apart: neither total reaches its minimum.
            (
                [step("interval", value=200.0, **fast), step("interval", "distance", 800.0, **fast)],
                False,
                "only 200 s + 800 m",
            ),
            (
                [step("interval", value=200.0, **fast), step("interval", "distance", 1000.0, **fast)],
                True,
                "hard work 200 s + 1000 m",
            ),
            # A lap-button step has no length: it counts as enough.
            ([step("interval", "lap.button", None, **fast)], True, "hard work an open-ended step"),
            ([step("interval", value=30.0, target="heart.rate.zone", zone=5)], False, "only 30 s"),
            ([step("interval", value=300.0, target="heart.rate.zone", zone=5)], True, "HR zone 5; hard work 300 s"),
        ]
        for steps, expected, words in cases:
            with self.subTest(words=words):
                w = classify(steps, secs=2400, athlete=ATHLETE)
                self.assertEqual(w["hard"], expected)
                self.assertIn(words, w["reason"])

    def test_duration_from_steps_only_when_every_step_is_timed(self):
        # A swim of distance repeats with timed rests: the rests are not the duration.
        swim_steps = [
            step("warmup", "distance", 300.0),
            repeat(8, step("interval", "distance", 50.0), step("rest", value=20.0)),
            step("cooldown", "distance", 200.0),
        ]
        swim = classify(swim_steps, sport="lap_swimming", meters=3600.0)
        self.assertEqual((swim["minutes"], swim["km"], swim["long"], swim["class"]), (None, 3.6, True, "hard_or_long"))
        self.assertIn("3.6 km", swim["reason"])
        short = classify(swim_steps, sport="lap_swimming", meters=2000.0)
        self.assertEqual((short["minutes"], short["long"]), (None, False))
        # A lap-button step has no length either.
        self.assertIsNone(classify([step("interval", value=3000.0), step("cooldown", "lap.button", None)])["minutes"])
        self.assertEqual(classify([step("warmup", value=600.0), step("interval", value=1200.0)])["minutes"], 30)
        # Garmin's own estimate still wins when it is there.
        self.assertEqual(classify(swim_steps, sport="lap_swimming", secs=2400, meters=2000.0)["minutes"], 40)
        # The text leaves the unknown duration out.
        text = ds._workout_txt(dict(short, name="Swim"), 6)
        self.assertEqual(text, "Swim (swim, 2 km, easy)")

    def test_thresholds_needed(self):
        def needed(sport, *steps):
            return ds.thresholds_needed([(sport, curated(*steps))])

        self.assertEqual(needed("run", step("interval", target="pace.zone", low=3, high=3.2)), ["lt_speed_mps"])
        self.assertEqual(needed("bike", step("interval", target="heart.rate.zone", low=140, high=150)), ["lt_hr"])
        self.assertEqual(needed("bike", step("interval", target="power.between", low=200, high=220)), ["ftp_w"])
        for sport, s in (
            ("bike", step("interval", target="power.zone", low=90, high=95, unit="percent")),
            ("swim", step("interval", target="pace.zone", low=1.2, high=1.4)),
            ("run", step("interval", target="power.zone", low=300, high=340)),
            ("run", step("interval", target="heart.rate.zone", zone=4)),
            ("run", step("warmup", target="pace.zone", low=2.5, high=2.7)),
        ):
            self.assertEqual(needed(sport, s), [], (sport, s))
        both = ds.thresholds_needed(
            [
                ("bike", curated(step("interval", target="power.between", low=200, high=220))),
                (
                    "run",
                    curated(
                        step("interval", target="heart.rate.zone", low=140, high=150),
                        step("interval", target="pace.zone", low=3, high=3.2),
                    ),
                ),
                ("run", None),
            ]
        )
        self.assertEqual(both, ["lt_speed_mps", "lt_hr", "ftp_w"])

    def test_explicit_range_on_other_steps_is_not_hard(self):
        steps = [
            step("warmup", target="pace.zone", low=2.4, high=2.6),
            step("recovery", target="pace.zone", low=2.2, high=2.4),
            step("interval", target="heart.rate.zone", low=120, high=140),
        ]
        self.assertFalse(classify(steps, secs=2400)["hard"])

    def test_warmup_and_cooldown_zone_5_ignored(self):
        steps = [
            step("warmup", target="heart.rate.zone", zone=5),
            step("interval", target="heart.rate.zone", zone=2),
            step("cooldown", target="pace.zone", zone=5),
        ]
        self.assertEqual(classify(steps, secs=2400)["class"], "easy")

    def test_long_by_minutes_per_sport(self):
        for sport, key, minutes in (
            ("running", "run", 75),
            ("cycling", "bike", 150),
            ("lap_swimming", "swim", 75),
            ("strength_training", "other", 90),
        ):
            with self.subTest(sport=sport):
                at = classify([step("interval")], sport=sport, secs=minutes * 60)
                self.assertEqual((at["sport"], at["long"], at["class"]), (key, True, "hard_or_long"))
                self.assertFalse(classify([step("interval")], sport=sport, secs=(minutes - 1) * 60)["long"])

    def test_long_by_km_per_sport(self):
        for sport, km in (("running", 15), ("road_biking", 70), ("open_water_swimming", 3.5)):
            with self.subTest(sport=sport):
                self.assertTrue(classify([step("interval")], sport=sport, secs=600, meters=km * 1000)["long"])
                self.assertFalse(classify([step("interval")], sport=sport, secs=600, meters=km * 1000 - 100)["long"])
        # No distance threshold for other sports.
        self.assertFalse(classify([step("interval")], sport="hiking", secs=600, meters=100000)["long"])

    def test_estimate_from_steps_multiplies_repeats(self):
        steps = [
            step("warmup", value=600.0),
            repeat(10, step("interval", value=240.0), step("recovery", value=120.0)),
            step("cooldown", value=600.0),
        ]
        w = classify(steps)
        self.assertEqual(w["minutes"], 80)
        self.assertTrue(w["long"])
        nested = classify([repeat(2, repeat(3, step("interval", value=300.0)))])
        self.assertEqual(nested["minutes"], 30)
        dist = classify([repeat(4, step("interval", "distance", 4000.0))])
        self.assertEqual((dist["km"], dist["long"]), (16.0, True))

    def test_schedule_estimate_wins(self):
        w = ds.classify_workout(
            entry(secs=1200, meters=3000.0), curated(step("interval", value=9000.0), secs=7000, meters=20000.0)
        )
        self.assertEqual((w["minutes"], w["km"], w["long"]), (20, 3.0, False))

    def test_unstructured_uses_name_keywords(self):
        hard_names = [
            "Tempo run",
            "VO2max 5x3",
            "Race day",
            "Brick bike + run",
            "Hard hills",
            "threshold 3x10",
            "Intervals 6x400",
        ]
        for name in hard_names:
            with self.subTest(name=name):
                w = classify(name=name, secs=1800)
                self.assertEqual((w["structured"], w["hard"]), (False, True))
        # Keywords are English only: a name in another language is not hard by name.
        for name in ["Easy spin", "Traceability", RTL_RUN + " 6x1000"]:
            with self.subTest(name=name):
                self.assertFalse(classify(name=name, secs=1800)["hard"])
        self.assertTrue(classify(name="Long ride", sport="cycling", secs=4 * 3600)["long"])

    def test_negated_and_race_side_names_are_not_hard(self):
        for name in [
            "Post-race recovery jog",
            "Easy run, not hard",
            "Pre-race shakeout",
            "Tempo-free easy",
            "Race-day shakeout",
            "No hard efforts",
            "Postrace jog",
            "Interval-free spin",
        ]:
            with self.subTest(name=name):
                w = classify(name=name, secs=1800)
                self.assertEqual((w["hard"], w["class"]), (False, "easy"))
        # Only the negated phrase drops out: every other keyword still counts, and "recovery" or "easy" alone
        # never makes a name easy.
        for name in [
            "Intervals with recovery jogs",
            "Easy warm-up, then tempo",
            "Shakeout + 4x tempo strides",
            "Pre-race intervals",
            "Race pace 3x2k",
            "Not hard? 5x1k threshold",
        ]:
            with self.subTest(name=name):
                self.assertTrue(classify(name=name, secs=1800)["hard"])

    def test_without_details_structured_is_null(self):
        w = classify(name="Intervals 6x1000", secs=3600, details=False)
        self.assertIsNone(w["structured"])
        self.assertTrue(w["hard"])
        self.assertTrue(w["reason"].startswith("workout details unavailable"))

    def test_a_link_of_zero_or_empty_is_no_link(self):
        for link in (0, "0", "", None):
            with self.subTest(link=link):
                w = ds.classify_workout(entry(secs=1800, associatedActivityId=link), curated(step("interval")))
                self.assertFalse(w["completed"])

    def test_completed_and_key_order(self):
        w = ds.classify_workout(entry(secs=1800, associatedActivityId=5), curated(step("interval")))
        self.assertTrue(w["completed"])
        self.assertEqual(
            list(w), ["name", "sport", "km", "minutes", "class", "hard", "long", "structured", "reason", "completed"]
        )


class ValuelessTargets(unittest.TestCase):
    def test_swim_pace_target_without_values_is_unknown_intensity(self):
        leaves = [(step("warmup", target="pace.zone"), 1), (step("interval", target="pace.zone"), 4)]
        self.assertEqual(ds.hard_from_steps(leaves, "swim"), (False, "intensity unknown: targets without values"))

    def test_class_unchanged_and_plain_steps_keep_the_old_reason(self):
        old = f"no step at zone {ds._HARD_ZONE}+ or at threshold intensity"
        self.assertEqual(ds.hard_from_steps([(step("interval"), 4)], "swim"), (False, old))
        self.assertEqual(ds.hard_from_steps([(step("interval", target="pace.zone", zone=2), 4)], "swim"), (False, old))
        # A rule that fires still decides: a zone 4 step next to a valueless one.
        hard, reason = ds.hard_from_steps(
            [(step("interval", target="pace.zone"), 1), (step("interval", target="heart.rate.zone", zone=4), 1)], "run"
        )
        self.assertTrue(hard)
        self.assertIn("HR zone 4", reason)
        cls = ds.classify_workout(
            {"workoutName": "Swim", "workoutType": "swimming"},
            {"segments": [{"steps": [step("interval", "distance", 100.0, target="pace.zone")]}]},
        )
        self.assertEqual((cls["class"], cls["hard"]), ("easy", False))
        self.assertIn("intensity unknown: targets without values", cls["reason"])


class MainHardPart(unittest.TestCase):
    """The reason names the part with the most hard work, not a short step that comes first."""

    def ride(self, *steps):
        return classify(steps, sport="cycling", secs=3600, athlete={"ftp_w": 200.0})

    def test_a_short_build_step_does_not_hide_the_main_set(self):
        def power(seconds, watts):
            return step("interval", value=seconds, target="power.zone", low=watts - 5, high=watts + 5)

        w = self.ride(power(60.0, 200), power(60.0, 220), repeat(3, power(600.0, 250), power(60.0, 300)))
        self.assertTrue(w["hard"])
        self.assertEqual(w["reason"], "interval step power range at 125% of FTP (1800 s); hard work 2100 s")

    def test_seconds_and_meters_are_weighed_by_the_minimums(self):
        zone = {"target": "heart.rate.zone"}
        steps = [step("interval", value=300.0, zone=4, **zone), step("interval", "distance", 3000.0, zone=5, **zone)]
        self.assertIn("HR zone 5 (3000 m); hard work 300 s + 3000 m", classify(steps, secs=3600)["reason"])


class RestsCountedAsMeters(unittest.TestCase):
    """TrainingPeaks swims whose estimate adds the rests' seconds to the meters."""

    def swim(self, meters, sport="swimming", details=True):
        steps = [
            step("warmup", "distance", 400.0),
            repeat(24, step("interval", "distance", 100.0), step("rest", value=30.0)),
            step("cooldown", "lap.button", None),
        ]
        return classify(steps, sport=sport, meters=meters, details=details)

    def test_the_steps_distance_is_used_and_said(self):
        w = self.swim(3520.0)  # 2800 m + 720 s
        self.assertEqual((w["km"], w["long"], w["class"]), (2.8, False, "easy"))
        self.assertIn("Garmin's 3.5 km counts the rests' seconds as meters; the steps add up to 2.8 km", w["reason"])

    def test_any_other_difference_keeps_garmins_estimate(self):
        for w in (self.swim(3600.0), self.swim(3520.0, details=False)):
            self.assertEqual(w["long"], True)
            self.assertNotIn("rests' seconds", w["reason"])
        self.assertEqual(self.swim(2800.0)["km"], 2.8)
        self.assertNotIn("rests' seconds", self.swim(2800.0)["reason"])
        self.assertEqual(self.swim(3520.0, sport="running")["km"], 3.5)
