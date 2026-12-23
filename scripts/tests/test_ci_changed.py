"""Tests for scripts/ci-changed.py (the test modules a change touches) and ci-local.sh's --changed mode.

Standard library only. select() and loads() run on made-up sources; one test reads the repository's own.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "ci-changed.py")


def load():
    spec = importlib.util.spec_from_file_location("ci_changed", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SOURCES = {
    "ext/alpha.py": "import beta\n",
    "ext/beta.py": "X = 1\n",
    "ext/gamma.py": "import importlib\nM = importlib.import_module('beta')\n",
    "ext/tests/test_alpha.py": "import alpha\n",
    "ext/tests/test_alpha_edges.py": "from alpha import thing\n",
    "ext/tests/test_beta.py": "import beta as b\nimport fakes\n",
    "ext/tests/fakes.py": "Y = 2\n",
    "ext/tests/test_gamma.py": "import importlib\nG = importlib.import_module('gamma')\n# alpha is only a word here\n",
    "ext/tests/test_files.py": "TEXT = open('compose.yaml').read() + open('docs/guide.md').read()\nDIR = 'fixtures'\n",
    "scripts/tests/test_tool.py": "import test_files as fixtures_of\nNAME = 'ci-tool.py'\n",
    "ext/tests/test_lint.py": "MODULES = ('beta.py',)\n# alpha_beta.py is another name; the tests\n",
    "ext/tests/test_old.py": "import retired\n",
    # A facade and its parts (launch.py and launch_logging.py): the tests load the facade only.
    "ext/omega.py": "from omega_part import thing\n",
    "ext/omega_part.py": "thing = 1\n",
    "ext/omega_other.py": "X = 2\n",
    "ext/tests/test_omega.py": "import omega\n",
}
EVAL_SOURCES = {
    "evals/tests/test_gate.py": "from evals import gate\nimport unittest\nif __name__ == '__main__': pass\n",
    "evals/tests/test_cli.py": "from evals import __main__ as cli\nCASES = 'evals/cases/tool_choice.toml'\n",
    "evals/tests/test_fixtures.py": "from evals.tests.test_gate import x\nBASE = 'base/daily.json'\n",
}


class Select(unittest.TestCase):
    def setUp(self):
        self.cc = load()

    def chosen(self, *changed):
        return self.cc.select(list(changed), SOURCES)[0]

    def test_a_test_module_is_itself_and_the_tests_that_load_it(self):
        self.assertEqual(self.chosen("ext/tests/test_beta.py"), ["ext/tests/test_beta.py"])
        self.assertEqual(
            self.chosen("ext/tests/test_files.py"), ["ext/tests/test_files.py", "scripts/tests/test_tool.py"]
        )

    def test_a_helper_module_of_the_tests_is_the_tests_that_load_it(self):
        self.assertEqual(self.chosen("ext/tests/fakes.py"), ["ext/tests/test_beta.py"])

    def test_a_module_is_the_tests_that_load_it_and_the_tests_named_after_it(self):
        self.assertEqual(self.chosen("ext/alpha.py"), ["ext/tests/test_alpha.py", "ext/tests/test_alpha_edges.py"])
        # A load by name counts; a word in a comment does not.
        self.assertEqual(self.chosen("ext/gamma.py"), ["ext/tests/test_gamma.py"])

    def test_a_module_is_also_the_tests_that_name_its_file(self):
        # test_lint reads beta.py as text; alpha_beta.py inside it is not beta.py.
        self.assertEqual(self.chosen("ext/beta.py"), ["ext/tests/test_beta.py", "ext/tests/test_lint.py"])
        self.assertEqual(self.chosen("ext/alpha_beta.py"), ["ext/tests/test_lint.py"])
        self.assertEqual(self.chosen("ext/gamma.py"), ["ext/tests/test_gamma.py"])

    def test_a_deleted_module_is_the_tests_that_still_load_it(self):
        # ext/retired.py is gone from the sources; test_old still imports it.
        chosen, notes = self.cc.select(["ext/retired.py", "scripts/tests/gone.py"], SOURCES)
        self.assertEqual(chosen, ["ext/tests/test_old.py"])
        self.assertEqual(
            notes, ["ext/retired.py: 1 test module(s)", "scripts/tests/gone.py: no test loads or names it"]
        )

    def test_only_direct_loads_count(self):
        # alpha loads beta, but test_alpha does not: it is left to the full run.
        self.assertNotIn("ext/tests/test_alpha.py", self.chosen("ext/beta.py"))

    def test_another_file_is_the_tests_that_name_it_else_its_folder(self):
        self.assertEqual(self.chosen("compose.yaml"), ["ext/tests/test_files.py"])
        self.assertEqual(self.chosen("docs/guide.md"), ["ext/tests/test_files.py"])
        self.assertEqual(self.chosen("scripts/ci-tool.py"), ["scripts/tests/test_tool.py"])
        self.assertEqual(self.chosen("ext/tests/fixtures/day.json"), ["ext/tests/test_files.py"])
        # A top-level folder's name ("fixtures" here, "scripts" or "ext" in the repository) selects nothing,
        # and nor does a module folder's ("tests"; test_lint names it).
        self.assertEqual(self.chosen("fixtures/day.json"), [])
        self.assertEqual(self.chosen("ext/tests/notes.txt"), [])

    def test_a_file_no_test_names_selects_nothing_and_says_so(self):
        chosen, notes = self.cc.select(["LICENSE", "ext/alpha.py", "ext/delta.py"], SOURCES)
        self.assertEqual(chosen, ["ext/tests/test_alpha.py", "ext/tests/test_alpha_edges.py"])
        self.assertEqual(
            notes,
            ["LICENSE: no test names it", "ext/alpha.py: 2 test module(s)", "ext/delta.py: no test loads or names it"],
        )

    def test_a_part_of_a_facade_counts_as_the_facade(self):
        # R4-3 of 1.4.2: a part (launch_logging.py) is loaded through its facade (launch.py), which the tests import.
        self.assertEqual(self.chosen("ext/omega_part.py"), ["ext/tests/test_omega.py"])
        # A module the facade does not import is not a part of it.
        self.assertEqual(self.chosen("ext/omega_other.py"), [])
        src = self.cc.read_sources()
        self.assertEqual(self.cc.facades("ext/launch_logging.py", src), ["launch"])
        self.assertEqual(self.cc.select(["ext/launch_logging.py"], src)[0], self.cc.select(["ext/launch.py"], src)[0])
        self.assertEqual(self.cc.facades("ext/checkin_tools.py", src), [])

    def test_eval_paths_select_eval_tests_never_the_tests_folder(self):
        # R4-8 of 1.4.2: evals/tests/x.py used to pick every test naming "tests"; evals/gate.py picked none.
        def chosen(path):
            return self.cc.select([path], SOURCES, frozenset(), EVAL_SOURCES)

        self.assertEqual(chosen("evals/gate.py")[0], ["evals/tests/test_gate.py"])
        self.assertEqual(chosen("evals/__main__.py")[0], ["evals/tests/test_cli.py"])  # not every __main__ guard
        self.assertEqual(
            chosen("evals/tests/test_gate.py")[0], ["evals/tests/test_fixtures.py", "evals/tests/test_gate.py"]
        )
        self.assertEqual(chosen("evals/cases/tool_choice.toml")[0], ["evals/tests/test_cli.py"])
        self.assertEqual(chosen("evals/fixtures/base/day.json")[0], ["evals/tests/test_fixtures.py"])
        picked, notes = chosen("evals/report.md")
        self.assertEqual(picked, [])
        self.assertIn("unittest discover -s evals/tests -t .", notes[0])
        # The fixture folder fallback still holds for ext/.
        self.assertEqual(self.chosen("ext/tests/fixtures/day.json"), ["ext/tests/test_files.py"])

    def test_a_test_module_added_or_removed_also_selects_the_timings_tests(self):
        timings = "scripts/tests/test_ci_unittest_parallel.py"
        note = f"a test module was added or removed: {timings} (its rows in the timings file)"
        # Added: a new test module (in the sources and among the added paths).
        chosen, notes = self.cc.select(["ext/tests/test_beta.py"], SOURCES, {"ext/tests/test_beta.py"})
        self.assertEqual(chosen, ["ext/tests/test_beta.py", timings])
        self.assertEqual(notes[-1], note)
        # Removed: a test module gone from the sources.
        chosen, notes = self.cc.select(["scripts/tests/test_gone.py"], SOURCES)
        self.assertEqual(chosen, [timings])
        self.assertEqual(notes, ["scripts/tests/test_gone.py: no test loads or names it", note])
        # An edited test module, a new helper or fixture, or a new server module: not a new row.
        for changed in ("ext/tests/test_beta.py", "ext/tests/fakes.py", "ext/delta.py", "ext/tests/fixtures/x.json"):
            with self.subTest(changed=changed):
                self.assertNotIn(timings, self.cc.select([changed], SOURCES, {"ext/tests/fakes.py", "ext/delta.py"})[0])

    def test_changed_files_names_the_new_files_as_added(self):
        _base, changed, added = self.cc.changed_files("HEAD")
        self.assertLessEqual(added, set(changed))

    def test_a_renamed_test_module_is_its_old_path_and_its_new_one(self):
        # git diff finds renames by default and would name only the new path: the timings row of the old one
        # would then go stale without the timings test being selected.
        with tempfile.TemporaryDirectory() as repo:
            os.makedirs(os.path.join(repo, "scripts", "tests"))
            with open(os.path.join(repo, "scripts", "tests", "test_old.py"), "w", encoding="utf-8") as f:
                f.write("import unittest\n\n\nclass A(unittest.TestCase):\n    def test_a(self):\n        pass\n")
            ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
            for args in (
                ["init", "-q"],
                ["add", "."],
                [*ident, "commit", "-q", "-m", "a"],
                ["mv", "scripts/tests/test_old.py", "scripts/tests/test_new.py"],
                [*ident, "commit", "-q", "-m", "b"],
            ):
                subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)
            with mock.patch.object(self.cc, "ROOT", repo):
                _base, changed, added = self.cc.changed_files("HEAD~1")
        self.assertEqual(changed, ["scripts/tests/test_new.py", "scripts/tests/test_old.py"])
        self.assertEqual(added, {"scripts/tests/test_new.py"})

    def test_a_file_that_does_not_parse_loads_everything(self):
        self.assertEqual(self.cc.loads("def (:\n", {"alpha", "beta"}), {"alpha", "beta"})

    def test_the_repository_a_module_selects_its_own_tests_and_far_from_all(self):
        sources = self.cc.read_sources()
        tests = [p for p in sources if os.path.basename(p).startswith("test")]
        chosen, _ = self.cc.select(["ext/own_data.py", "ext/history_extract.py"], sources)
        self.assertIn("ext/tests/test_own_data.py", chosen)
        self.assertIn("ext/tests/test_history_extract.py", chosen)
        self.assertLess(len(chosen), len(tests) // 4)
        chosen, _ = self.cc.select(["scripts/ci-changed.py"], sources)
        self.assertEqual(chosen, ["scripts/tests/test_ci_changed.py"])
        # Tests that read modules by file name: the text lint and the launch parts.
        self.assertIn("ext/tests/test_plan_text_lint.py", self.cc.select(["ext/plan_tri.py"], sources)[0])
        self.assertIn("ext/tests/test_launch.py", self.cc.select(["ext/tool_answers.py"], sources)[0])


# A package of ext/ (ext/<pkg>/) and one of scripts/ (scripts/<pkg>/, run through a script that imports it).
PKG_SOURCES = {
    "ext/pkg/__init__.py": "from pkg.checks import run\nfrom pkg.fill import fill\n",
    "ext/pkg/checks.py": "def run():\n    pass\n",
    "ext/pkg/fill.py": "def fill():\n    pass\n",
    "ext/user.py": "import pkg\n",
    # A package that is a part of a facade (omega.py imports omega_pkg): the tests load the facade.
    "ext/omega.py": "import omega_pkg\n",
    "ext/omega_pkg/__init__.py": "X = 1\n",
    "ext/tests/test_pkg.py": "import pkg\n",
    "ext/tests/test_pkg_more.py": "from pkg.fill import fill\n",
    "ext/tests/test_user.py": "import user\n",
    "ext/tests/test_omega.py": "import omega\n",
    # Tests that read files as text: one names checks.py (another file of that name), one the package's file.
    "ext/tests/test_checks_text.py": "SCRIPT = 'scripts/ci-checks.py'\nRULES = 'rules.py'\nINIT = '__init__.py'\n",
    "ext/tests/test_reads_pkg.py": "TEXT = open('ext/pkg/fill.py').read()\n",
    "ext/tests/test_reads_old.py": "TEXT = open('ext/pkg.py').read()\n",
    "scripts/tests/test_tool.py": "NAME = 'ci-tool.py'\n",
    "scripts/tests/test_other.py": "NAME = 'other.py'\n",
    "scripts/toolpkg/__init__.py": "X = 1\n",
    "scripts/toolpkg/part.py": "Y = 2\n",
}
PKG_SCRIPTS = {
    "scripts/ci-tool.py": "import toolpkg\nimport tool_part\n",
    "scripts/other.py": "X = 1\n",
    "scripts/tool_part.py": "Z = 3\n",  # a module of scripts/ that a script imports, with no test of its own
}


class Packages(unittest.TestCase):
    """V1 item 5 of the 1.4.3 split: a file of a package counts as the package, not as its base name."""

    def setUp(self):
        self.cc = load()

    def chosen(self, *changed):
        return self.cc.select(list(changed), PKG_SOURCES, scripts=PKG_SCRIPTS)[0]

    def test_a_file_of_a_package_is_the_tests_of_the_package(self):
        want = ["ext/tests/test_pkg.py", "ext/tests/test_pkg_more.py", "ext/tests/test_reads_old.py",
                "ext/tests/test_reads_pkg.py"]  # fmt: skip
        for path in ("ext/pkg/checks.py", "ext/pkg/fill.py", "ext/pkg/__init__.py", "ext/pkg/new_part.py"):
            with self.subTest(path=path):
                # Not test_checks_text, which names checks.py, rules.py and __init__.py of other folders.
                self.assertEqual(self.chosen(path), want)

    def test_a_deleted_file_of_a_package_still_counts(self):
        chosen, notes = self.cc.select(["ext/pkg/gone.py"], PKG_SOURCES, scripts=PKG_SCRIPTS)
        self.assertIn("ext/tests/test_pkg.py", chosen)
        self.assertEqual(notes, ["ext/pkg/gone.py: 4 test module(s)"])

    def test_a_package_is_a_name_tests_load(self):
        # test_user imports user, which imports pkg: only direct loads count, as for a flat module.
        self.assertNotIn("ext/tests/test_user.py", self.chosen("ext/pkg/checks.py"))
        self.assertEqual(self.chosen("ext/user.py"), ["ext/tests/test_user.py"])

    def test_a_module_of_scripts_is_the_tests_of_the_scripts_that_import_it(self):
        chosen, notes = self.cc.select(["scripts/tool_part.py"], PKG_SOURCES, scripts=PKG_SCRIPTS)
        self.assertEqual(chosen, ["scripts/tests/test_tool.py"])  # test_tool names ci-tool.py, which imports it
        self.assertEqual(notes, ["scripts/tool_part.py: 1 test module(s)"])
        # A script nobody imports is only the tests that name it, and so is a file of the same name elsewhere.
        self.assertEqual(self.chosen("scripts/other.py"), ["scripts/tests/test_other.py"])
        self.assertEqual(self.chosen("docs/tool_part.py"), [])
        self.assertEqual(self.cc.select(["scripts/tool_part.py"], PKG_SOURCES)[0], [])  # no scripts given

    def test_the_repository_release_templates_runs_the_release_check_tests(self):
        chosen = self.cc.select(
            ["scripts/release_templates.py"], self.cc.read_sources(), scripts=self.cc.read_scripts()
        )[0]
        self.assertIn("scripts/tests/test_release_check.py", chosen)

    def test_a_package_that_is_a_part_of_a_facade_counts_as_the_facade(self):
        self.assertEqual(self.chosen("ext/omega_pkg/__init__.py"), ["ext/tests/test_omega.py"])

    def test_a_package_of_scripts_is_the_tests_of_the_scripts_that_import_it(self):
        self.assertEqual(self.chosen("scripts/toolpkg/part.py"), ["scripts/tests/test_tool.py"])
        self.assertEqual(self.chosen("scripts/toolpkg/__init__.py"), ["scripts/tests/test_tool.py"])

    def test_module_names(self):
        name = self.cc.module_name
        self.assertEqual(name("ext/plan_swim/checks.py"), "plan_swim")
        self.assertEqual(name("ext/plan_swim/sub/deep.py"), "plan_swim")
        self.assertEqual(name("scripts/cichecks/compose.py"), "cichecks")
        self.assertEqual(name("ext/plan_swim.py"), "plan_swim")
        self.assertEqual(name("ext/tests/test_x.py"), "test_x")
        # Not modules: the test folders' sub-folders (fixtures, fuzz targets), a script, a file of another type.
        for path in ("ext/tests/fuzz/fuzz_x.py", "scripts/tests/sub/x.py", "scripts/ci-checks.py", "ext/pkg/x.sql"):
            with self.subTest(path=path):
                self.assertIsNone(name(path))

    def test_the_repository_a_package_file_selects_what_the_flat_module_selects(self):
        # V1 item 5: ext/plan_swim/checks.py selected test_ci_checks and not test_plan_swim.
        src = self.cc.read_sources()
        for flat, files in (
            ("ext/plan_tri.py", ("checks.py", "fill.py", "__init__.py")),
            ("ext/compare_periods.py", ("rules.py", "text.py")),
            ("ext/plan_store.py", ("__init__.py", "base.py")),
        ):
            want = self.cc.select([flat], src)[0]
            for part in files:
                path = flat[:-3] + "/" + part
                with self.subTest(path=path):
                    self.assertEqual(self.cc.select([path], src)[0], want)
        swim = self.cc.select(["ext/plan_swim/checks.py"], src)[0]
        self.assertIn("ext/tests/test_plan_swim.py", swim)
        self.assertNotIn("scripts/tests/test_ci_checks.py", swim)


class CommandLine(unittest.TestCase):
    def test_an_unknown_base_is_exit_status_2_and_one_line(self):
        p = subprocess.run(
            [sys.executable, "-B", SCRIPT, "no-such-ref-for-ci-changed"], capture_output=True, text=True, check=False
        )
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertIn("ci-changed: git cannot name the change", p.stderr)

    def test_head_as_the_base_lists_paths_of_the_three_suites_only(self):
        p = subprocess.run([sys.executable, "-B", SCRIPT, "HEAD"], capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        for line in p.stdout.splitlines():
            self.assertRegex(line, r"^((ext/tests|scripts/tests|evals/tests)/test\w*\.py|lab)$")

    def test_ci_local_runs_the_chosen_modules_then_the_lint_steps(self):
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            text = f.read()
        mode = text[text.index('if [ "$CHANGED" = yes ]; then') : text.index('\nif have "$PY310"; then')]
        self.assertIn('chosen=$("$PY" -B scripts/ci-changed.py ${CHANGED_BASE:+"$CHANGED_BASE"}) || exit 2', mode)
        self.assertIn('tests_in_ext "$TEST_PY" "${ext_mods[@]}"', mode)
        self.assertIn('"$TEST_PY" -B -m unittest "${script_mods[@]}"', mode)
        self.assertLess(mode.index("tests-changed scripts/tests"), mode.index("\tlint_steps\n"))
        self.assertIn('\tquick_checks\n\tif [ "$lab" = yes ]; then lab_checks; fi\n\tlint_steps\n', mode)
        self.assertIn("lab) lab=yes ;;", mode)
        self.assertIn("exit 0\nfi\n", mode)  # nothing of the full run follows
        self.assertEqual(text.count("\nlint_steps\n"), 1)  # the full run still lints, once
        self.assertEqual(text.count("\nquick_checks\nlab_checks\n"), 1)  # and runs the same checks, the lab's whole

    def test_the_quick_checks_are_ci_s_own_commands(self):
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            local = f.read()
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            workflow = f.read()
        quick = local[local.index("\nquick_checks() {") : local.index("\nlab_checks() {")]
        lab = local[local.index("\nlab_checks() {") :].split("}\n", 1)[0]
        for body, command in (
            (quick, "scripts/ci-checks.py claims"),
            (quick, "scripts/ci-checks.py pin-drift"),
            (quick, "scripts/ci-checks.py version"),
            (quick, "scripts/ci-checks.py compose"),
            (quick, "lab/make_bundle.py --check"),
            (lab, "-m unittest discover -s lab"),
            (lab, "lab/testsets/check_testset.py"),
            (lab, "lab/cloud/make_run2_notebook.py --check"),
        ):
            with self.subTest(command=command):
                self.assertIn(f'"$PY" -B {command}\n', body)
                self.assertIn(f"python -B {command}\n", workflow)

    def test_ci_local_refuses_a_venv_on_another_python(self):
        # M2 of 1.4.2: a venv from before the move to 3.14 passed what CI failed; ci-local now stops first.
        with tempfile.TemporaryDirectory() as cache:
            bindir = os.path.join(cache, "venv-full", "bin")
            os.makedirs(bindir)
            fake = os.path.join(bindir, "python")
            with open(fake, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 3.12\n")
            os.chmod(fake, 0o755)
            env = dict(os.environ, CI_CACHE=cache)
            p = subprocess.run(
                ["bash", os.path.join(ROOT, "scripts", "ci-local.sh"), "--changed=HEAD"],
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=60,
            )
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("venv-full runs Python 3.12; the image and CI run 3.14", p.stderr)
        self.assertIn("run scripts/ci-local.sh --setup", p.stderr)
        self.assertNotIn("--- ", p.stdout)  # no step ran


class DefaultBase(unittest.TestCase):
    """Without BASE: the rc branch the work comes from, never a base that hides the change (made-up repository)."""

    def setUp(self):
        self.cc = load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        self.git("init", "-q", "-b", "main")
        self.commit("base.txt")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-b", "rc-1.0.0")
        self.commit("rc.txt")
        patcher = mock.patch.object(self.cc, "ROOT", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args):
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        subprocess.run(["git", "-C", self.repo, *identity, *args], check=True, capture_output=True)

    def write(self, name):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as f:
            f.write(name + "\n")

    def commit(self, name):
        self.write(name)
        self.git("add", name)
        self.git("commit", "-q", "-m", name)

    def changed(self):
        base, names, _ = self.cc.changed_files(None)
        return base.split(" ")[0], names

    def test_a_work_branch_is_compared_with_its_rc_branch(self):
        self.git("branch", "rc-0.9.0", "main")  # an older rc: farther away
        self.git("checkout", "-q", "-b", "ci/1.0.0")
        self.commit("work.txt")
        self.write("new.txt")
        self.assertEqual(self.changed(), ("rc-1.0.0", ["new.txt", "work.txt"]))

    def test_the_rc_branch_itself_is_compared_with_its_copy_on_origin_or_main(self):
        self.assertEqual(self.changed(), ("origin/main", ["rc.txt"]))
        self.git("update-ref", "refs/remotes/origin/rc-1.0.0", "HEAD")
        self.commit("more.txt")
        self.assertEqual(self.changed(), ("origin/rc-1.0.0", ["more.txt"]))

    def test_a_base_nothing_differs_from_gives_way_to_main(self):
        # Pushed, or merged into the rc branch, with nothing uncommitted: not an empty check that passes.
        self.git("update-ref", "refs/remotes/origin/rc-1.0.0", "HEAD")
        self.assertEqual(self.changed(), ("origin/main", ["rc.txt"]))

    def test_a_branch_from_main_and_a_detached_head(self):
        self.git("checkout", "-q", "-b", "fix", "main")
        self.commit("fix.txt")
        self.assertEqual(self.changed(), ("origin/main", ["fix.txt"]))
        self.git("checkout", "-q", "--detach", "rc-1.0.0")
        self.commit("loose.txt")
        self.assertEqual(self.changed(), ("rc-1.0.0", ["loose.txt"]))

    def test_a_named_base_is_taken_as_it_is(self):
        self.assertEqual(self.cc.changed_files("HEAD")[1], [])


class Lab(unittest.TestCase):
    LAB = {"lab/cases.py": "import omega\nimport test_beta\n", "lab/test_cases.py": "import cases\n"}

    def test_a_lab_file_or_a_module_the_lab_imports(self):
        cc = load()
        for path, want in (
            ("lab/README.md", True),
            ("lab/new.py", True),
            ("ext/omega.py", True),
            ("ext/omega_part.py", True),  # through omega
            ("ext/tests/test_beta.py", True),
            ("ext/beta.py", True),  # through the test module the lab borrows
            ("ext/alpha.py", False),
            ("docs/lab.md", False),
        ):
            with self.subTest(path=path):
                self.assertEqual(cc.lab_changed([path], SOURCES, self.LAB), want)

    def test_the_repository_every_file_of_the_bundle_counts(self):
        # 22 December 2026: a new file of daily_status was missing in the bundle's list, and only CI saw it.
        cc = load()
        sources, lab = cc.read_sources(), cc.read_lab()
        spec = importlib.util.spec_from_file_location("make_bundle", os.path.join(ROOT, "lab", "make_bundle.py"))
        bundle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bundle)
        found = cc.lab_imports({n for n in map(cc.module_name, sources) if n}, sources, lab)
        for name in bundle.ENGINE_FILES:
            path = f"ext/tests/{name}" if name.startswith("test_") else f"ext/{name}"
            with self.subTest(path=path):
                self.assertIn(cc.module_name(path), found)
        self.assertTrue(cc.lab_changed(["ext/daily_status/brand_new.py"], sources, lab))
        self.assertFalse(cc.lab_changed(["ext/setup_page.py", "README.md"], sources, lab))


class LocalPins(unittest.TestCase):
    """ci-local.sh stops when its venvs were built from other pins than the repository's."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = tmp.name

    def pins(self, mode):
        return subprocess.run(
            [sys.executable, "-B", os.path.join(ROOT, "scripts", "ci-checks.py"), "local-pins", self.cache, mode],
            capture_output=True,
            text=True,
            check=False,
        )

    def ci_local(self):
        """ci-local.sh --changed with a venv that says it runs the image's Python; it must stop before any step."""
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            minor = re.search(r"^FROM python:(\d+\.\d+)\.", f.read(), re.M).group(1)
        fake = os.path.join(self.cache, "venv-full", "bin", "python")
        os.makedirs(os.path.dirname(fake), exist_ok=True)
        with open(fake, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\necho {minor}\n")
        os.chmod(fake, 0o755)
        return subprocess.run(
            ["bash", os.path.join(ROOT, "scripts", "ci-local.sh"), "--changed=no-such-ref-for-ci-local"],
            capture_output=True,
            text=True,
            check=False,
            env=dict(os.environ, CI_CACHE=self.cache),
            timeout=60,
        )

    def test_written_then_checked(self):
        self.assertEqual(self.pins("--write").returncode, 0)
        p = self.pins("--check")
        self.assertEqual((p.returncode, p.stdout), (0, "ci-checks: local-pins: PASS\n"), p.stderr)

    def test_ci_local_goes_on_with_the_same_pins_and_stops_with_others(self):
        self.pins("--write")
        self.assertIn("ci-changed: git cannot name the change", self.ci_local().stderr)  # past the pin check
        path = os.path.join(self.cache, "pins.json")
        with open(path, encoding="utf-8") as f:
            built = json.load(f)
        for name in ("constraints.txt", "evals/requirements.txt", "the Dockerfile's GARMIN_MCP_* lines"):
            with self.subTest(name=name):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({**built, name: "0" * 64}, f)
                p = self.ci_local()
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn(f"local-pins: {name} changed since the venvs were built", p.stderr)
                self.assertIn("run scripts/ci-local.sh --setup", p.stderr)
                self.assertNotIn("--- ", p.stdout)

    def test_no_file_or_a_broken_one_stops_too(self):
        for content in (None, "{", "[]"):
            with self.subTest(content=content):
                if content is not None:
                    with open(os.path.join(self.cache, "pins.json"), "w", encoding="utf-8") as f:
                        f.write(content)
                p = self.ci_local()
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn("nothing says which pins the venvs hold", p.stderr)

    def test_every_file_setup_installs_from_is_covered(self):
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            text = f.read()
        setup = text[text.index('if [ "$SETUP" = yes ]; then') :].split("\nfi\n", 1)[0]
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        self.addCleanup(sys.path.remove, os.path.join(ROOT, "scripts"))
        from cichecks.install import CONSTRAINTS_IN_IMAGE, dockerfile_copies
        from cichecks.localpins import PIN_FILES

        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            copies = dockerfile_copies(f.read())
        image = {os.path.relpath(p, ROOT) for p in copies.values() if p.endswith(".txt")}
        self.assertIn(CONSTRAINTS_IN_IMAGE, copies)
        named = set(re.findall(r"-r (\S+\.txt)", setup))
        self.assertGreaterEqual(len(named), 4)
        self.assertLessEqual(named | {f for f in image if "requirements" in f or f == "constraints.txt"}, {*PIN_FILES})
        self.assertIn('rm -rf "$FULL" "$TOOLS" "$EVALS" "$HISTORYV" "$CACHE/pins.json"', setup)
        self.assertLess(setup.index("scripts/ci-tools.sh"), setup.index('local-pins "$CACHE" --write'))


class EvalTests(unittest.TestCase):
    """scripts/ci-eval-tests.py (R4-7 of 1.4.2): an eval test may skip only when it is listed."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "ci_eval_tests", os.path.join(ROOT, "scripts", "ci-eval-tests.py")
        )
        self.et = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.et)

    def test_only_listed_skips_pass(self):
        listed = next(iter(self.et.ALLOWED))
        self.assertEqual(self.et.disallowed([listed]), [])
        upstream = ("evals.tests.test_harness.Served.test_x", "needs upstream garmin_mcp")
        self.assertEqual(self.et.disallowed([listed, upstream]), [upstream])
        # The same test with another reason (a HAVE_* flag gone False) is not the listed skip.
        self.assertEqual(self.et.disallowed([(listed[0], "needs mcp")]), [(listed[0], "needs mcp")])

    def test_ci_and_ci_local_run_the_eval_tests_through_it(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            workflow = f.read()
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            local = f.read()
        self.assertIn('"$py" -B scripts/ci-eval-tests.py', workflow)
        self.assertNotIn("discover -s evals/tests", workflow)
        self.assertIn('"$EVALS/bin/python" -B scripts/ci-eval-tests.py ||', local)
        self.assertIn('scripts/ci-eval-tests.py "${eval_mods[@]}"', local)
        # R4-2: the forms end to end runs in CI's full job and in ci-local.
        self.assertIn("run: python -B scripts/e2e-skills-forms.py", workflow)
        self.assertIn("step e2e-skills-forms", local)


if __name__ == "__main__":
    unittest.main()
