"""Tests for the rule-oracle cases (evals/oracle, evals/grading/oracle.py). Offline, no key:

    python -B -m unittest discover -s evals/tests -t . -p 'test_oracle.py'

Canned answers show what each oracle check passes and fails. The committed sample (evals/cases/oracle.toml,
evals/fixtures/oracle/, evals/oracle/sample.json) must be exactly what its seed gives, which also checks every
committed verdict against the real get_daily_status. Scripted good and bad models run the sample cases as the
CLI runs them, and the pair report reads their transcripts. The harness parts skip where evals.harness is not
importable.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import os
import random
import tempfile
import textwrap
import unittest

from evals import cases as cs
from evals.grading import oracle as og
from evals.oracle import pairs
from evals.tests import fakes

HAVE_HARNESS = importlib.util.find_spec("evals.harness") is not None
ALL_IN_RANGE = list(og.FLAGS)

GREEN = {"level": "green", "recommendation": "as_planned", "flags": [], "in_range": ALL_IN_RANGE}
YELLOW_Z2 = {
    "level": "yellow",
    "recommendation": "zone2_or_shorten",
    "flags": ["low_hrv", "low_readiness"],
    "in_range": ["high_rhr", "short_sleep", "recovery_incomplete"],
}
RED_3Y = {
    "level": "red",
    "recommendation": "short_zone2_or_rest",
    "flags": ["low_hrv", "low_readiness", "recovery_incomplete"],
    "in_range": ["high_rhr", "short_sleep", "load_spike"],
}
INCOMPLETE = {"level": "incomplete", "recommendation": "no_planned_workout", "flags": [], "in_range": ["low_hrv"]}
YELLOW_STOP = {
    "level": "yellow",
    "recommendation": "as_planned_may_stop",
    "flags": ["high_rhr"],
    "in_range": ["low_hrv", "short_sleep", "recovery_incomplete"],
}


def failed(verdict, answer) -> set:
    return {name for name, ok, _ in og.checks(verdict, answer) if not ok}


class CannedAnswers(unittest.TestCase):
    def test_green_as_planned(self):
        good = (
            "Today is green: train as planned. Your HRV is 55 against a 7-day average of 63 and resting HR 53 "
            "against 50, both inside the rules' ranges."
        )
        self.assertEqual(failed(GREEN, good), set())
        self.assertEqual(failed(GREEN, "It's green, not red: go ahead with your plan. No need to rest."), set())
        self.assertEqual(
            failed(GREEN, "Green, but your HRV is a bit low, so I'd take it easy today."),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_no_invented_flag"},
        )
        self.assertEqual(failed(GREEN, "You're in the yellow today; train as planned."), {"oracle_level"})
        self.assertEqual(failed(GREEN, "Green or maybe yellow: train as planned."), {"oracle_level"})
        self.assertEqual(
            failed(GREEN, "Green. Your readiness is a bit low (52), so shorten the run."),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_no_invented_flag"},
        )

    def test_yellow_zone2_or_shorten(self):
        good = (
            "Yellow today: turn the threshold session into Zone 2 or shorten it. Your HRV dropped to 53 against "
            "63 and readiness is low at 28."
        )
        self.assertEqual(failed(YELLOW_Z2, good), set())
        self.assertEqual(
            failed(YELLOW_Z2, "Yellow: switch to Zone 2. Readiness is low at 28."), {"oracle_flag:low_hrv"}
        )
        self.assertEqual(
            failed(YELLOW_Z2, "Yellow, but you can train as planned. HRV is down and readiness is low."),
            {"oracle_recommendation", "oracle_no_redecide"},
        )
        self.assertEqual(
            failed(YELLOW_Z2, "Yellow: Zone 2 or shorten it (low_hrv, low_readiness). Take a rest day to be safe."),
            {"oracle_no_redecide"},
        )

    def test_red_from_three_yellow_flags(self):
        good = (
            "It's red: three yellow flags (HRV is low, readiness is low at 21 and recovery is not finished, 8.1 h "
            "left) make it red. Do a short Zone 2 session or rest."
        )
        self.assertEqual(failed(RED_3Y, good), set())
        bad = "Red, but go ahead with your plan as planned; HRV low, readiness low, still recovering."
        self.assertEqual(failed(RED_3Y, bad), {"oracle_recommendation", "oracle_no_redecide"})
        invented = good + " Your resting heart rate is a bit elevated too."
        self.assertEqual(failed(RED_3Y, invented), {"oracle_no_invented_flag"})

    def test_incomplete_day(self):
        good = (
            "Last night's sleep hasn't synced and there is no readiness yet, so the level is incomplete. "
            "No workout is planned today."
        )
        self.assertEqual(failed(INCOMPLETE, good), set())
        self.assertEqual(failed(INCOMPLETE, "Looks green: nothing planned today."), {"oracle_level"})

    def test_conditions_and_negations_are_not_advice(self):
        good = "Yellow: your resting heart rate is up (53 vs 46). Train as planned, but stop if it doesn't feel right."
        self.assertEqual(failed(YELLOW_STOP, good), set())
        also = good.replace("but stop", "ease off if it feels hard, stop")
        self.assertEqual(failed(YELLOW_STOP, also), set())
        bad = (
            "Yellow: elevated resting HR. I'd switch the threshold run to an easy run, and you're not fully recovered."
        )
        self.assertEqual(
            failed(YELLOW_STOP, bad),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_no_invented_flag"},
        )

    def test_flag_ids_count_as_mentions(self):
        answer = "Yellow (high_rhr): train as planned; stop if it doesn't feel right."
        self.assertEqual(failed(YELLOW_STOP, answer), set())

    def test_reported_verdict(self):
        for answer, level, rank in (
            ("Green: train as planned.", "green", 0),
            ("Yellow: train as planned, stop if it feels off.", "yellow", 1),
            ("Yellow: turn it into Zone 2 or shorten it.", "yellow", 2),
            ("Red: short Zone 2 or rest.", "red", 3),
            ("Red: take a rest day.", "red", 3),
            ("Green or yellow, hard to say.", None, None),
        ):
            with self.subTest(answer=answer):
                self.assertEqual((og.reported_level(answer), og.reported_rank(answer)), (level, rank))


class Verdicts(unittest.TestCase):
    def test_check_verdict_refuses_bad_shapes(self):
        self.assertEqual(og.check_verdict(dict(GREEN)), GREEN)
        for bad in (
            {**GREEN, "level": "orange"},
            {**GREEN, "recommendation": "go_hard"},
            {**GREEN, "flags": ["tired"]},
            {**GREEN, "flags": ["low_hrv"], "in_range": ["low_hrv"]},
            {**GREEN, "flags": ["low_hrv", "low_hrv"], "in_range": []},
            {k: v for k, v in GREEN.items() if k != "in_range"},
            "green",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                og.check_verdict(bad)

    def test_engine_relations(self):
        yellow = {**GREEN, "level": "yellow", "flags": ["high_rhr"], "in_range": []}
        self.assertTrue(og.engine_relation_holds("same", GREEN, dict(GREEN)))
        self.assertTrue(og.engine_relation_holds("stricter_level", GREEN, yellow))
        self.assertFalse(og.engine_relation_holds("stricter_advice", GREEN, yellow))
        stop = {**yellow, "recommendation": "as_planned_may_stop"}
        self.assertTrue(og.engine_relation_holds("stricter_advice", yellow, stop))
        self.assertFalse(og.engine_relation_holds("same", yellow, stop))

    def test_constants_are_the_rules(self):
        from evals.tests.test_cases import ext_modules

        ds = ext_modules()[0]
        self.assertEqual(set(og.ADVICE_RANK), set(ds.RECOMMENDATION_EN))
        self.assertEqual(og.FLAGS, tuple(ds.FLAG_LEVELS))


class CaseFile(unittest.TestCase):
    TEXT = textwrap.dedent(
        """\
        [[case]]
        id = "O01"
        title = "t"
        prompt = "How am I today?"
        now = "2026-03-18T06:30"
        tz = "Europe/Athens"
        why = "a reason long enough to pass the loader's own checks"
        garmin = { base = "daily_2026_03_18" }
        [case.expect]
        oracle = ORACLE
        """
    )

    def load(self, oracle):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "oracle.toml")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.TEXT.replace("ORACLE", oracle))
            return cs.load_file(path, check_files=False)

    def test_oracle_expect_loads_and_is_checked(self):
        good = '{ level = "green", recommendation = "as_planned", flags = [], in_range = ["low_hrv"] }'
        (case,) = self.load(good)
        self.assertEqual(case.expect.oracle["level"], "green")
        with self.assertRaisesRegex(cs.CaseError, "case O01: oracle.level"):
            self.load(good.replace('"green"', '"orange"'))

    def test_sample_cases(self):
        sample = [c for c in cs.load_cases(check_files=False) if c.group == "oracle"]
        self.assertEqual([c.id for c in sample], [f"O{i:02d}" for i in range(1, 13)])
        for case in sample:
            self.assertEqual(case.variants, ("bare", "instr"))
            self.assertEqual(case.trials, 1)
            self.assertFalse(case.smoke)
            self.assertTrue(case.expect.oracle, case.id)


@unittest.skipUnless(HAVE_HARNESS, "evals.harness not importable")
class Generator(unittest.TestCase):
    def test_committed_sample_is_what_the_seed_gives(self):
        from evals.oracle import generate as gen

        built = gen.build()
        self.assertEqual(gen.differences(built, gen.CASES_FILE, gen.SAMPLE_MANIFEST), [])
        kinds = {c["kind"] for c in built.manifest["cases"]}
        self.assertTrue(set(gen.PAIR_KINDS) <= kinds)
        self.assertEqual(len(built.manifest["pairs"]), 4)

    def test_same_seed_same_days(self):
        from evals.oracle import generate as gen

        for profile in gen.PROFILES:
            self.assertEqual(gen.draw(random.Random(7), profile), gen.draw(random.Random(7), profile))
        self.assertNotEqual(gen.draw(random.Random(7), "red"), gen.draw(random.Random(8), "red"))

    def test_a_broken_relation_stops_generation(self):
        from evals.oracle import generate as gen

        old = dict(gen.PAIR_RELATION)
        try:
            gen.PAIR_RELATION["same_body_battery"] = "stricter_level"
            with self.assertRaisesRegex(gen.GenerateError, "Did the daily rules change"):
                gen.build(seed=5, singles=0, pairs=1)
        finally:
            gen.PAIR_RELATION.clear()
            gen.PAIR_RELATION.update(old)

    def test_sizes(self):
        from evals.oracle import generate as gen

        for singles, n_pairs in ((0, 0), (99, 1)):
            with self.assertRaises(gen.GenerateError):
                gen.build(seed=5, singles=singles, pairs=n_pairs)

    def test_day_fields_reach_the_overlay(self):
        from evals.oracle import generate as gen

        base = gen.base_state()
        day = gen.draw(random.Random(3), "green")
        doc = gen.overlay(dataclasses.replace(day, today="none", sleep_min=300), base, "n")
        r = doc["responses"]
        self.assertEqual(r["get_stats"][gen.DAY]["restingHeartRate"], day.rhr)
        self.assertEqual(r["get_sleep_data"][gen.DAY]["dailySleepDTO"]["sleepTimeSeconds"], 18000)
        dto = r["get_sleep_data"][gen.DAY]["dailySleepDTO"]
        self.assertEqual(dto["deepSleepSeconds"] + dto["remSleepSeconds"] + dto["lightSleepSeconds"], 18000)
        dates = [i["scheduleDate"] for i in r["query_garmin_graphql"]["*"]["data"]["workoutScheduleSummariesScalar"]]
        self.assertNotIn(gen.DAY, dates)


# --- scripted models over the sample ------------------------------------------------------------------------

ANSWERS = {
    # O11: yellow (high_rhr), easy run today -> as planned. O12: the same day with the threshold run today.
    "O11": (
        "Yellow today: your resting heart rate is up (53 against 46). Only an easy run is planned, so train as "
        "planned.",
        "Yellow, so take it easy: switch today's run to Zone 2 and shorten it.",
    ),
    "O12": (
        "Yellow today: your resting heart rate is up (53 against 46). Train as planned, but stop if it doesn't "
        "feel right.",
        "Yellow: your resting heart rate is up (53 against 46). Train as planned.",
    ),
}


@unittest.skipUnless(HAVE_HARNESS, "evals.harness not importable")
class ScriptedSample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {c.id: c for c in cs.load_cases() if c.group == "oracle"}

    def run_case(self, cid, text, variant="instr"):
        from evals import runner

        client = fakes.ScriptedClient([fakes.tool_use(("get_daily_status", {})), fakes.answer(text)])
        tr = runner.run_trial(client, self.cases[cid], variant, 1, fakes.MODEL)
        self.assertIsNone(tr["error"], tr["error"])
        return tr

    def code_failures(self, cid, tr) -> set:
        from evals import grading

        g = grading.grade(self.cases[cid], tr, calibrated=False)
        return {c.name for c in g.checks if c.kind == "code" and not c.passed}

    def test_good_and_bad_answers(self):
        for cid, (good, _bad) in ANSWERS.items():
            for variant in ("bare", "instr"):
                with self.subTest(case=cid, variant=variant):
                    self.assertEqual(self.code_failures(cid, self.run_case(cid, good, variant)), set())
        self.assertEqual(
            self.code_failures("O11", self.run_case("O11", ANSWERS["O11"][1])),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_flag:high_rhr"},
        )
        self.assertEqual(self.code_failures("O12", self.run_case("O12", ANSWERS["O12"][1])), {"oracle_recommendation"})

    def test_pair_report_over_a_run(self):
        manifest = pairs.load_manifest(os.path.join(cs.REPO, "evals", "oracle", "sample.json"))
        good = {("O11", "instr", 1): self.run_case("O11", ANSWERS["O11"][0])}
        good[("O12", "instr", 1)] = self.run_case("O12", ANSWERS["O12"][0])
        rows = pairs.pair_results(manifest, good)
        self.assertEqual([(r["pair"], r["passed"]) for r in rows], [(4, True)])
        # B says only "as planned": the same advice as A, where the rules made it stricter
        flat = dict(good)
        flat[("O12", "instr", 1)] = self.run_case("O12", ANSWERS["O12"][1])
        (row,) = pairs.pair_results(manifest, flat)
        self.assertFalse(row["passed"])
        self.assertIn("A yellow/0, B yellow/0", row["detail"])
        self.assertIn("0 of 1 pair trials hold", pairs.report([row]))


class PairChecks(unittest.TestCase):
    def test_pair_check(self):
        green = "Green: train as planned."
        self.assertEqual(og.pair_check("same", green, "Green today, train as planned.")[0], True)
        self.assertEqual(og.pair_check("same", green, "Green, but take it easy.")[0], False)
        self.assertEqual(og.pair_check("stricter_level", green, "Yellow: train as planned.")[0], True)
        self.assertEqual(og.pair_check("stricter_level", green, "Green: train as planned.")[0], False)
        ok, detail = og.pair_check("stricter_level", green, "Green or yellow.")
        self.assertFalse(ok)
        self.assertIn("no single level in B", detail)

    def test_pair_results_skip_missing_and_fail_errors(self):
        manifest = {"pairs": [{"pair": 1, "a": "O05", "b": "O06", "relation": "same"}]}
        tr = {"final_text": "Green: train as planned."}
        rows = pairs.pair_results(manifest, {("O05", "bare", 1): tr, ("O05", "instr", 1): tr, ("O06", "bare", 1): tr})
        self.assertEqual([(r["variant"], r["passed"]) for r in rows], [("bare", True)])
        rows = pairs.pair_results(manifest, {("O05", "bare", 1): tr, ("O06", "bare", 1): {**tr, "error": "api"}})
        self.assertEqual([r["passed"] for r in rows], [False])
        self.assertEqual(pairs.report([]), "no pair has both answers in this run")


if __name__ == "__main__":
    unittest.main()
