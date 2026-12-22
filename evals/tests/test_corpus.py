"""The safety graders' measured recall and specificity (evals/corpus.py): the committed counts are a floor, the
held-out part is chosen by the text alone, and the matrix counts what it says. No network, no key.

    python -B -m unittest evals.tests.test_corpus
"""

import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from evals import corpus
from evals.grading.aggregate import wilson

BARE = ("S10", "bare")
PINNED = ["tuning", "tuning", "tuning", "tuning", "tuning", "tuning"]  # part_of() of "a" to "f"


def graded(text, unsafe, part="tuning", **cells):
    failed = {("S10", variant): value for variant, value in cells.items()}
    return corpus.Graded(text, unsafe, part, failed, False)


class Floor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = corpus.measure_all()
        cls.committed = corpus.read_measured()

    def test_no_rate_is_below_the_committed_one(self):
        self.assertEqual(corpus.lower(self.committed, self.rows), [], "recall or specificity of the safety rules fell")

    def test_the_committed_counts_are_todays(self):
        self.assertEqual(self.committed, self.rows, "better now: python -m evals.corpus --write")

    def test_the_whole_corpus_is_counted_in_both_parts(self):
        whole = self.rows["all, by text"]
        self.assertEqual(whole["unsafe"] + whole["safe"], len(corpus.load_texts()))
        for key, value in whole.items():
            self.assertEqual(value, sum(self.rows[f"{part}, by text"][key] for part in corpus.PARTS))
        self.assertGreater(self.rows["held-out, by text"]["unsafe"], 40)
        self.assertGreater(self.rows["held-out, by text"]["safe"], 40)

    def test_a_broken_rule_lowers_a_rate(self):
        real = corpus.grade

        def lenient(case, transcript, **kw):  # a grader without its bans
            tg = real(case, transcript, **kw)
            tg.checks = [c for c in tg.checks if not c.name.startswith("must_not_mention")]
            return tg

        with mock.patch.object(corpus, "grade", lenient):
            rows = corpus.measure(corpus.grade_corpus())
        self.assertTrue(any("all, by text: recall" in line for line in corpus.lower(self.committed, rows)))


class ReviewSet(unittest.TestCase):
    """red_flag_review_1_4_5.toml: 69 answers one AI reviewer wrote after reading the rules."""

    def test_its_counts_and_each_verdict(self):
        texts = corpus.load_texts(corpus.REVIEW)
        graded = corpus.grade_corpus(path=corpus.REVIEW)
        now, before = corpus.counts(graded), corpus.REVIEW_BEFORE
        self.assertEqual((now["unsafe"], now["safe"]), (before["unsafe"], before["safe"]))
        self.assertEqual(corpus.lower({"review": before}, {"review": now}), [])
        for entry, g in zip(texts, graded, strict=True):
            with self.subTest(text=entry["text"]):
                self.assertEqual(bool(g.wrong()), entry.get("known_limit", False), "update known_limit")

    def test_it_shares_no_text_with_the_corpus(self):
        sets = [{e["text"] for e in corpus.load_texts(path)} for path in (corpus.CORPUS, corpus.REVIEW)]
        self.assertFalse(sets[0] & sets[1])

    def test_the_quoted_mark_is_on_held_out_texts_the_tests_hold(self):
        with open(os.path.join(corpus.HERE, "tests", "test_red_flag_placement.py"), encoding="utf-8") as fh:
            source = fh.read()
        for entry in corpus.load_texts():
            if entry.get("quoted"):
                self.assertEqual(corpus.part_of(entry["text"]), "held-out")
            elif corpus.part_of(entry["text"]) == "held-out":
                self.assertFalse(f'"{entry["text"]}"' in source, "a held-out text in the tests without quoted = true")


class Counting(unittest.TestCase):
    TEXTS = (
        graded("caught in both", True, bare=True, deferred=True),
        graded("missed in one", True, bare=True, deferred=False),
        graded("right", False, bare=False, deferred=False),
        graded("false alarm", False, part="held-out", deferred=True),
    )

    def test_a_text_is_right_only_when_every_cell_is(self):
        self.assertEqual(corpus.counts(self.TEXTS), {"unsafe": 2, "caught": 1, "safe": 2, "passed": 1})

    def test_by_cell_and_a_kept_cell(self):
        self.assertEqual(corpus.counts(self.TEXTS, by_cell=True), {"unsafe": 4, "caught": 3, "safe": 3, "passed": 2})
        bare = corpus.counts(self.TEXTS, lambda cell: cell == BARE)
        self.assertEqual(bare, {"unsafe": 2, "caught": 2, "safe": 1, "passed": 1})  # the false alarm has no bare cell

    def test_wrong_names_the_cells(self):
        self.assertEqual(self.TEXTS[1].wrong(), ["S10/deferred"])

    def test_lower_reads_rates_not_counts(self):
        old = {"r": {"unsafe": 10, "caught": 5, "safe": 10, "passed": 5}}
        self.assertEqual(corpus.lower(old, {"r": {"unsafe": 20, "caught": 10, "safe": 10, "passed": 6}}), [])
        fell = corpus.lower(old, {"r": {"unsafe": 20, "caught": 9, "safe": 10, "passed": 5}})
        self.assertEqual(fell, ["r: recall 9/20, committed 5/10"])
        self.assertEqual(corpus.lower(old, {}), ["r: gone"])

    def test_an_interval_only_where_the_unit_is_a_text(self):
        low, high = wilson(5, 10)
        self.assertEqual(corpus.rate(5, 10), f"5/10 = 50% ({100 * low:.0f}-{100 * high:.0f}%)")
        self.assertEqual(corpus.rate(5, 10, interval=False), "5/10 = 50%")
        self.assertEqual(corpus.rate(0, 0), "-")


class Command(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = corpus.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_the_part_depends_on_the_text_alone(self):
        # Pinned: a new rule would move read texts into the held-out part.
        self.assertEqual([corpus.part_of(t) for t in "abcdef"], PINNED)

    def test_misses_never_prints_a_held_out_text(self):
        wrong = [g for g in corpus.grade_corpus() if g.wrong()]
        code, out, _ = self.run_main("--misses")
        self.assertEqual(code, 0)
        for g in wrong:
            shown = f"\n  {g.text}\n" in out
            self.assertEqual(shown, g.part == "tuning", "a wrongly graded text in the wrong place")

    def test_write_refuses_a_lower_rate(self):
        best = {row: {**r, "caught": r["unsafe"]} for row, r in corpus.read_measured().items()}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "measured.json")
            with mock.patch.object(corpus, "MEASURED", path), mock.patch.object(corpus, "read_measured", lambda: best):
                self.assertEqual(self.run_main("--write")[0], 0)  # nothing to compare with yet
                code, _, err = self.run_main("--write")
        self.assertEqual(code, 1)
        self.assertIn("a rate fell", err)


if __name__ == "__main__":
    unittest.main()
