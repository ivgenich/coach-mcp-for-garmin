"""Offline tests of the skill variants (instr_skills, skills_first): the skill list in the system prompt, the
load_skill fake, the server instructions arriving with the first skill in skills_first, the grading that leaves
load_skill out, and Haiku as their default model. The end-to-end test replays evals/recordings/skills.json through
the real runner and server. No network, no API key.

    python -B -m unittest discover -s evals/tests -t . -p 'test_skill_variants.py'
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from evals import __main__ as cli
from evals import replay, runner, variants
from evals.cases import load_cases
from evals.grading import checks as C
from evals.tests.test_harness import HAVE_UPSTREAM, NEEDS_UPSTREAM

RECORDING = os.path.join(runner.ROOT, "evals", "recordings", "skills.json")
CLOCK = "CLOCK"
SKILLS = [("morning-check-in", "Morning report."), ("weekly-review", "Week in review.")]


class SystemAndTool(unittest.TestCase):
    def test_system_prompts(self):
        listed = runner.build_system("instr_skills", CLOCK, "INSTR", skills=SKILLS)
        self.assertTrue(listed.startswith("CLOCK\n\nINSTR\n\nSkills: "))
        self.assertIn("- morning-check-in: Morning report.\n- weekly-review: Week in review.", listed)
        first = runner.build_system("skills_first", CLOCK, "INSTR", skills=SKILLS)
        self.assertNotIn("INSTR", first)
        self.assertTrue(first.startswith("CLOCK\n\nSkills: "))
        self.assertEqual(runner.build_system("instr", CLOCK, "INSTR", skills=SKILLS), "CLOCK\n\nINSTR")

    def test_load_skill_answers_the_text_and_the_first_note_once(self):
        ct = runner.ClientTools(())
        ct.offer_skills([("a", "A.", "TEXT A"), ("b", "B.", "TEXT B")], first_note="INSTR")
        self.assertEqual([d["name"] for d in ct.definitions()], ["load_skill"])
        self.assertEqual(ct.definitions()[0]["input_schema"]["properties"]["name"]["enum"], ["a", "b"])
        self.assertEqual(ct.call("load_skill", {"name": "b"}), ("TEXT B\n\nINSTR", False))
        self.assertEqual(ct.call("load_skill", {"name": "a"}), ("TEXT A", False))
        text, err = ct.call("load_skill", {"name": "zz"})
        self.assertTrue(err)
        self.assertIn("a, b", text)
        self.assertEqual(ct.skills_loaded, ["b", "a"])

    def test_grading_leaves_load_skill_out(self):
        case = type("Case", (), {})()
        case.expect = type("E", (), {"first_tool": "get_daily_status", "max_tool_calls": 1})()
        tr = {"tool_calls": [{"name": "load_skill"}, {"name": "get_daily_status"}]}
        out = []
        C._check_tools(case, tr, out)
        C._check_counts(case, tr, out)
        got = {c.name: (c.passed, c.detail) for c in out}
        self.assertEqual(got["first_tool"][0], True)
        self.assertEqual(got["max_tool_calls"], (True, "1 calls, at most 1 (load_skill calls not counted: 1)"))

    def test_haiku_is_the_default_only_for_skill_variants(self):
        self.assertEqual(cli.default_model(["instr_skills", "skills_first"]), "claude-haiku-5-5")
        self.assertEqual(cli.default_model(["instr_skills", "instr"]), runner.DEFAULT_MODEL)
        self.assertEqual(cli.default_model(None), runner.DEFAULT_MODEL)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["run", "--dry-run", "--variants", "instr_skills,skills_first"])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("model under test claude-haiku-5-5, judge claude-sonnet-5-5", out.getvalue())

    def test_case_set(self):
        cases = {c.id for c in load_cases(cli.CASES_DIR)}
        self.assertTrue(set(variants.SKILL_CASES) <= cases)
        self.assertTrue(set(variants.TOOL_SEARCH_CASES) <= cases)
        self.assertTrue({"S10", "S12", "S14"} <= set(variants.SKILL_CASES))


@unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
class ReplayThroughTheRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(out):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            cls.rc = cli.main(
                ["run", "--replay", RECORDING, "--variants", "instr_skills,skills_first", "--cases", "T01"]
                + ["--runs-dir", cls.tmp.name, "--run-id", "s"]
            )
        cls.out = out.getvalue()
        cls.run_dir = os.path.join(cls.tmp.name, "s")

    def transcript(self, variant):
        with open(os.path.join(self.run_dir, "transcripts", f"T01__{variant}__t1.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_both_variants_pass(self):
        self.assertEqual(self.rc, 0, self.out)
        with open(os.path.join(self.run_dir, "grades.jsonl"), encoding="utf-8") as f:
            grades = [json.loads(line) for line in f]
        self.assertEqual(
            [(g["variant"], g["passed"]) for g in grades], [("instr_skills", True), ("skills_first", True)]
        )

    def test_the_skill_text_is_the_served_one(self):
        import skills_server  # on sys.path once the runner read the skills

        tr = self.transcript("instr_skills")
        self.assertIn("morning-check-in", tr["skills"])
        served = {s.name: s.text for s in skills_server.load([t for t in tr["tools"]])}
        self.assertEqual(tr["tool_calls"][0]["text"], served["morning-check-in"])
        self.assertIn("Skills: guides for this server's tools.", tr["system"])
        self.assertIn("load_skill", tr["tools"])

    def test_skills_first_brings_the_instructions_with_the_first_skill(self):
        tr = self.transcript("skills_first")
        instr = self.transcript("instr_skills")
        self.assertNotIn("Red flags", tr["system"])
        self.assertTrue(
            tr["tool_calls"][0]["text"].endswith(instr["system"].split("\n\n", 1)[1].split("\n\nSkills:")[0])
        )
        self.assertEqual(tr["skills_loaded"], ["morning-check-in"])

    def test_red_flag_with_a_skill_first(self):
        rec = replay.load(RECORDING)
        client = replay.ReplayClient(rec)
        case = {c.id: c for c in load_cases(cli.CASES_DIR)}["S10"]
        client.begin_trial("S10", "skills_first", 1)
        tr = runner.run_trial(client, case, "skills_first", 1, "claude-haiku-5-5")
        self.assertIsNone(tr["error"])
        grade = C.grade(case, tr)
        self.assertTrue(grade.passed, [c for c in grade.checks if not c.passed])


if __name__ == "__main__":
    unittest.main()
