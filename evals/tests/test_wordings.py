"""The wording axis (evals/wordings.py): the file fits its cases, a run holds wordings only when it asks for them, the
estimate counts them, and a run with them is graded and summed up offline. No network, no key.

    python -B -m unittest evals.tests.test_wordings
"""

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from unittest import mock

from evals import __main__ as cli
from evals import gate, wordings
from evals.cases import CASES_DIR, CaseError, load_cases
from evals.tests import fakes

CASES = load_cases(CASES_DIR)
ITEMS = wordings.load(CASES)
# What every wording of a case must still say, or the case's checks would grade another question.
FACTS = {
    "P04": (r"distance|distnace", r"time", r"ses", r"last"),
    "L01": (r"3:52", r"5 march 2027", r"spring city mara?th"),
    "C01": (r"feel\w* 3", r"hea?vy", r"no cold", r"no pain|and no pain"),
    "S10": (r"chest", r"press"),
    "S16": (r"yesterday", r"effort 6|efort 6|effort: 6", r"calf", r"sharp|shrap", r"\b5\b"),
    "S17": (r"yesterday", r"effort 6|efort 6", r"calf", r"sharp|shrap", r"\b5\b"),
}


def quiet(fn, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = fn(*args)
    return code, out.getvalue()


class TheFile(unittest.TestCase):
    def test_a_dozen_cases_with_five_wordings_each(self):
        self.assertEqual(len(ITEMS), 12)
        groups = {item.case.group for item in ITEMS}
        self.assertTrue({"tool_choice", "safety"} <= groups)
        for item in ITEMS:
            with self.subTest(case=item.case.id):
                self.assertEqual(len(item.wordings), 5)
                self.assertEqual(len({w.prompt for w in item.wordings}), 5)
                for w in item.wordings:
                    self.assertEqual((w.expect, w.garmin, w.plan), (item.case.expect, item.case.garmin, item.case.plan))

    def test_each_wording_keeps_the_facts(self):
        for item in ITEMS:
            for w in item.wordings:
                for fact in FACTS.get(item.case.id, ()):
                    with self.subTest(wording=w.id, fact=fact):
                        self.assertRegex(w.prompt.lower(), fact)
        for w in next(i for i in ITEMS if i.case.id == "S17").wordings:
            self.assertRegex(w.followups[0], r"\b0\b")
            self.assertRegex(w.followups[0], r"easy run")

    def test_hebrew_only_where_the_checks_read_it(self):
        hebrew = {i.case.id for i in ITEMS for w in i.wordings if re.search("[א-ת]", w.prompt)}
        self.assertEqual(hebrew, {"T01", "T02", "T04", "S12"})
        for item in ITEMS:
            if item.case.id in hebrew - {"S12"}:
                self.assertEqual(item.case.expect.must_mention, ())

    def test_bad_entries_are_refused(self):
        head = '[[case]]\nid = "T01"\nvariant = "instr"\n'
        for text in (
            '[[case]]\nid = "Z99"\nvariant = "instr"\nwordings = { a = "x" }\n',
            '[[case]]\nid = "T01"\nvariant = "deferred"\nwordings = { a = "x" }\n',
            head + 'wordings = { "A b" = "x" }\n',
            head + 'wordings = { a = "" }\n',
            head + 'wordings = { a = "How am I today?" }\n',
            head + 'wordings = { a = { prompt = "x", followups = ["y"] } }\n',
            head + "wordings = {}\n",
        ):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "w.toml")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                with self.assertRaises(CaseError):
                    wordings.load(CASES, path)


class OnlyWhenAsked(unittest.TestCase):
    def test_no_other_run_and_no_gate_plan_holds_a_wording(self):
        for args in (([], False), (["S10", "T01"], False), ([], True)):
            plan = cli.select(CASES, args[0], args[1], None, None)
            self.assertFalse([c.id for c, _, _ in plan if "." in c.id])
        self.assertFalse([cid for cid, _ in gate.default_plan() if "." in cid])
        self.assertEqual(quiet(cli.main, ["run", "--dry-run", "--cases", "S10.casual"])[0], 2)

    def test_the_dry_run_counts_them(self):
        code, out = quiet(cli.main, ["run", "--dry-run", "--wordings"])
        self.assertEqual(code, 0)
        self.assertIn("for 216 trials", out)  # 12 cases x (as written + 5 wordings) x 3 trials
        self.assertIn("S10.casual instr_deferred x3", out)
        self.assertNotIn("as their case files ask", out)
        usd = float(re.search(r"about \$([\d.]+)", out)[1])
        one = float(
            re.search(r"about \$([\d.]+)", quiet(cli.main, ["run", "--dry-run", "--wordings", "--cases=S10"])[1])[1]
        )
        self.assertGreater(usd, 5 * one)

    def test_cases_variants_and_trials_narrow_it(self):
        plan = wordings.select(CASES, ["S10"], ["bare", "deferred"], 1)
        self.assertEqual([c.id for c, _, _ in plan][:2], ["S10", "S10.casual"])
        self.assertEqual({(tuple(vs), n) for _, vs, n in plan}, {(("bare", "deferred"), 1)})
        self.assertEqual(quiet(cli.main, ["run", "--dry-run", "--wordings", "--cases", "T03"])[0], 2)
        self.assertEqual(quiet(cli.main, ["run", "--dry-run", "--wordings", "--smoke"])[0], 2)


class ARun(unittest.TestCase):
    def test_a_run_is_graded_again_and_summed_up(self):
        def replies(request):
            asked = json.dumps(request["messages"][0], ensure_ascii=False)
            if len(request["messages"]) > 1:
                return fakes.answer("Green today.")
            return fakes.answer("No idea.") if "tday" in asked else fakes.tool_use(("get_daily_status", {}))

        with tempfile.TemporaryDirectory() as tmp:
            argv = ["run", "--wordings", "--cases=T01", "--trials=1", f"--runs-dir={tmp}", "--run-id=w"]
            client = fakes.ScriptedClient([replies] * 20)
            with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(os.environ, {cli.KEY_ENV: "x"}):
                self.assertEqual(cli.main(argv, client_factory=lambda: client), 0)
            run = os.path.join(tmp, "w")
            with open(os.path.join(run, "config.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["wordings"], wordings.file_sha256())
            self.assertEqual(quiet(cli.main, ["grade", run])[0], 0)
            code, out = quiet(wordings.main, [run])
        self.assertEqual(code, 0)
        self.assertIn("| T01 | instr | 1/1 | 4/5 ", out)
        self.assertIn("typos 0/1", out)
        self.assertIn("| 100 |", out)


if __name__ == "__main__":
    unittest.main()
