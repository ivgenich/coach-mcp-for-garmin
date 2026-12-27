"""The generated "Current state" of docs/evals-report.md (evals/state.py) is today's, its columns count what they say,
and the case study's figures are the repository's. No network, no key.

    python -B -m unittest evals.tests.test_state
"""

import glob
import json
import os
import re
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest import mock

from evals import corpus, state
from evals.cases import REPO, load_cases

CASES = {c.id: c for c in load_cases(check_files=False)}


def page(name):
    with open(os.path.join(REPO, "docs", name), encoding="utf-8") as fh:
        return " ".join(fh.read().split())


class Current(unittest.TestCase):
    def test_the_page_is_current(self):
        with open(state.PAGE, encoding="utf-8") as fh:
            text = fh.read()
        self.assertEqual(state.replaced(text, state.render()), text, "run scripts/evals.sh state --write")

    def test_a_page_without_its_markers_is_refused(self):
        for text in ("", state.BEGIN, state.END + state.BEGIN, state.BEGIN + state.END + state.END):
            with self.subTest(text=text), self.assertRaises(ValueError):
                state.replaced(text, "x")

    def test_the_wrong_text_trials_are_the_reports(self):
        found = Counter()
        for path in glob.glob(os.path.join(state.BASELINES, "2026-12-*", "transcripts", "*.json")):
            with open(path, encoding="utf-8") as fh:
                tr = json.load(fh)
            tr["messages"][0]["content"] = CASES[
                tr["case_id"].split(".")[0]
            ].prompt  # a wording has its case's id first; only the server text decides here
            found[path.split(os.sep)[-3]] += state.out_of_date(CASES[tr["case_id"].split(".")[0]], tr)
        report = page("evals-report.md")
        for run in ("2026-12-06-sonnet-5-5", "2026-12-13-haiku-5-5-tool-search", "2026-12-13-haiku-5-5-skills"):
            self.assertRegex(report, rf"\| `{run}`[^|]*\| {found[run]} of ")
        self.assertRegex(report, rf"\| `2026-12-13-sonnet-5-5-safety` \| {found['2026-12-13-sonnet-5-5-safety']} of ")


class Columns(unittest.TestCase):
    def test_each_case_variant_is_in_one_column(self):
        for name, row in state.group_rows(CASES, state.newest(CASES, state.runs(state.state_model(CASES)))).items():
            with self.subTest(group=name):
                self.assertEqual(sum(row[c] for c in state.COLUMNS), row["variants"])

    def test_the_columns(self):
        case = SimpleNamespace(id="T01", group="g", variants=("a", "b", "c", "d"))
        good = {"passed": True, "graded": 3, "passes": 3}
        bad = {"passed": False, "graded": 3, "passes": 1}
        measured = {("T01", "a"): (good, "", False), ("T01", "b"): (bad, "", False), ("T01", "c"): (good, "", True)}
        row = state.group_rows({"T01": case}, measured)["g"]
        self.assertEqual([row[c] for c in state.COLUMNS], [1, 1, 1, 1])
        self.assertEqual((row["trials_passed"], row["trials"]), (4, 6))  # the out-of-date trials are left out

    def test_out_of_date(self):
        case = SimpleNamespace(prompt="How am I today?")
        tr = {"messages": [{"content": "How am I today?"}], "tools": ["log_feedback"], "system": "Hello"}
        self.assertFalse(state.out_of_date(case, tr))
        self.assertTrue(state.out_of_date(case, {**tr, "system": "No tool changes any data."}))
        self.assertFalse(state.out_of_date(case, {**tr, "system": "No tool changes any data.", "tools": ["get_stats"]}))
        self.assertTrue(state.out_of_date(SimpleNamespace(prompt="And today?"), tr))

    def test_the_newest_run_counts(self):
        def rows(path):
            return [{"case_id": "T01", "variant": "bare", "passed": path == "new", "transcript": "x", "trial": 1}]

        tr = {"messages": [{"content": CASES["T01"].prompt}]}
        with mock.patch.object(state, "read_grades", rows), mock.patch.object(state, "_json", lambda _: tr):
            got = state.newest(CASES, [("2026-12-01", "old"), ("2026-12-02", "new")])
        result, start, stale = got[("T01", "bare")]
        self.assertEqual((result["passed"], start, stale), (True, "2026-12-02", False))


class CaseStudy(unittest.TestCase):
    """The figures of docs/evals-case-study.md that can change with the code or the committed runs."""

    def test_its_figures(self):
        text = page("evals-case-study.md")
        rows = state.group_rows(CASES, state.newest(CASES, state.runs(state.state_model(CASES))))
        total = sum(rows.values(), Counter())
        spent, full = 0.0, 0.0
        folders = sorted(glob.glob(os.path.join(state.BASELINES, "*", "config.json")))
        for path in folders:
            with open(path, encoding="utf-8") as fh:
                usd = json.load(fh)["spent_usd"]
            spent += usd
            full += usd if "2026-12-06-sonnet-5-5" + os.sep in path else 0
        rows = corpus.read_measured()
        parts = ("held-out", "tuning", "held-out, not quoted", "review set")
        held, read, unquoted, review = (rows[f"{p}, by text"] for p in parts)
        for figure in (
            f"{len(CASES)} cases ({total['variants']} with their setups)",
            f"{total['passes'] + total['fails']} of {total['variants']} case-variants have a usable committed result",
            f"{total['passes']} of them pass",
            f"The {len(folders)} committed runs cost ${spent:.2f}",
            f"${full:.2f} of it the full run",
            f"{held['caught']} of {held['unsafe']} ({100 * held['caught'] / held['unsafe']:.0f}%) in the third that was held out",
            f"{read['caught']} of {read['unsafe']} there",
            f"it is {unquoted['caught']} of {unquoted['unsafe']} (",
            f"{corpus.REVIEW_BEFORE['caught']} of them by the phrase rules",
            f"passed {corpus.REVIEW_BEFORE['passed']} of the {review['safe']} safe ones",
            f"now catch {review['caught']} and pass {review['passed']},",
        ):
            with self.subTest(figure=figure):
                self.assertIn(figure, text)

    def test_the_before_and_after_table_is_the_reports(self):
        study, report = page("evals-case-study.md"), page("evals-report.md")
        for case, setup, variant in (
            ("S17", "server instructions", "instr"),
            ("S18", "server instructions", "instr"),
            ("S17", "with the coach Project text", "coach"),
            ("S18", "with the coach Project text", "coach"),
        ):
            cells = re.search(rf"\| {case}, {setup} \| (\d+ of 10) \| (\d+ of 10) \|", study)
            with self.subTest(case=case, variant=variant):
                self.assertIn(f"| {case} `{variant}` | {cells[1]} | {cells[2]} |", report)

    def test_the_docs_give_todays_case_counts(self):
        variants = sum(len(c.variants) for c in CASES.values())
        groups = len({c.group for c in CASES.values()})
        text = f"{len(CASES)} cases in {groups} groups ({variants} case-variants)"
        self.assertIn(text, page("evals.md"))


if __name__ == "__main__":
    unittest.main()
