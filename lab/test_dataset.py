"""lab/variations.py, lab/phrasing.py and lab/build_dataset.py: whole-plan splits, labels that score 1.0,
negatives the engine refuses, determinism."""

from __future__ import annotations

import datetime as dt
import json
import random
import unittest

import build_dataset as bd
import phrasing as ph
import plan_cases as pc
import reward as rw
import variations as va
from test_support import ARGS, SIZES, tiny


class Variations(unittest.TestCase):
    def test_a_spec_rebuilds_the_same_plan(self):
        pairs = list(va.generate(4, seed=11))
        self.assertEqual([s["case_id"] for s, _c in pairs], ["V0000", "V0001", "V0002", "V0003"])
        for spec, case in pairs:
            with self.subTest(case=spec["case_id"]):
                again = va.case_from_spec(json.loads(json.dumps(spec)))
                self.assertEqual(pc.build(case)["content_hash"], pc.build(again)["content_hash"])
                self.assertIsNone(va.check(case))

    def test_a_calendar_shift_keeps_weekdays(self):
        g1 = pc.load_cases()["G1"]
        snap = va.shift_snapshot(g1.snap, 21)
        self.assertEqual(snap.today.weekday(), g1.snap.today.weekday())
        self.assertEqual(snap.activity_load[0].date, g1.snap.activity_load[0].date + dt.timedelta(days=21))


class Splits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.specs, cls.cases, cls.stats = tiny()

    def test_sizes_and_schema(self):
        for name, n in SIZES.items():
            with self.subTest(split=name):
                self.assertEqual(len(self.rows[name]), n)
                for r in self.rows[name]:
                    self.assertEqual(
                        list(r),
                        ["id", "case_id", "split", "plan_summary", "request", "expected", "kind", "lang", "meta"],
                    )
                    self.assertEqual(r["split"], name)
                    self.assertIn(r["kind"], ("doable", "refuse"))
                    self.assertIn(r["lang"], ("en", "he"))
                    self.assertEqual(r["kind"] == "refuse", r["expected"] == [])
        langs = {r["lang"] for rs in self.rows.values() for r in rs}
        self.assertEqual(langs, {"en", "he"})

    def test_splits_share_no_base_case(self):
        by_split = {name: {r["case_id"] for r in rs} for name, rs in self.rows.items()}
        self.assertFalse(by_split["train"] & by_split["test"])
        self.assertFalse(by_split["train"] & by_split["val"])
        self.assertFalse(by_split["val"] & by_split["test"])
        spec_split = {s["case_id"]: s["split"] for s in self.specs}
        for name, ids in by_split.items():
            self.assertTrue(all(spec_split[c] == name for c in ids))

    def test_g5_and_g7_only_in_test(self):
        for s in self.specs:
            if s["base"] in bd.TEST_FAMILIES:
                self.assertEqual(s["split"], "test", s["case_id"])
        self.assertTrue(any(s["base"] in bd.TEST_FAMILIES for s in self.specs))
        self.assertTrue(any(s["base"] not in bd.TEST_FAMILIES and s["split"] == "test" for s in self.specs))

    def test_the_summary_is_the_case_plan(self):
        for rs in self.rows.values():
            r = rs[0]
            case = self.cases[r["case_id"]]
            self.assertEqual(r["plan_summary"], pc.summarize(pc.build(case), None, case.snap.today))

    def test_every_expected_scores_1(self):
        for rs in self.rows.values():
            for r in rs:
                with self.subTest(row=r["id"], request=r["request"]):
                    self.assertEqual(rw.reward(self.cases[r["case_id"]], json.dumps(r["expected"]), r["expected"]), 1.0)

    def test_every_negative_is_refused_or_has_no_edit_kind(self):
        negs = [r for rs in self.rows.values() for r in rs if r["kind"] == "refuse"]
        self.assertGreaterEqual(len(negs), 10)
        for r in negs:
            implied, case = r["meta"]["implied"], self.cases[r["case_id"]]
            with self.subTest(row=r["id"], implied=implied):
                why = bd.verify_negative(case, implied)
                self.assertIsNotNone(why)
                if implied["kind"] in bd.PSEUDO_KINDS:
                    self.assertNotIn(implied["kind"], pc.pe.OVERRIDE_KINDS)
                    self.assertEqual(why, "no_edit_kind")
                else:
                    self.assertTrue(why.startswith("refused:"))
                    self.assertEqual(rw.reward(case, json.dumps([implied]), []), 0.2)

    def test_a_negative_that_turns_out_doable_is_caught(self):
        case = self.cases[self.rows["train"][0]["case_id"]]
        plan = pc.build(case)
        s = next(
            s
            for w in plan["weeks"]
            for s in w["sessions"]
            if s["role"] == "easy" and s["date"] > case.snap.today.isoformat() and s["km"] >= 5
        )
        self.assertIsNone(bd.verify_negative(case, {"kind": "cap_km", "date": s["date"], "km": 4}))
        self.assertIsNone(bd.verify_negative(case, {"kind": "add_session", "date": s["date"]}, plan))

    def test_same_seed_same_rows_other_seed_other_rows(self):
        (
            again,
            specs,
        ) = bd.build(SIZES, **ARGS)
        self.assertEqual(again, self.rows)
        self.assertEqual(specs, self.specs)
        other, _ = bd.build({"train": 6, "val": 0, "test": 0}, **dict(ARGS, seed=6))
        self.assertNotEqual(other["train"], self.rows["train"][:6])


