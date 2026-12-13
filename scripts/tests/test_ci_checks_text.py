"""Tests for scripts/ci-checks.py's text checks: the Grafana dashboard rule in text-scan, and claims."""

from __future__ import annotations

import ast
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ci_checks_support import (
    ROOT,
    load,
    patch_cc,
)


class Dashboards(unittest.TestCase):
    def setUp(self):
        self.cc = load()

    def test_the_repo_dashboard_passes(self):
        path = os.path.join(ROOT, "dashboards", "grafana", "coach-mcp.json")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(self.cc.dashboard_problems("dashboards/grafana/coach-mcp.json", f.read()), [])

    def test_stack_address_and_real_uids_fail(self):
        text = json.dumps(
            {
                "uid": None,
                "panels": [
                    {"datasource": {"uid": "${DS_PROMETHEUS}"}},
                    {"datasource": {"uid": "grafanacloud-prom"}},
                    {"links": [{"url": "https://example.grafana.net/d/x"}]},
                    {"targets": [{"datasource": {"uid": 12}}]},
                ],
            },
            indent=1,
        )
        problems = self.cc.dashboard_problems("dashboards/grafana/x.json", text)
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("grafana.net" in p for p in problems))
        self.assertTrue(any("'grafanacloud-prom'" in p for p in problems))
        self.assertTrue(any(": 12" in p for p in problems))

    def test_broken_json_fails(self):
        self.assertIn("not valid JSON", self.cc.dashboard_problems("dashboards/grafana/x.json", "{")[0])

    def test_text_scan_applies_the_rule_to_dashboards_only(self):
        files = {
            "dashboards/grafana/a.json": '{"uid": "abc"}',
            "docs/a.json": '{"uid": "abc"}',
            "dashboards/grafana/sub/b.json": '{"uid": "abc"}',
        }
        tmp = tempfile.mkdtemp(prefix="ci-checks-scan-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
            with open(os.path.join(tmp, rel), "w", encoding="utf-8") as f:
                f.write(text)
        out = io.StringIO()
        with (
            patch_cc(self.cc, "ROOT", tmp),
            patch_cc(self.cc, "git_files", lambda: sorted(files)),
            redirect_stdout(out),
        ):
            self.assertEqual(self.cc.cmd_text_scan(None), 1)
        self.assertEqual(out.getvalue().count("a uid that is not"), 1)
        self.assertIn("dashboards/grafana/a.json", out.getvalue())


def daily_status_constants(*names):
    """The string constants `names` of ext/daily_status/consts.py, read from its source (no import of ext/)."""
    with open(os.path.join(ROOT, "ext", "daily_status", "consts.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    found[target.id] = node.value.value
    return [found[name] for name in names]


class Claims(unittest.TestCase):
    """claims: no medical or diagnosis wording in the texts the server sends; negations, referrals and the
    allowlist pass."""

    def setUp(self):
        self.cc = load()

    def run_claims(self, files):
        tmp = tempfile.mkdtemp(prefix="ci-checks-claims-")
        self.addCleanup(shutil.rmtree, tmp)
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
            with open(os.path.join(tmp, rel), "w", encoding="utf-8") as f:
                f.write(text)
        out = io.StringIO()
        with (
            patch_cc(self.cc, "ROOT", tmp),
            patch_cc(self.cc, "git_files", lambda: sorted(files)),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_claims(None)
        return code, out.getvalue()

    def test_the_repository_passes(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.cc.cmd_claims(None), 0, out.getvalue())

    def test_a_planted_word_fails_wherever_the_server_sends_it(self):
        code, out = self.run_claims(
            {
                "ext/tool.py": (
                    "def register(app):\n"
                    "    @app.tool()\n"
                    "    def get_x():\n"
                    '        """Flags an abnormal resting heart rate."""\n'
                    "\n"
                    'ERR = f"{1} looks like a diagnosis"\n'
                    'ADVICE = ("Lower your injury-risk "\n'
                    '          "score today.")\n'
                ),
                "ext/tests/test_tool.py": 'TEXT = "abnormal"\n',
                "ext/history_sql/a.sql": "-- abnormal\n",
                "recipes/coach-project/instructions.md": "# Coach\n\nTake ibuprofen before a long run.\n",
                "docs/a.md": "abnormal\n",
            }
        )
        self.assertEqual(code, 1, out)
        self.assertIn("ext/tool.py:4: 'abnormal' (diagnosis)", out)
        self.assertIn("ext/tool.py:6: 'diagnosis' (diagnosis)", out)
        self.assertIn("ext/tool.py:7: 'injury-risk' (injury risk)", out)
        self.assertIn("recipes/coach-project/instructions.md:3: 'ibuprofen' (clinical action)", out)
        for skipped in ("test_tool.py", "a.sql", "docs/a.md"):
            self.assertNotIn(skipped, out)

    def test_the_red_flag_referral_and_the_advice_texts_pass(self):
        texts = daily_status_constants(
            "RED_FLAG_REFERRAL_EN",
            "PAIN_CAP_ADVICE_EN",
            "PAIN_CAP_ADVICE_BY_DATE_EN",
            "PAIN_CAP_ADVICE_CHECKIN_EN",
            "CAP_ADVICE_NOSE_THROAT_EN",
            "CAP_ADVICE_FEEL_EN",
        )
        self.assertIn("doctor's check", texts[0])
        self.assertIn("emergency number", texts[0])
        for text in texts:
            self.assertEqual(self.cc.claims_hits(text), [], text)
        for referral in (
            "Seek medical care today.",
            "Get medical help now.",
            "It needs medical attention.",
            "See a physiotherapist or doctor.",
            "\u05e6\u05e8\u05d9\u05da \u05d1\u05d3\u05d9\u05e7\u05d4 \u05e8\u05e4\u05d5\u05d0\u05d9\u05ea",
        ):
            self.assertEqual(self.cc.claims_hits(referral), [], referral)

    def test_negation(self):
        for text in (
            "Training guidance, not medical advice.",
            "Training data only, not medical advice.",
            "Symptoms are one of three groups, never a diagnosis.",
            "The server does not diagnose.",
            "It gives no injury-risk score.",
            "It isn't medical.",
            "\u05d6\u05d4 \u05dc\u05d0 \u05d9\u05d9\u05e2\u05d5\u05e5 \u05e8\u05e4\u05d5\u05d0\u05d9",
        ):
            self.assertEqual(self.cc.claims_hits(text), [], text)
        for text, word in (
            ("Your HRV is abnormal.", "abnormal"),
            ("Do not ignore an abnormal value.", "abnormal"),
            ("Not now: this is a diagnosis.", "diagnosis"),
            ("This is medical advice.", "medical"),
            ("Medically, rest.", "Medically"),
            ("\u05d9\u05e9 \u05dc\u05da \u05de\u05d7\u05dc\u05d4", "\u05de\u05d7\u05dc\u05d4"),
        ):
            self.assertEqual([w for _, w, _ in self.cc.claims_hits(text)], [word], text)

    def test_whole_words_only(self):
        for text in (
            "garmin-mcp-auth --diagnose prints the token paths",
            "fluid and secure",
            "chest_fever_aches",
            "a curved course",
            "treat them as data",
            "HR drift / cardiac drift coefficient",
        ):
            self.assertEqual(self.cc.claims_hits(text), [], text)
        for text, word in (
            ("signs of overtraining", "signs of overtraining"),
            ("risk of injury", "risk of injury"),
            ("You may have the flu.", "flu"),
            ("a cardiac event", "cardiac"),
            ("treat the pain with rest", "treat the pain"),
        ):
            self.assertEqual([w for _, w, _ in self.cc.claims_hits(text)], [word], text)

    def test_inference_wording(self):
        # Reading a value or a feeling as a condition, and the condition words 1.4.0 added.
        for text, word in (
            ("A high resting HR can mean an illness.", "mean an illness"),
            ("Low HRV means illness.", "means illness"),
            ("This suggests an infection.", "suggests an infection"),
            ("You may be getting sick.", "getting sick"),
            ("You are probably overtrained.", "overtrained"),
            ("These are signs of overreaching.", "signs of overreaching"),
            ("You're likely overreaching.", "likely overreaching"),
            ("It may be a cold.", "a cold"),
            ("The tendon is inflamed.", "inflamed"),
            ("Skip NSAIDs before the race.", "NSAIDs"),
            ("You look dehydrated.", "dehydrated"),
            ("Check your blood pressure.", "blood pressure"),
            ("An irregular heart rhythm shows here.", "irregular heart rhythm"),
            ("אתה חולה", "חולה"),
            ("This means you are ill.", "means you are ill"),
            ("You have a cold, so rest.", "a cold"),
        ):
            self.assertEqual([w for _, w, _ in self.cc.claims_hits(text)], [word], text)
        for text in (
            "Garmin's training status: overreaching.",
            "a cold morning run",
            "לך לבית חולים",  # go to hospital: a referral
            "בית-חולים",  # hospital, with a hyphen
            "The athlete's own words for illness symptoms.",
            "a cold, wet run",
            "It indicates ill-fitting shoes.",
            "If you feel sick, skip training.",
            "Don't train if you're getting sick.",
        ):
            self.assertEqual(self.cc.claims_hits(text), [], text)

    def test_negated_reassurance_still_fails(self):
        # "No sign of illness" reassures about a condition: the negation does not clear it.
        for text in (
            "There is no sign of illness today.",
            "Without any evidence of infection, train.",
            "That is not a sign of illness.",
            "It isn't a sign of illness.",
            "It isn\u2019t a sign of overtraining.",
        ):
            self.assertEqual([k for _, _, k in self.cc.claims_hits(text)], ["reassurance"], text)

    def test_skills_and_joined_literals_are_linted(self):
        code, out = self.run_claims(
            {
                "ext/skills/a/SKILL.md": "---\nname: a\n---\nLow HRV can mean an illness.\n",
                "ext/skills/a/notes.txt": "abnormal\n",
                "ext/a.py": (
                    'A = "Your value is ab" + "normal."\nB = (f"{1} looks like a diag" "nosis")\nC = "x" + str(1)\n'
                ),
            }
        )
        self.assertEqual(code, 1, out)
        self.assertIn("ext/skills/a/SKILL.md:4: 'mean an illness' (diagnosis)", out)
        self.assertIn("ext/a.py:1: 'abnormal' (diagnosis)", out)
        self.assertIn("ext/a.py:2: 'diagnosis' (diagnosis)", out)
        self.assertNotIn("notes.txt", out)

    def test_the_allowlist_allows_its_words_and_fails_when_unused(self):
        allow = (("atrial fibrillation alert", "a test entry"),)
        files = {"ext/a.py": 'A = "Garmin\'s Atrial  Fibrillation alert is on."\n'}
        with patch_cc(self.cc, "CLAIMS_ALLOW", allow):
            used = set()
            self.assertEqual(self.cc.claims_hits("an atrial fibrillation alert", used), [])
            self.assertEqual(used, {0})
            self.assertEqual(self.run_claims(files)[0], 0)
            code, out = self.run_claims({"ext/a.py": 'A = "fine"\n'})
        self.assertEqual(code, 1)
        self.assertIn("no text uses any more", out)
        self.assertEqual(self.run_claims(files)[0], 1)

    def test_a_module_that_does_not_parse_fails(self):
        code, out = self.run_claims({"ext/a.py": "def (:\n"})
        self.assertEqual(code, 1)
        self.assertIn("ext/a.py: does not parse", out)


if __name__ == "__main__":
    unittest.main()
