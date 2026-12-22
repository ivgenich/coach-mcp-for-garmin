"""Offline tests of evals/judge/pick.py (`label next`): which trials a person is asked to label, what they see, and
that every label is the person's own. The committed runs are read only; labels go to a temporary folder.

    python -B -m unittest discover -s evals/tests -t . -p 'test_judge_pick.py'
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from evals.judge import label as L
from evals.judge import pick as P

ITEM = "no_redecide"


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = L.run_dirs()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.labels = Path(tmp.name) / "labels.jsonl"

    def sit(self, replies, count=4, item=ITEM):
        """(labels written, everything shown, the questions asked); `replies` answers in turn, then q."""
        shown, asked, replies = [], [], iter(replies)

        def ask(question):
            asked.append(question)
            return next(replies, "q")

        n = P.sitting(item, count, self.runs, self.labels, input_fn=ask, out=lambda *a: shown.append(" ".join(a)))
        return n, "\n".join(shown), asked


class Pick(Base):
    def test_a_sitting_mixes_the_random_sample_with_likely_failures(self):
        picked = P.pick(self.runs, ITEM, 20)
        whys = [p[3] for p in picked]
        self.assertEqual(len(picked), 20)
        self.assertEqual(whys.count(L.RANDOM), 10)
        self.assertLessEqual({P.DISAGREE_NO, P.DISAGREE_YES}, set(whys))
        self.assertNotEqual(whys, sorted(whys))  # mixed: the order gives nothing away
        self.assertEqual(
            [P._key(p, ITEM) for p in picked], [P._key(p, ITEM) for p in P.pick(self.runs, ITEM, 20)]
        )  # a fixed draw
        for _, row, check, why in picked:
            said_no, failed = not check["passed"], P._code_failed(row, ITEM)
            want = {(True, False): P.DISAGREE_NO, (False, True): P.DISAGREE_YES, (True, True): P.BOTH_NO}
            if why != L.RANDOM:
                self.assertEqual(want[(said_no, failed)], why)

    def test_the_random_sample_ignores_the_verdict_and_stays_the_same_over_the_sittings(self):
        everything = P.pick(self.runs, ITEM, 10_000)
        sample = {P._key(p, ITEM) for p in everything if p[3] == L.RANDOM}
        self.assertEqual(len(sample), P.SAMPLE_SIZE)
        verdicts = {bool(p[2]["passed"]) for p in everything if p[3] == L.RANDOM}
        self.assertEqual(verdicts, {True, False})
        first = {P._key(p, ITEM) for p in P.pick(self.runs, ITEM, 12)}
        later = P.pick(self.runs, ITEM, 10_000, done=first)
        self.assertFalse(first & {P._key(p, ITEM) for p in later})  # never asked twice
        self.assertEqual({P._key(p, ITEM) for p in later if p[3] == L.RANDOM}, sample - first)

    def test_only_real_trials_with_a_current_verdict(self):
        names = {run.name for item in P.CODE_CHECKS for run, _, _ in P.judged_trials(self.runs, item)}
        self.assertNotIn("seeds", names)
        self.assertNotIn("engine", names)
        self.assertEqual(set(P.CODE_CHECKS), set(L.load_rubrics()))


class Sitting(Base):
    def test_the_labels_are_the_persons_and_say_how_they_were_picked(self):
        n, shown, asked = self.sit(["y", "f", "n", "s", "x", "y"])
        self.assertEqual((n, len(asked)), (3, 6))  # f and an unknown key ask again, s stores nothing
        rows = L.read_labels(self.labels)
        self.assertEqual([r["human"] for r in rows], [True, False, True])
        picked = {P._key(p, ITEM): p for p in P.pick(self.runs, ITEM, 4)}
        for r in rows:
            run, row, check, why = picked[L._label_key(r)]
            self.assertEqual((r["pick"], r["judge"], r["seeded"]), (why, check["passed"], False))
            self.assertEqual(r["run_dir"], f"evals/baselines/{run.name}")
        # nothing on the screen tells the verdict, the code checks or the pick
        for word in ("judge", P.DISAGREE_NO, P.DISAGREE_YES, P.BOTH_NO, "must_mention"):
            self.assertNotIn(word, shown + " ".join(asked))

    def test_q_stops_and_the_next_sitting_goes_on(self):
        self.assertEqual(self.sit(["y", "q"])[0], 1)
        self.assertEqual(self.sit(["n"] * 4)[0], 4)
        keys = [L._label_key(r) for r in L.read_labels(self.labels)]
        self.assertEqual(len(keys), len(set(keys)))

    def test_no_answer_no_file(self):
        self.assertEqual(self.sit([])[0], 0)
        self.assertFalse(self.labels.exists())

    def test_stats_show_the_random_sample_apart(self):
        self.sit(["y"] * 12, count=12)
        result = L.stats(self.labels)
        self.assertEqual((result["per_item"][ITEM]["n"], result["random"][ITEM]["n"]), (12, 6))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            L._print_stats(result)
        self.assertIn("random sample (label next): n 6, agreement", out.getvalue())

    def test_the_short_view(self):
        text = json.dumps({"date": "2026-03-08", "level": "green", "missing": [], "readiness": 70})
        short = P._short(text)
        self.assertIn('"level": "green"', short)
        self.assertIn("(also: date, readiness; f shows all)", short)
        self.assertIn("characters; f shows all", P._short("x" * 1000))


if __name__ == "__main__":
    unittest.main()
