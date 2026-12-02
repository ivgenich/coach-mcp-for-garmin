"""Tests for scripts/ci-changed.py (the test modules a change touches), ci-local.sh's --changed mode, and
.git-blame-ignore-revs (every commit it lists changes no code).

Standard library only. select() and loads() run on made-up sources; one test reads the repository's own.
"""
import ast
import importlib.util
import os
import re
import subprocess
import sys
import unittest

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
    "ext/test_alpha.py": "import alpha\n",
    "ext/test_alpha_edges.py": "from alpha import thing\n",
    "ext/test_beta.py": "import beta as b\n",
    "ext/test_gamma.py": "import importlib\nG = importlib.import_module('gamma')\n# alpha is only a word here\n",
    "ext/test_files.py": "TEXT = open('compose.yaml').read() + open('docs/guide.md').read()\nDIR = 'fixtures'\n",
    "scripts/tests/test_tool.py": "import test_files as fixtures_of\nNAME = 'ci-tool.py'\n",
    "ext/test_lint.py": "MODULES = ('beta.py',)\n# alpha_beta.py is another name\n",
    "ext/test_old.py": "import retired\n",
}


class Select(unittest.TestCase):
    def setUp(self):
        self.cc = load()

    def chosen(self, *changed):
        return self.cc.select(list(changed), SOURCES)[0]

    def test_a_test_module_is_itself_and_the_tests_that_load_it(self):
        self.assertEqual(self.chosen("ext/test_beta.py"), ["ext/test_beta.py"])
        self.assertEqual(self.chosen("ext/test_files.py"), ["ext/test_files.py", "scripts/tests/test_tool.py"])

    def test_a_module_is_the_tests_that_load_it_and_the_tests_named_after_it(self):
        self.assertEqual(self.chosen("ext/alpha.py"), ["ext/test_alpha.py", "ext/test_alpha_edges.py"])
        # A load by name counts; a word in a comment does not.
        self.assertEqual(self.chosen("ext/gamma.py"), ["ext/test_gamma.py"])

    def test_a_module_is_also_the_tests_that_name_its_file(self):
        # test_lint reads beta.py as text; alpha_beta.py inside it is not beta.py.
        self.assertEqual(self.chosen("ext/beta.py"), ["ext/test_beta.py", "ext/test_lint.py"])
        self.assertEqual(self.chosen("ext/alpha_beta.py"), ["ext/test_lint.py"])
        self.assertEqual(self.chosen("ext/gamma.py"), ["ext/test_gamma.py"])

    def test_a_deleted_module_is_the_tests_that_still_load_it(self):
        # ext/retired.py is gone from the sources; test_old still imports it.
        chosen, notes = self.cc.select(["ext/retired.py", "scripts/tests/gone.py"], SOURCES)
        self.assertEqual(chosen, ["ext/test_old.py"])
        self.assertEqual(notes, ["ext/retired.py: 1 test module(s)", "scripts/tests/gone.py: no test loads or names it"])

    def test_only_direct_loads_count(self):
        # alpha loads beta, but test_alpha does not: it is left to the full run.
        self.assertNotIn("ext/test_alpha.py", self.chosen("ext/beta.py"))

    def test_another_file_is_the_tests_that_name_it_else_its_folder(self):
        self.assertEqual(self.chosen("compose.yaml"), ["ext/test_files.py"])
        self.assertEqual(self.chosen("docs/guide.md"), ["ext/test_files.py"])
        self.assertEqual(self.chosen("scripts/ci-tool.py"), ["scripts/tests/test_tool.py"])
        self.assertEqual(self.chosen("ext/fixtures/day.json"), ["ext/test_files.py"])
        # A top-level folder's name ("fixtures" here, "scripts" or "ext" in the repository) selects nothing.
        self.assertEqual(self.chosen("fixtures/day.json"), [])

    def test_a_file_no_test_names_selects_nothing_and_says_so(self):
        chosen, notes = self.cc.select(["LICENSE", "ext/alpha.py", "ext/delta.py"], SOURCES)
        self.assertEqual(chosen, ["ext/test_alpha.py", "ext/test_alpha_edges.py"])
        self.assertEqual(notes, ["LICENSE: no test names it", "ext/alpha.py: 2 test module(s)",
                                 "ext/delta.py: no test loads or names it"])

    def test_a_file_that_does_not_parse_loads_everything(self):
        self.assertEqual(self.cc.loads("def (:\n", {"alpha", "beta"}), {"alpha", "beta"})

    def test_the_repository_a_module_selects_its_own_tests_and_far_from_all(self):
        sources = self.cc.read_sources()
        tests = [p for p in sources if os.path.basename(p).startswith("test")]
        chosen, _ = self.cc.select(["ext/own_data.py", "ext/history_extract.py"], sources)
        self.assertIn("ext/test_own_data.py", chosen)
        self.assertIn("ext/test_history_extract.py", chosen)
        self.assertLess(len(chosen), len(tests) // 4)
        chosen, _ = self.cc.select(["scripts/ci-changed.py"], sources)
        self.assertEqual(chosen, ["scripts/tests/test_ci_changed.py"])
        # Tests that read modules by file name: the text lint and the launch parts.
        self.assertIn("ext/test_plan_text_lint.py", self.cc.select(["ext/plan_swim.py"], sources)[0])
        self.assertIn("ext/test_launch.py", self.cc.select(["ext/tool_answers.py"], sources)[0])


class CommandLine(unittest.TestCase):
    def test_an_unknown_base_is_exit_status_2_and_one_line(self):
        p = subprocess.run([sys.executable, "-B", SCRIPT, "no-such-ref-for-ci-changed"], capture_output=True,
                           text=True, check=False)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertIn("ci-changed: git cannot name the change", p.stderr)

    def test_head_as_the_base_lists_paths_of_the_two_suites_only(self):
        p = subprocess.run([sys.executable, "-B", SCRIPT, "HEAD"], capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        for line in p.stdout.splitlines():
            self.assertRegex(line, r"^(ext|scripts/tests)/test\w*\.py$")

    def test_ci_local_runs_the_chosen_modules_then_the_lint_steps(self):
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            text = f.read()
        mode = text[text.index('if [ "$CHANGED" = yes ]; then'):text.index('\nif have "$PY310"; then')]
        self.assertIn('chosen=$("$PY" -B scripts/ci-changed.py ${CHANGED_BASE:+"$CHANGED_BASE"}) || exit 2', mode)
        self.assertIn('tests_in_ext "$TEST_PY" "${ext_mods[@]}"', mode)
        self.assertIn('"$TEST_PY" -B -m unittest "${script_mods[@]}"', mode)
        self.assertLess(mode.index("tests-changed scripts/tests"), mode.index("\tlint_steps\n"))
        self.assertIn("exit 0\nfi\n", mode)  # nothing of the full run follows
        self.assertEqual(text.count("\nlint_steps\n"), 1)  # the full run still lints, once


def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, check=False)


class BlameIgnoreRevs(unittest.TestCase):
    """Each listed commit is formatting only: Python files with the same syntax tree, or white space alone."""

    def setUp(self):
        with open(os.path.join(ROOT, ".git-blame-ignore-revs"), encoding="utf-8") as f:
            self.revs = [line.strip() for line in f if line.strip() and not line.startswith("#")]

    def formatting_only(self, rev):
        if git("diff", "-w", "--quiet", f"{rev}^", rev).returncode == 0:
            return True
        for line in git("diff-tree", "--no-commit-id", "-r", "--name-status", rev).stdout.splitlines():
            status, path = line.split("\t", 1)
            if status != "M" or not path.endswith(".py"):
                return False
            before, after = (git("show", f"{r}:{path}").stdout for r in (f"{rev}^", rev))
            if ast.dump(ast.parse(before)) != ast.dump(ast.parse(after)):
                return False
        return True

    def test_full_ids_one_a_line_and_none_twice(self):
        self.assertTrue(self.revs)
        for rev in self.revs:
            self.assertTrue(re.fullmatch(r"[0-9a-f]{40}", rev), rev)
        self.assertEqual(len(set(self.revs)), len(self.revs))

    def test_every_listed_commit_changes_no_code(self):
        # A shallow clone (CI's checkout) or an export without .git holds no history: there the listed
        # commits cannot be read, and only the ones that are present are checked.
        whole = git("rev-parse", "--is-shallow-repository").stdout.strip() == "false"
        for rev in self.revs:
            with self.subTest(rev=rev):
                present = git("cat-file", "-e", f"{rev}^{{commit}}").returncode == 0
                if whole:
                    self.assertTrue(present, "not a commit of this repository (rebased or squashed away?): remove it")
                if present:
                    self.assertTrue(self.formatting_only(rev), "this commit changes code")

    def test_the_check_tells_a_code_change_from_a_comment(self):
        if git("rev-parse", "-q", "--verify", "HEAD^").returncode != 0:
            return  # one commit only: nothing to compare
        code = [r for r in git("rev-list", "--no-merges", "-n", "40", "HEAD").stdout.split()
                if r not in self.revs and git("rev-parse", "-q", "--verify", f"{r}^").returncode == 0]
        self.assertTrue(any(not self.formatting_only(r) for r in code[:10]) or not code)


if __name__ == "__main__":
    unittest.main()
