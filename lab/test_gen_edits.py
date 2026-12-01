"""lab/gen_edits.py: deterministic, and every row it keeps is an accepted edit list with the stated effect."""

from __future__ import annotations

import json
import unittest

import gen_edits as ge
import plan_cases as pc
import reward as rw


FAST = ("G2", "G3", "G8")   # the quickest plans to build; the generator code is the same for every case


class Generator(unittest.TestCase):
    def test_same_seed_same_rows(self):
        self.assertEqual(list(ge.generate(6, seed=3, case_ids=FAST)), list(ge.generate(6, seed=3, case_ids=FAST)))
        self.assertNotEqual(list(ge.generate(6, seed=3, case_ids=FAST)), list(ge.generate(6, seed=4, case_ids=FAST)))

    def test_rows_are_accepted_and_score_1_against_themselves(self):
        cases = pc.load_cases()
        stats = {}
        rows = list(ge.generate(8, seed=1, case_ids=FAST, stats=stats))
        self.assertEqual(len(rows), 8)
        self.assertGreaterEqual(stats["attempts"], 8)
        for row in rows:
            with self.subTest(row=row["edits"]):
                self.assertEqual(set(row), {"case_id", "plan_summary", "edits", "effect_fingerprint"})
                self.assertTrue(1 <= len(row["edits"]) <= 3)
                case = cases[row["case_id"]]
                self.assertEqual(row["plan_summary"], pc.case_summary(case))
                plan = pc.build(case, rw.parse_completion(json.dumps(row["edits"])))
                self.assertEqual(rw.effect_fingerprint(plan), row["effect_fingerprint"])
                self.assertEqual(rw.reward(case, json.dumps(row["edits"]), row["edits"]), 1.0)


if __name__ == "__main__":
    unittest.main()
