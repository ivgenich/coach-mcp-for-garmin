"""Tests for scripts/ci-checks.py complexity (the ruff ratchet) and mypy-loose."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ci_checks_support import (
    ROOT,
    load,
)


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
            [
                "the largest C901 is 40, under the ceiling (45): lower SIZE_CEILING's C901 to 40 in scripts/cichecks/sizes.py"
            ],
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
        self.assertNotIn("note: FILE ext/plan_engine/__init__.py\n", r.stdout)  # strict
        self.assertNotIn("note: FILE ext/tests/", r.stdout)
        self.assertIn("mypy-loose: PASS", r.stdout)

    @unittest.skipIf(os.name == "nt", "a /bin/sh stub")
    def test_a_crash_is_no_pass(self):
        r = self.run_with(self.stub('echo "mypy: can\'t read file" >&2; exit 2\n'))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("mypy did not answer as expected", r.stdout)


if __name__ == "__main__":
    unittest.main()
