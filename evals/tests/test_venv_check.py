"""evals/venv_check.py and its use in scripts/evals.sh: a venv that no longer matches the locks is refused."""

import os
import subprocess
import sys
import unittest

from evals import venv_check

REF = "a" * 40
FILES = {
    "evals/requirements.txt": "anthropic==2.12.0 \\\n    --hash=sha256:00\n    # via -r evals/requirements.in\n",
    "config/requirements-history.txt": "Langchain_Core==1.8.3 \\\n    --hash=sha256:00\n",
    "constraints.txt": "# comment\ngarminconnect==0.3.22\nnot-installed==1.0\nanthropic==2.12.0\n",
    "Dockerfile": f"FROM python\nARG GARMIN_MCP_REF={REF}\n",
}
MATCHING = {"anthropic": "2.12.0", "langchain-core": "1.8.3", "garminconnect": "0.3.22"}


def check(installed, files=FILES, ref=REF):
    def read(rel):
        if rel not in files:
            raise FileNotFoundError(2, "No such file or directory")
        return files[rel]

    return venv_check.problems(read, installed.get, lambda: ref)


class Problems(unittest.TestCase):
    def test_a_matching_venv_passes(self):
        # constraints.txt's not-installed pin is fine: only the eval and history pins must all be there.
        self.assertEqual(check(MATCHING), [])

    def test_an_older_pin_is_named_once(self):
        found = check({**MATCHING, "anthropic": "2.11.0", "garminconnect": "0.3.21"})
        self.assertEqual(
            found,
            [
                "anthropic 2.11.0 is installed; evals/requirements.txt pins 2.12.0",
                "garminconnect 0.3.21 is installed; constraints.txt pins 0.3.22",
            ],
        )

    def test_a_missing_eval_or_history_package_fails(self):
        installed = {"garminconnect": "0.3.22"}
        self.assertEqual(
            check(installed),
            [
                "anthropic is not installed; evals/requirements.txt pins 2.12.0",
                "langchain-core is not installed; config/requirements-history.txt pins 1.8.3",
            ],
        )

    def test_another_upstream_commit_fails(self):
        self.assertEqual(
            check(MATCHING, ref="b" * 40),
            [f"garmin-mcp is at {'b' * 12}; the Dockerfile's GARMIN_MCP_REF is {'a' * 12}"],
        )
        self.assertEqual(
            check(MATCHING, ref=None),
            [f"garmin-mcp is at not installed from a pinned commit; the Dockerfile's GARMIN_MCP_REF is {'a' * 12}"],
        )

    def test_another_python_minor_fails(self):
        # M2 of 1.4.2: a venv built on 3.12 passed what CI's 3.14 legs failed.
        files = dict(FILES, Dockerfile=f"FROM python:3.14.11-slim@sha256:00 AS base\nARG GARMIN_MCP_REF={REF}\n")

        def read(rel):
            return files[rel]

        def problems(python):
            return venv_check.problems(read, MATCHING.get, lambda: REF, python=python)

        self.assertEqual(problems((3, 14)), [])
        self.assertEqual(problems((3, 12)), ["Python 3.12 runs this venv; the image runs 3.14"])

    def test_an_unreadable_lock_is_a_problem(self):
        files = {k: v for k, v in FILES.items() if k != "config/requirements-history.txt"}
        self.assertEqual(
            check(MATCHING, files=files),
            ["config/requirements-history.txt: cannot read it (No such file or directory)"],
        )

    def test_the_real_locks_parse(self):
        for rel, _ in venv_check.LOCKS:
            self.assertTrue(venv_check.pins(venv_check._read(rel)), rel)


class Script(unittest.TestCase):
    def test_evals_sh_refuses_a_python_without_the_locked_pins(self):
        # The test's own Python has no anthropic at the eval pin (the stdlib legs have none at all; a real
        # evals venv is told apart by its version). Skip where it happens to match.
        if not venv_check.problems(venv_check._read):
            self.skipTest("this Python matches the eval locks")
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        env["EVALS_PYTHON"] = sys.executable
        p = subprocess.run(
            ["bash", os.path.join(venv_check.ROOT, "scripts", "evals.sh"), "list"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("no longer matches the evals' locked requirements", p.stderr)
        self.assertIn("run scripts/evals.sh setup", p.stderr)
        self.assertEqual(p.stdout, "")  # the case list never ran


if __name__ == "__main__":
    unittest.main()
