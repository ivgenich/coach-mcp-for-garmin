#!/usr/bin/env python3
"""Run the eval tests (evals/tests) and fail on any skip that is not on the short list below.

    python -B scripts/ci-eval-tests.py                         # every module, as CI's evals job does
    python -B scripts/ci-eval-tests.py evals.tests.test_gate   # only these modules (ci-local.sh --changed)

Run it from the repository root with the evals venv (scripts/evals.sh setup, or ci-local.sh --setup). The eval
tests guard what they need with skipUnless(HAVE_UPSTREAM / HAVE_MCP / HAVE_HARNESS / HAVE_SDK / HAVE_SERVER /
HAVE_GC, ...): each flag is False on any import error, so a package that stops importing on a new Python would
turn whole classes into silent skips and leave the job green. Here a skip passes only when its test id and
reason are both in ALLOWED; every other skip is printed and fails the run, as a failure or an error does.

Standard library only. Exit status 0 when every test passed and every skip is allowed, else 1.
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (test id, reason): the only skips the evals venv may have. Each is a test that covers the case without a
# package the evals venv does have, or one that needs what CI's evals job never sets up.
ALLOWED: set[tuple[str, str]] = {
    (
        "evals.tests.test_checkin_eval.WithoutTheCode.test_checkin_case_fails_with_a_clear_error",
        "the check-in code is in the tree: the scripted cases cover it",
    ),
    (
        "evals.tests.test_history_eval.WithoutThePackages.test_history_case_fails_with_a_clear_error",
        "runs only where mcp is installed but the history packages are not",
    ),
    (
        "evals.tests.test_venv_check.Script.test_evals_sh_refuses_a_python_without_the_locked_pins",
        "this Python matches the eval locks",
    ),
}


def disallowed(skipped: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The skips of SKIPPED ((test id, reason) pairs) that ALLOWED does not list."""
    return [s for s in skipped if s not in ALLOWED]


def main(argv: list[str]) -> int:
    os.chdir(ROOT)
    sys.path.insert(0, ROOT)
    loader = unittest.TestLoader()
    if argv:
        suite = loader.loadTestsFromNames(argv)
    else:
        suite = loader.discover("evals/tests", top_level_dir=".")
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    skipped = [(test.id(), str(reason)) for test, reason in result.skipped]
    bad = disallowed(skipped)
    for test_id, reason in skipped:
        mark = "FAIL" if (test_id, reason) in bad else "ok  "
        print(f"skip {mark} {test_id}: {reason}")
    if bad:
        print(f"ci-eval-tests: {len(bad)} skip(s) not in ALLOWED (scripts/ci-eval-tests.py): a skip must be listed")
    return 0 if result.wasSuccessful() and not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
