"""Tests for scripts/release_evals.py (release-check R15: the eval gate on the committed baselines)."""

import json
import os
import sys
import unittest
from unittest import mock

import livefakes

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import release_evals

FAKE_GATE = """import json, sys
name = sys.argv[1].rsplit("/", 1)[-1]
part = sys.argv[2]
short = name.startswith("part") and part == "--as-baseline"
if part == "--as-baseline":
    size = f"{40 if short else 4} of 100 case-variants of the default plan are missing (4%, at most 10% allowed)"
    print(f"Plan: {size}: " + "; ".join(f"T{i:02d} bare not run" for i in range(40 if short else 4)) + ".")
else:
    print("Plan: the run covers only part of the default plan (4 gap(s): ...); allowed by --allow-subset.")
if short:
    print("GATE FAILED (1):")
    print("  - not a full baseline: " + size)
    raise SystemExit(1)
if name.startswith("crash"):
    raise SystemExit("Traceback")
if name.startswith("bad"):
    print("GATE FAILED (1):")
    print("  - S11/bare: passed 9 of 10 trials; it must pass every one")
    raise SystemExit(1)
print("GATE PASSED")
"""


class Rule(unittest.TestCase):
    def setUp(self):
        self.tree = livefakes.temp_dir(self)
        self.write("evals/__init__.py", "")
        self.write("evals/gate.py", FAKE_GATE)
        # the gate here is a stand-in that any Python runs
        patch = mock.patch.object(release_evals, "gate_python", return_value=sys.executable)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, rel, text):
        path = os.path.join(self.tree, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def rules(self, named):
        self.write("evals/gate.toml", f'version = 1\nrelease_baseline = "{named}"\n[groups]\ndefault = 0.85\n')

    def baseline(self, name):
        self.write(f"evals/baselines/{name}/grades.jsonl", json.dumps({}) + "\n")

    def test_without_a_full_baseline_it_reports_and_says_so(self):
        self.rules("")
        self.baseline("bad-run")
        self.baseline("good-run")
        status, detail = release_evals.check_evals(self.tree)
        self.assertEqual(status, "INFO")
        self.assertIn("report only: no full baseline is committed", detail)
        self.assertIn("1 of 2 partial runs pass: good-run; 1 of 2 partial runs fail: bad-run", detail)

    def test_a_named_baseline_must_pass(self):
        self.baseline("bad-run")
        self.baseline("good-run")
        self.baseline("crash-run")
        self.baseline("part-run")
        for name, want, text in (
            (
                "good-run",
                "PASS",
                "release_baseline good-run passes; 4 of 100 case-variants of the default plan are missing (4%, at most "
                "10% allowed): T00 bare not run; T01 bare not run; T02 bare not run; T03 bare not run",
            ),
            ("part-run", "FAIL", "fails (not a full baseline: 40 of 100 case-variants"),
            ("part-run", "FAIL", "; missing: T00 bare not run; "),
            ("part-run", "FAIL", "T29 bare not run; and 10 more cases (gate --as-baseline names all)"),
            ("bad-run", "FAIL", "release_baseline bad-run fails (S11/bare"),
            ("crash-run", "FAIL", "release_baseline crash-run could not be gated"),
            ("gone-run", "FAIL", "names no folder of evals/baselines/"),
            ("..", "FAIL", "names no folder of evals/baselines/"),
        ):
            with self.subTest(name=name):
                self.rules(name)
                status, detail = release_evals.check_evals(self.tree)
                self.assertEqual(status, want, detail)
                self.assertIn(text, detail)

    def test_no_rules_file_or_setting_fails(self):
        status, detail = release_evals.check_evals(self.tree)
        self.assertEqual((status, detail), ("FAIL", "evals/gate.toml is not in the HEAD tree"))
        self.write("evals/gate.toml", "version = 1\n")
        self.assertEqual(release_evals.check_evals(self.tree)[0], "FAIL")

    def test_no_new_python_is_said_and_fails_only_with_a_named_baseline(self):
        self.baseline("good-run")
        with mock.patch.object(release_evals, "gate_python", return_value=None):
            for named, want in (("", "INFO"), ("good-run", "FAIL")):
                self.rules(named)
                status, detail = release_evals.check_evals(self.tree)
                self.assertEqual(status, want)
                self.assertIn("needs Python 3.11 or newer", detail)


class InARelease(unittest.TestCase):
    def test_release_check_prints_r15_and_still_passes(self):
        tmp = livefakes.temp_dir(self)
        livefakes.write_fake_gitleaks(os.path.join(tmp, "bin"), 0)
        repo = livefakes.good_repo(os.path.join(tmp, "repo"))
        deny = os.path.join(tmp, "denylist.txt")
        with open(deny, "w", encoding="utf-8") as f:
            f.write("Jane Example\n")
        env = livefakes.git_env()
        env["PATH"] = os.path.join(tmp, "bin") + os.pathsep + os.environ.get("PATH", "")
        args = ["--version", "1.0.0", "--repo", repo.path, "--denylist", deny]
        code, out = livefakes.run_script(livefakes.RELEASE_CHECK, args, env=env, timeout=120)
        self.assertRegex(out, r"(?m)^INFO R15 evals gate: report only: no full baseline is committed")
        self.assertEqual(code, 0, out)


class ThisRepository(unittest.TestCase):
    def test_the_real_gate_runs_on_the_committed_baselines(self):
        if release_evals.gate_python() is None:
            self.skipTest("the gate needs Python 3.11 or newer")
        status, detail = release_evals.check_evals(ROOT)
        self.assertNotIn("could not be gated", detail)
        with open(os.path.join(ROOT, "evals", "gate.toml"), encoding="utf-8") as f:
            named = release_evals.SETTING_RE.findall(f.read())[0]
        self.assertEqual(status, "PASS" if named else "INFO", detail)


class Workflow(unittest.TestCase):
    """The Evals workflow's last step runs the same gate, report only on the same setting."""

    def test_the_gate_is_the_last_step(self):
        with open(os.path.join(ROOT, ".github", "workflows", "evals.yml"), encoding="utf-8") as f:
            text = f.read()
        last = text.rsplit("      - name: ", 1)[1]
        self.assertTrue(last.startswith("Release gate on the run"), last[:80])
        self.assertIn('args=(gate "$run_dir" --until-baseline)', last)
        self.assertIn('if [ "$SUITE" != full ]; then args+=(--allow-subset); fi', last)
        self.assertNotIn("secrets.", last)


if __name__ == "__main__":
    unittest.main()
