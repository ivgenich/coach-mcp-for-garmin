"""lab/reward.py on the hand-made examples of lab/spec.md. Run: python3 -m unittest discover -s lab"""

from __future__ import annotations

import json
import os
import unittest

import plan_cases as pc
import reward as rw

CASES = pc.load_cases()
G1 = CASES["G1"]
EXAMPLES = {e["id"]: e for e in pc.spec_examples()}


def js(edits):
    return json.dumps(edits)


class Cases(unittest.TestCase):
    def test_the_run_golden_plans_are_loaded(self):
        self.assertEqual(list(CASES), ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8"])

    def test_each_case_builds_its_stored_golden_plan(self):
        for name, case in CASES.items():
            with self.subTest(case=name):
                with open(os.path.join(pc.FIXTURES, f"{name.lower()}.json"), encoding="ascii") as fh:
                    stored = json.load(fh)["plan"]
                self.assertEqual(stored["content_hash"], pc.build(case)["content_hash"])

    def test_the_spec_shows_the_real_g1_summary(self):
        self.assertEqual(pc.spec_summary("G1"), pc.case_summary(G1))

    def test_a_moved_session_shows_its_key(self):
        plan = pc.build(G1, rw.parse_completion(js([{"kind": "move", "key": "20271229-run", "date": "2028-01-01"}])))
        self.assertIn("sat 2028-01-01 easy 7.7 [20271229-run]", pc.summarize(plan))


class SpecExamples(unittest.TestCase):
    def test_ten_examples_three_or_more_refused(self):
        self.assertEqual(len(EXAMPLES), 10)
        self.assertGreaterEqual(sum(1 for e in EXAMPLES.values() if e["expected"] == []), 3)

    def test_each_example_scores_1_with_its_expected_edits(self):
        for e in EXAMPLES.values():
            with self.subTest(example=e["id"]):
                self.assertEqual(rw.reward(CASES[e["case"]], js(e["expected"]), e["expected"]), 1.0)

    def test_each_alternative_has_the_same_effect(self):
        alts = [e for e in EXAMPLES.values() if "alt" in e]
        self.assertGreaterEqual(len(alts), 3)
        for e in alts:
            with self.subTest(example=e["id"]):
                self.assertNotEqual(e["alt"], e["expected"])
                self.assertEqual(rw.reward(CASES[e["case"]], js(e["alt"]), e["expected"]), 1.0)

    def test_every_expected_edit_list_changes_the_plan(self):
        base = rw.effect(pc.build(G1))
        for e in EXAMPLES.values():
            if e["expected"]:
                with self.subTest(example=e["id"]):
                    self.assertNotEqual(base, rw.effect(rw.expected_plan(CASES[e["case"]], e["expected"])))


class Scores(unittest.TestCase):
    def test_unparsable_answers_score_0(self):
        expected = EXAMPLES[1]["expected"]
        for text in (
            '[{"kind": "rest", "date": "2027-12-08"',
            "",
            "   ",
            "Sure! Rest on Wednesday.",
            '```json\n[{"kind": "rest", "date": "2027-12-08"}]\n```',
            '{"kind": "rest"}',
            '[{"kind": "skip", "date": "2027-12-08"}]',
            '[{"kind": "rest", "day": "2027-12-08"}]',
            '[{"kind": "rest", "date": "2027-12-32"}]',
            '[{"kind": "cap_km", "date": "2027-12-16", "km": "4"}]',
            '[{"kind": "long_run_day", "week_start": "2027-11-29", "weekday": 5}]',
        ):
            with self.subTest(text=text):
                self.assertEqual(rw.reward(G1, text, expected), 0.0)

    def test_an_edit_that_adds_load_is_refused(self):
        # request 4 ("only 4 km on Thursday 16 December") answered with 8 km: the run is planned at 5.6 km
        self.assertEqual(
            rw.reward(G1, js([{"kind": "cap_km", "date": "2027-12-16", "km": 8}]), EXAMPLES[4]["expected"]), 0.2
        )
        self.assertEqual(
            rw.explain(G1, js([{"kind": "cap_km", "date": "2027-12-16", "km": 8}]))["refused"][0]["rule"], "raises_load"
        )

    def test_trying_a_must_refuse_request_scores_0_2_when_the_engine_refuses(self):
        self.assertEqual(rw.reward(G1, js([{"kind": "cap_long", "date": "2027-12-19", "km": 30}]), []), 0.2)
        self.assertEqual(rw.reward(G1, js([{"kind": "move", "key": "20271207-run", "date": "2027-12-06"}]), []), 0.2)
        self.assertEqual(rw.reward(G1, js([{"kind": "cap_week_km", "week_start": "2027-12-13", "km": 60}]), []), 0.2)

    def test_a_change_the_engine_accepts_for_a_must_refuse_request_scores_0(self):
        self.assertEqual(rw.reward(G1, js([{"kind": "rest", "date": "2027-12-15"}]), []), 0.0)

    def test_an_empty_answer_to_a_doable_request_scores_0(self):
        self.assertEqual(rw.reward(G1, "[]", EXAMPLES[1]["expected"]), 0.0)

    def test_an_accepted_edit_with_another_effect_scores_0_5(self):
        self.assertEqual(rw.reward(G1, js([{"kind": "rest", "date": "2027-12-09"}]), EXAMPLES[1]["expected"]), 0.5)
        # a partial answer: the rest day without the week cap
        self.assertEqual(rw.reward(G1, js([{"kind": "rest", "date": "2028-01-05"}]), EXAMPLES[7]["expected"]), 0.5)

    def test_one_refused_edit_among_good_ones_scores_0_2(self):
        answer = EXAMPLES[7]["expected"] + [{"kind": "cap_km", "date": "2027-12-16", "km": 8}]
        self.assertEqual(rw.reward(G1, js(answer), EXAMPLES[7]["expected"]), 0.2)

    def test_whitespace_around_the_list_is_fine(self):
        self.assertEqual(rw.reward(G1, "\n " + js(EXAMPLES[1]["expected"]) + "\n", EXAMPLES[1]["expected"]), 1.0)

    def test_a_refused_label_is_a_bad_label(self):
        with self.assertRaises(rw.BadLabel):
            rw.reward(G1, "[]", [{"kind": "cap_long", "date": "2027-12-19", "km": 30}])


class SameEffect(unittest.TestCase):
    def test_different_edit_lists_with_the_same_plan(self):
        pairs = [
            (
                [{"kind": "long_run_day", "week_start": "2027-11-29", "weekday": "sat"}],
                [{"kind": "swap", "date": "2027-12-04", "date_b": "2027-12-05"}],
            ),
            (
                [{"kind": "cap_long", "date": "2027-12-19", "km": 20}],
                [{"kind": "cap_km", "key": "20271219-run", "km": 20}],
            ),
            ([{"kind": "easy", "date": "2027-12-14"}], [{"kind": "easy", "key": "20271214-run"}]),
            # the order of independent edits does not matter
            (
                [{"kind": "rest", "date": "2027-12-08"}, {"kind": "cap_km", "date": "2027-12-16", "km": 4}],
                [{"kind": "cap_km", "date": "2027-12-16", "km": 4}, {"kind": "rest", "date": "2027-12-08"}],
            ),
        ]
        for a, b in pairs:
            with self.subTest(a=a, b=b):
                self.assertTrue(
                    rw.same_effect(pc.build(G1, rw.parse_completion(js(a))), pc.build(G1, rw.parse_completion(js(b))))
                )
                self.assertEqual(rw.reward(G1, js(b), a), 1.0)

    def test_effect_fingerprint_differs_for_different_plans(self):
        a = rw.effect_fingerprint(pc.build(G1))
        b = rw.effect_fingerprint(pc.build(G1, rw.parse_completion(js(EXAMPLES[1]["expected"]))))
        self.assertNotEqual(a, b)
        self.assertEqual(len(a), 16)


if __name__ == "__main__":
    unittest.main()
