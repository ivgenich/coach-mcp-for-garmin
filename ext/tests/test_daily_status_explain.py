"""Tests for daily_status: the explain pack and its golden days."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import unittest

from test_daily_status_support import (
    DONE_EASY,
    EASY,
    FIXTURES,
    GOLDEN_DAYS,
    HARD,
    OK_TREND,
    build,
    golden_status,
    load,
    recovery,
    setUpModule as setUpModule,
    tearDownModule as tearDownModule,
)

import daily_status as ds
import status_common as sc

GOLDEN_FILE = os.path.join(FIXTURES, "explain_golden.json")


def golden_record(status):
    """The decision fields of an answer, and a hash of the answer without the explain pack and the later
    rules_checked, and of its text."""
    rest = {k: v for k, v in status.items() if k not in ("explain", "rules_checked")}
    digest = hashlib.sha256(sc.compact_json(rest).encode("utf-8")).hexdigest()
    text = hashlib.sha256(ds.render_text(status).encode("utf-8")).hexdigest()
    return {
        "level": status["level"],
        "level_reason": status["level_reason"],
        "recommendation": status["recommendation"],
        "flags": [f["id"] for f in status["flags"]],
        "in_range": status["in_range"],
        "missing": status["missing"],
        "answer_sha256": digest,
        "text_sha256": text,
    }


class ExplainGolden(unittest.TestCase):
    def test_decisions_as_before_the_explain_pack(self):
        with open(GOLDEN_FILE, encoding="utf-8") as fh:
            golden = json.load(fh)
        self.assertEqual(sorted(golden), sorted(GOLDEN_DAYS))
        for name in GOLDEN_DAYS:
            with self.subTest(day=name):
                self.assertEqual(golden_record(golden_status(name)), golden[name])

    def test_the_days_cover_every_flag_both_ways(self):
        fired, quiet = set(), set()
        for name in GOLDEN_DAYS:
            status = golden_status(name)
            fired.update(f["id"] for f in status["flags"])
            quiet.update(status["in_range"])
        self.assertEqual(fired, set(ds.FLAG_LEVELS))
        self.assertEqual(quiet, set(ds.FLAG_LEVELS))


def _set_path(recovery, load, path, value):
    section, key = path.split(".")
    (recovery if section == "recovery" else load)[key] = value


def _fired_after(status_inputs, path, value):
    rec, ld, today, trend, thresholds = (copy.deepcopy(x) for x in status_inputs)
    _set_path(rec, ld, path, value)
    flags, _ = ds.evaluate_rules(rec, ld, today, trend, thresholds)
    return {f["id"] for f in flags}


# Wellness words only: the explain sentences never name a condition.
DIAGNOSIS_RE = re.compile(
    r"(?i)\b(diagnos\w*|disease|illness|sick\w*|infection|overtrain\w*|injur\w*|disorder|syndrome|symptom\w*|"
    r"arrhythmia|insomnia|patholog\w*|medical)\b"
)
# Rule inputs for the explain tests: (recovery, load, today, hrv_trend), each changing the defaults of recovery()
# and load() at or near a rule's edge, with thresholds THRESHOLDS or moved ones.
EXPLAIN_CASES = [
    (recovery(), load(), [HARD], OK_TREND),
    (recovery(hrv=50), load(), [EASY], OK_TREND),
    (recovery(hrv=49, hrv_7d=60), load(), [EASY], OK_TREND),
    (recovery(rhr=53), load(), [EASY], OK_TREND),
    (recovery(rhr=60, rhr_7d=48), load(), [EASY], OK_TREND),
    (recovery(sleep_hours=5.99), load(), [EASY], OK_TREND),
    (recovery(sleep_hours=4.2, sleep_hours_prev=5.99), load(), [EASY], OK_TREND),
    (recovery(sleep_hours=5.5, sleep_hours_prev=None), load(), [EASY], OK_TREND),
    (recovery(readiness=39), load(), [EASY], OK_TREND),
    (recovery(readiness=1), load(), [EASY], OK_TREND),
    (recovery(), load(acwr=1.31), [EASY], OK_TREND),
    (recovery(), load(acwr=1.51, acwr_status=None), [EASY], OK_TREND),
    (recovery(), load(acwr=2.07, acwr_status=None), [EASY], OK_TREND),
    (recovery(), load(acwr=1.4, acwr_status="HIGH"), [EASY], OK_TREND),
    (recovery(recovery_hours=6.0), load(), [HARD], OK_TREND),
    (recovery(recovery_hours=30.4), load(), [HARD, DONE_EASY], OK_TREND),
    (recovery(hrv_7d=49), load(), [EASY], [(49, 50), (40, 50), (49, 50)]),
    (recovery(hrv_7d=30, hrv=29), load(), [EASY], [(30, 50), (40, 50), (49, 50)]),
    (
        recovery(hrv=30, hrv_7d=45, rhr=70, sleep_hours=3.0, sleep_hours_prev=2.5, readiness=5, recovery_hours=20.0),
        load(acwr=1.45, acwr_status="OPTIMAL"),
        [HARD],
        [(45, 50), (44, 50), (43, 50)],
    ),
]
MOVED = dict(
    ds.THRESHOLDS,
    hrv_drop_ms=7,
    rhr_rise_bpm=3,
    sleep_h=6.5,
    readiness=33,
    acwr_yellow=1.25,
    acwr_red=1.45,
    recovery_h=8,
)


def explain_of(rec, ld, today, trend, thresholds=ds.THRESHOLDS):
    in_range = []
    flags, _ = ds.evaluate_rules(rec, ld, list(today), trend, thresholds, in_range)
    in_range.sort(key=list(ds.FLAG_LEVELS).index)
    return flags, in_range, ds.explain_rules(rec, ld, trend, flags, thresholds)


class ExplainPack(unittest.TestCase):
    def all_cases(self):
        for thresholds in (ds.THRESHOLDS, MOVED):
            for rec, ld, today, trend in EXPLAIN_CASES:
                yield (rec, ld, list(today), trend, thresholds)

    def test_one_entry_per_fired_flag_only(self):
        seen_in_range = set()
        for case in self.all_cases():
            flags, in_range, explain = explain_of(*case)
            fired = [f["id"] for f in flags]
            seen_in_range.update(in_range)
            with self.subTest(fired=fired, thresholds=case[4] is MOVED):
                self.assertEqual([e["id"] for e in explain], [i for i in ds.FLAG_LEVELS if i in fired])
                self.assertFalse({e["id"] for e in explain} & set(in_range))
        self.assertEqual(seen_in_range, set(ds.FLAG_LEVELS))  # every rule was in range somewhere and got no entry

    def test_the_smallest_change_clears_and_one_step_less_does_not(self):
        cleared = set()
        for case in self.all_cases():
            for e in explain_of(*case)[2]:
                if e["to_clear"] is None:
                    continue
                change = e["to_clear"]
                step = ds.EXPLAIN_INPUTS[change["input"]][0]
                short = change["value"] - step if change["op"] == ">=" else change["value"] + step
                short = round(short, 2)
                with self.subTest(flag=e["id"], change=change, thresholds=case[4] is MOVED):
                    self.assertNotIn(e["id"], _fired_after(case, change["input"], change["value"]))
                    self.assertIn(e["id"], _fired_after(case, change["input"], short))
                    self.assertEqual(round(e["value"] + change["change"], 2), change["value"])
                    cleared.add(e["id"])
        self.assertEqual(cleared, set(ds.FLAG_LEVELS))

    def test_value_threshold_and_margin_are_the_rules_numbers(self):
        for case in self.all_cases():
            rec, ld, _, trend, t = case
            for e in explain_of(*case)[2]:
                with self.subTest(flag=e["id"], thresholds=t is MOVED):
                    if isinstance(e["value"], str):
                        self.assertEqual((e["threshold"], e["margin"], e["unit"]), (None, None, None))
                        continue
                    self.assertAlmostEqual(e["margin"], abs(e["value"] - e["threshold"]), places=6)
                    self.assertGreaterEqual(e["margin"], 0)
                    expected = {
                        "low_hrv": (rec["hrv"], rec["hrv_7d"] - t["hrv_drop_ms"]),
                        "hrv_low_trend": (rec["hrv_7d"], rec["hrv_range"]["balanced_low"]),
                        "high_rhr": (rec["rhr"], rec["rhr_7d"] + t["rhr_rise_bpm"]),
                        "short_sleep": (rec["sleep_hours"], t["sleep_h"]),
                        "sleep_debt": (rec["sleep_hours"], t["sleep_h"]),
                        "low_readiness": (rec["readiness"], t["readiness"]),
                        "load_spike": (ld["acwr"], t["acwr_red"]),
                        "load_rising": (ld["acwr"], t["acwr_yellow"]),
                        "recovery_incomplete": (rec["recovery_hours"], t["recovery_h"]),
                    }[e["id"]]
                    self.assertEqual((e["value"], e["threshold"]), expected)
                    for row in e.get("days", []):
                        self.assertLess(row["value"], row["threshold"])  # a fired rule: every day below
                        self.assertAlmostEqual(row["margin"], row["threshold"] - row["value"], places=6)
                    if e["id"] == "hrv_low_trend":
                        self.assertEqual([r["day"] for r in e["days"]], ["d0", "d-1", "d-2"])
                        self.assertEqual([(r["value"], r["threshold"]) for r in e["days"][1:]], trend[1:])
                    if e["id"] == "sleep_debt":
                        self.assertEqual([r["value"] for r in e["days"]], [rec["sleep_hours"], rec["sleep_hours_prev"]])

    def test_fired_entries_have_fixed_fields(self):
        for case in self.all_cases():
            for e in explain_of(*case)[2]:
                with self.subTest(flag=e["id"]):
                    base = ["id", "value", "threshold", "margin", "unit"] + (["days"] if "days" in e else [])
                    self.assertEqual(list(e), base + ["rule", "to_clear", "to_clear_none", "en"])
                    self.assertEqual((e["to_clear"] is None), (e["to_clear_none"] is not None))
                    self.assertIn(e["to_clear_none"], (None, ds.NO_CLEAR_GARMIN_STATUS))
                    self.assertTrue(e["en"].startswith(ds.flag_label(e["id"], case[4]).split(":")[0] + ": "))
                    self.assertNotRegex(e["en"], DIAGNOSIS_RE)
                    if e["to_clear"] is not None:
                        unit = e["unit"]
                        word = "or more" if e["to_clear"]["op"] == ">=" else "or less"
                        value = ds._fmt_threshold(e["to_clear"]["value"])
                        self.assertIn(f"{value} {unit} {word}" if unit else f"{value} {word}", e["en"])

    def test_garmin_status_has_no_smallest_change(self):
        _, _, explain = explain_of(recovery(), load(acwr=0.9, acwr_status="VERY_HIGH"), [EASY], OK_TREND)
        (spike,) = [e for e in explain if e["id"] == "load_spike"]
        self.assertEqual(
            {k: spike[k] for k in ("value", "threshold", "margin", "to_clear", "to_clear_none")},
            {
                "value": "VERY_HIGH",
                "threshold": None,
                "margin": None,
                "to_clear": None,
                "to_clear_none": "garmin_status",
            },
        )
        self.assertNotIn("load_rising", [e["id"] for e in explain])  # not checked on a spike day, as in in_range

    def test_example(self):
        _, _, explain = explain_of(recovery(hrv=48, hrv_7d=60), load(), [EASY], OK_TREND)
        self.assertEqual(
            explain[0],
            {
                "id": "low_hrv",
                "value": 48,
                "threshold": 50,
                "margin": 2,
                "unit": "ms",
                "rule": "recovery.hrv <= recovery.hrv_7d - 10",
                "to_clear": {"input": "recovery.hrv", "op": ">=", "value": 51, "change": 3},
                "to_clear_none": None,
                "en": "Low HRV: last night's HRV 48 ms is at or below 50 ms (7-day average 60 ms minus 10 ms). It "
                "would clear at 51 ms or more, with the other values as they are.",
            },
        )

    def test_flags_over_several_days_say_what_would_have_cleared_this_flag(self):
        # 1.4.0 review (L2): the past days are fixed, so the sentence is a counterfactual about this flag, not the
        # level; nothing says a past value "can change".
        cases = {
            "sleep_debt": (
                EXPLAIN_CASES[6],
                "Sleep debt: under 6 h of sleep two nights in a row (last night 4.2 h, "
                "the night before 5.99 h). With the night before as it was, this flag would have cleared with last "
                "night's sleep at 6 h or more.",
            ),
            "hrv_low_trend": (
                EXPLAIN_CASES[16],
                "Low HRV trend: Garmin's 7-day HRV average was below the low end of "
                "the balanced range on each of 3 days; today 49 ms against 50 ms. With the earlier days as they were, "
                "this flag would have cleared with today's average at 50 ms or more.",
            ),
        }
        for flag, (case, en) in cases.items():
            with self.subTest(flag=flag):
                (entry,) = [e for e in explain_of(*case)[2] if e["id"] == flag]
                self.assertEqual(entry["en"], en)
                self.assertNotIn("can change", entry["en"])

    def test_steps(self):
        self.assertEqual([ds.at_least(6, 0.01, strict=s) for s in (False, True)], [6.0, 6.01])
        self.assertEqual([ds.at_most(1.3, 0.01, strict=s) for s in (False, True)], [1.3, 1.29])
        self.assertEqual([ds.at_most(6, 0.1, strict=s) for s in (False, True)], [6.0, 5.9])
        self.assertEqual([ds.at_least(50, 1, strict=s) for s in (False, True)], [50, 51])
        self.assertEqual(ds.at_least(6.005, 0.01, strict=False), 6.01)
        self.assertEqual(ds.at_most(1.255, 0.01, strict=True), 1.25)

    def test_in_the_answer_after_in_range(self):
        out = build()
        keys = list(out)
        self.assertEqual(keys[keys.index("in_range") + 1], "explain")
        self.assertEqual((out["flags"], out["explain"]), ([], []))  # a green day: an empty list, never omitted
        self.assertNotIn("explain", build(probe=True))
        for name in GOLDEN_DAYS:
            status = golden_status(name)
            with self.subTest(day=name):
                ids = [e["id"] for e in status["explain"]]
                self.assertEqual(ids, [i for i in ds.FLAG_LEVELS if i in ids])
                self.assertEqual(set(ids), {f["id"] for f in status["flags"]})
