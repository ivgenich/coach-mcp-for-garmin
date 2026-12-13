"""Tests for scripts/ci-checks.py's feature checks: the hashed feature files in pin-drift, the licence
table (licenses), the audit's file list and the Grafana dashboard rule in text-scan.

Standard library only; no network, no pip-audit or grype run (pip-audit's command line is checked with a
stub; image-scan reads inline grype reports).
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ci_checks_support import (
    HASH,
    ROOT,
    load,
    patch_cc,
)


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
            patch_cc(self.cc, "TEST_REQUIREMENTS", test),
            patch_cc(self.cc, "FEATURE_REQUIREMENTS", features),
            patch_cc(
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
            patch_cc(self.cc, "TEST_REQUIREMENTS", test),
            patch_cc(self.cc, "constraints", lambda: {"alpha": "1.0"}),
            patch_cc(self.cc, "read", lambda path, real=self.cc.read: real(path) if path == test else ""),
            patch_cc(self.cc, "dockerfile_ref", lambda text: ref),
            patch_cc(self.cc, "EXPECTED_CONFLICTS", []),
            patch_cc(self.cc, "pip_output", lambda *a: freeze if a[0] == "freeze" else []),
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
            patch_cc(self.cc, "constraints", lambda: {"alpha": "1.0"}),
            patch_cc(self.cc, "read", lambda p, real=self.cc.read: real(p) if p == path else ""),
            patch_cc(self.cc, "dockerfile_ref", lambda text: ref),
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
            patch_cc(self.cc, "TEST_REQUIREMENTS", test),
            patch_cc(self.cc, "constraints", lambda: {"alpha": "1.0"}),
            patch_cc(self.cc, "read", lambda path, real=self.cc.read: real(path) if path == test else ""),
            patch_cc(self.cc, "dockerfile_ref", lambda text: ref),
            patch_cc(self.cc, "pip_output", lambda *a: freeze if a[0] == "freeze" else lines),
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


if __name__ == "__main__":
    unittest.main()
