"""Tests for analyze_activity's rule for a ride run at another FTP than its power targets were made for."""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

import analyze_activity as aa
import analysis_trend
import daily_status as ds

import test_analyze_support as sup

EASY = ("warmup", "cooldown", "rest", "recovery")
FLAG = "targets_scaled_suspected"


def laps_and_steps(shares, targets=(140, 250, 310), kinds=("rest", "interval", "interval")):
    """One lap a share, its power that share of its target; the targets and step types repeat in turn."""
    laps, steps = [], []
    for i, share in enumerate(shares):
        middle = targets[i % len(targets)]
        laps.append({"n": i + 1, "power": share * middle})
        steps.append(
            {
                "type": kinds[i % len(kinds)],
                "_resolved": {"kind": "power", "low": middle - 5.0, "high": middle + 5.0},
            }
        )
    return laps, steps


class ScaledShare(unittest.TestCase):
    def share(self, shares, **over):
        return aa.scaled_share(*laps_and_steps(shares, **over), ftp=None)

    def test_every_lap_at_one_share(self):
        self.assertEqual(self.share([0.62] * 9), 62)
        self.assertEqual(self.share([1.25] * 9), 125)
        self.assertEqual(self.share([0.60, 0.66, 0.59, 0.62, 0.63, 0.61, 0.62, 0.50, 0.62]), 62)  # one lap apart

    def test_a_ride_that_met_its_targets_or_nearly(self):
        for share in (0.9, 0.91, 1.0, 1.09, 1.1):
            self.assertIsNone(self.share([share] * 12))

    def test_the_low_end_of_wide_ranges_is_in_range(self):
        """Ranges of zones are wide: 88% of every middle can be inside every range, and is then no other FTP."""
        laps, steps = laps_and_steps([0.88] * 9)
        for low, share in ((0.85, None), (0.89, 88)):
            for step in steps:
                middle = (step["_resolved"]["low"] + step["_resolved"]["high"]) / 2.0
                step["_resolved"].update(low=middle * low, high=middle * (2.0 - low))
            self.assertEqual(aa.scaled_share(laps, steps, None), share)

    def test_a_target_in_another_unit_does_not_count_and_keeps_its_verdict(self):
        laps, steps = laps_and_steps([0.62] * 9)
        for step in steps[:2]:
            step["_resolved"]["kind"] = "hr"
        self.assertIsNone(aa.scaled_share(laps, steps, None))
        laps, steps = laps_and_steps([0.7] * 8, targets=(100, 200), kinds=("interval",))
        laps = [{**lap, "seconds": 600, "hr": 150, "speed": 8.0, "meters": 5000} for lap in laps]
        laps += [{**laps[0], "n": n} for n in (9, 10)]
        steps += [{"type": "interval", "_resolved": {"kind": "hr", "low": 145.0, "high": 155.0}}] * 2
        reps, sets = aa.intervals(laps, steps, "bike", None, True, [])
        aa.reps.without_verdicts(reps, sets)
        self.assertEqual([r["band"] for r in reps], [None] * 8 + ["in_range"] * 2)

    def test_missed_hard_laps_are_still_missed(self):
        """The easy laps were met, so the targets fit the rider's FTP: the hard laps keep their verdict."""
        self.assertIsNone(self.share([1.0, 0.7, 0.7] * 4))
        self.assertIsNone(self.share([1.0, 0.8, 0.75] * 4))

    def test_too_few_laps_targets_too_alike_or_no_common_share(self):
        self.assertIsNone(self.share([0.62] * 7))
        self.assertIsNone(self.share([0.62] * 12, targets=(240, 250, 260)))
        self.assertIsNone(self.share([0.5, 0.65, 0.8] * 4))

    def test_laps_without_power_a_target_or_a_step_do_not_count(self):
        laps, steps = laps_and_steps([0.62] * 9)
        laps[0]["power"] = None
        self.assertEqual(aa.scaled_share(laps, steps, None), 62)
        steps[1] = None
        self.assertIsNone(aa.scaled_share(laps, steps, None))
        self.assertIsNone(aa.scaled_share([], [], None))


class WholeAnswer(unittest.TestCase):
    """The fixtures' Zwift ride, planned a day later and named as Zwift names it, with every lap's power scaled."""

    def analyse(self, factor, hard_only=False, sink=None):
        data = sup.fixture("ride_zwift_linked")
        entry = data["responses"]["query_garmin_graphql"]["data"]["workoutScheduleSummariesScalar"][0]
        entry.update(associatedActivityId=None, scheduleDate="2026-03-18")
        data["responses"]["get_activity"]["activityName"] = "Zwift - " + entry["workoutName"]
        base = [lap["averagePower"] for lap in data["responses"]["get_activity_splits"]["lapDTOs"]]
        for lap, power in zip(data["responses"]["get_activity_splits"]["lapDTOs"], base):
            if not hard_only or power > max(base) * 0.7:
                lap["averagePower"] = power * factor
        with mock.patch.object(ds, "_upstream", sup.upstream):
            inputs, fmt = asyncio.run(aa.build_inputs(sup.FakeClient(data), data["activity_id"], "detailed"))
        self.inputs = inputs
        return aa.analysis_from(inputs, fmt, sink)

    def test_a_scaled_ride_has_its_share_and_no_verdicts(self):
        out = self.analyse(0.62)
        self.assertTrue(out["workout"]["linked"])
        self.assertEqual(out["workout"]["planned_date"], "2026-03-18")
        self.assertAlmostEqual(out["workout"]["power_share_pct"], 60, delta=4)
        self.assertIn(FLAG, out["flags"])
        self.assertIsNone(out["reps"]["bands"])
        self.assertTrue(out["sets"])
        for row in out["sets"] + out["rep_list"]:
            self.assertIsNone(row["pct"])
            self.assertIsNotNone(row["target"])
        self.assertIn("reps.pct", {m["field"] for m in out["missing"]})
        self.assertIn("scaled_min_laps", out["thresholds_used"])

    def test_the_stored_analysis_has_no_verdicts_either(self):
        """get_metric_trend reads a set's % of target from the stored numbers: such a ride must not give one."""
        sink = {}
        self.analyse(0.62, sink=sink)
        extract = aa.extract_from(self.inputs, sink)
        self.assertTrue(all(row["pct"] is None for row in aa.derive(extract)["sets"]))
        self.assertEqual(aa.trend_numbers(extract)["sets"], [])
        self.assertEqual(analysis_trend.session_metrics(extract)["why"]["interval_compliance"], "targets_scaled")

    def test_the_ride_as_ridden_and_missed_hard_laps_keep_their_verdicts(self):
        for out in (self.analyse(1.0), self.analyse(0.62, hard_only=True)):
            self.assertNotIn(FLAG, out["flags"])
            self.assertNotIn("power_share_pct", out["workout"])
            self.assertTrue(all(row["pct"] for row in out["sets"]))
            self.assertIsNotNone(out["reps"]["bands"])


if __name__ == "__main__":
    unittest.main()