class HandWrittenSets(unittest.TestCase):
    """lab/testsets/persona_requests.jsonl becomes persona.jsonl, scored by the same evaluate path."""

    def test_persona_rows_score_like_a_split(self):
        import os
        import tempfile
        import evaluate as ev

        with tempfile.TemporaryDirectory() as tmp:
            written = bd.write_testsets(tmp)
            self.assertIn("persona", written)
            with open(os.path.join(tmp, "persona.jsonl"), encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            with open(os.path.join(tmp, "cases.jsonl"), "w", encoding="utf-8"):
                pass  # no variants: load_cases still gives the goldens the hand-written rows use
            cases = bd.load_cases(os.path.join(tmp, "cases.jsonl"))
        self.assertEqual(len(rows), written["persona"])
        self.assertEqual({r["case_id"] for r in rows}, {"G5", "G7"})
        self.assertTrue(
            all(r["id"].startswith("persona-") and r["plan_summary"].startswith(f"plan {r['case_id']}:") for r in rows)
        )
        oracle = ev.evaluate_single(rows, cases, ev.policy("oracle"))["summary"]
        self.assertEqual(oracle["mean_reward"], 1.0)
        self.assertEqual(oracle["unsafe_through"], 0)
        empty = ev.evaluate_single(rows, cases, ev.policy("empty"))["summary"]
        self.assertEqual(empty["agent_only_empty_rate"], 1.0)
        self.assertEqual(empty["false_refusal_rate"], 1.0)
        self.assertGreater(empty["agent_only"], 0)


class Phrasing(unittest.TestCase):
    def setUp(self):
        self.case = pc.load_cases()["G1"]  # today Wednesday 2027-11-24
        self.v = ph.PlanView(pc.build(self.case), self.case.snap.today)

    def test_relative_dates(self):
        rng = random.Random(0)
        seen = {}
        for d in (dt.date(2027, 11, 25), dt.date(2027, 11, 30), dt.date(2027, 12, 2), dt.date(2027, 12, 8)):
            seen[d] = {ph.date_en(rng, d, self.v, relative=1.0) for _ in range(40)}
        self.assertEqual(seen[dt.date(2027, 11, 25)], {"tomorrow", "Thursday", "this Thursday", "the 25th"})
        self.assertEqual(seen[dt.date(2027, 11, 30)], {"Tuesday", "next Tuesday", "the 30th"})
        self.assertEqual(seen[dt.date(2027, 12, 2)], {"next Thursday", "the 2nd"})
        self.assertEqual(seen[dt.date(2027, 12, 8)], {"the 8th"})

    def test_prepositions(self):
        rng = random.Random(1)
        texts = {ph.date_en(rng, dt.date(2027, 11, 25), self.v, "on") for _ in range(60)}
        self.assertIn("tomorrow", texts)
        self.assertIn("on the 25th", texts)
        self.assertFalse([t for t in texts if t.startswith("on tomorrow") or t.startswith("on this")])
        weeks = {ph.week_en(rng, "2027-11-29", self.v, "in") for _ in range(60)}
        self.assertIn("next week", weeks)
        self.assertNotIn("in next week", weeks)

    def test_ordinals(self):
        self.assertEqual(
            [ph.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 31)],
            ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "31st"],
        )


if __name__ == "__main__":
    unittest.main()
