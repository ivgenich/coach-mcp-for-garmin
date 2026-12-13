"""Tests for scripts/split-check.py (the proof that a split only moved code) and scripts/split_served.py.

Standard library only. moves and test-ids run as commands in a throwaway git repository with a copy of the
script; the snapshot comparisons run on made-up snapshots. The served and modules snapshots need the venvs
(mcp 2.x, upstream garmin-mcp): their real runs are the lanes' proof steps, not these tests.
"""

import datetime as dt
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "split-check.py")
IDENT = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


A_PY = '''\
"""Module a."""

import os

LIMIT = 3


def keep(x):
    return x + LIMIT


def mover(x):
    """Moves to b.py."""
    return os.path.join("a", str(x))


class Thing(Exception):
    pass
'''


class Repo:
    """A throwaway git repository holding a copy of split-check.py and ext/a.py."""

    def __init__(self, files=None):
        self.dir = tempfile.mkdtemp(prefix="split-check-test-")
        os.makedirs(os.path.join(self.dir, "scripts"))
        shutil.copy(SCRIPT, os.path.join(self.dir, "scripts", "split-check.py"))
        self.git("init", "-q")
        self.write("ext/a.py", A_PY)
        for path, text in (files or {}).items():
            self.write(path, text)
        self.commit("base")
        self.git("tag", "base")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.dir, *args], check=True, capture_output=True, text=True).stdout

    def read(self, path):
        with open(os.path.join(self.dir, path), encoding="utf-8") as f:
            return f.read()

    def write(self, path, text):
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))

    def commit(self, message):
        self.git("add", "-A")
        self.git(*IDENT, "commit", "-q", "-m", message)

    def run(self, *args):
        script = os.path.join(self.dir, "scripts", "split-check.py")
        return subprocess.run([sys.executable, "-B", script, *args], capture_output=True, text=True, check=False)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def move_mover(repo, body='    return os.path.join("a", str(x))\n'):
    """ext/a.py loses mover() and imports it from ext/b.py, which holds it (with BODY)."""
    repo.write("ext/a.py", A_PY.replace(A_PY[A_PY.index("def mover") : A_PY.index("class Thing")], ""))
    repo.write("ext/a.py", "from b import mover as mover\n" + repo.read("ext/a.py"))
    repo.write("ext/b.py", f'"""Module b."""\n\nimport os\n\n\ndef mover(x):\n    """Moves to b.py."""\n{body}')


class Moves(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)

    def test_a_moved_function_passes(self):
        move_mover(self.repo)
        p = self.repo.run("moves", "base")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("1 moved, 0 changed, 0 lost, 0 new PASS", p.stdout)
        self.assertIn("moved: mover (12): ext/a.py -> ext/b.py", p.stdout)

    def test_an_edited_moved_function_fails_and_shows_the_change(self):
        move_mover(self.repo, body='    return os.path.join("b", str(x))\n')
        p = self.repo.run("moves", "base")
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("0 moved, 1 changed, 0 lost", p.stdout)
        self.assertIn("changed: mover: ext/a.py:12 -> ext/b.py:6", p.stdout)
        self.assertIn("-    return os.path.join('a', str(x))", p.stdout)

    def test_a_lost_definition_fails(self):
        self.repo.write("ext/a.py", A_PY.replace("LIMIT = 3\n", ""))
        p = self.repo.run("moves", "base")
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("lost: LIMIT: ext/a.py:5", p.stdout)

    def test_imports_docstrings_all_and_aliases_are_free_a_new_def_is_a_note(self):
        self.repo.write(
            "ext/a.py",
            A_PY.replace('"""Module a."""', '"""Module a, reworded."""\n\nimport sys')
            + "\n__all__ = ['keep']\nalias = os.path.join\n\nif False:\n    import json\n\n\ndef extra():\n    pass\n",
        )
        p = self.repo.run("moves", "base")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("0 moved, 0 changed, 0 lost, 1 new PASS", p.stdout)
        self.assertIn("new: extra: ext/a.py:", p.stdout)

    def test_each_checks_move_commits_only_and_fails_new_code_in_one(self):
        move_mover(self.repo)
        self.repo.commit("Move: mover to b.py")
        self.repo.write("ext/b.py", self.repo.read("ext/b.py") + "\n\ndef helper():\n    pass\n")
        self.repo.commit("helper: a new function, not a move")
        p = self.repo.run("moves", "base", "--each")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("moves --each: 1 Move: commit(s)", p.stdout)
        self.repo.write("ext/b.py", self.repo.read("ext/b.py") + "\n\ndef sneaked():\n    pass\n")
        self.repo.commit("Move: and something new")
        p = self.repo.run("moves", "base", "--each")
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("new: sneaked: ext/b.py", p.stdout)

    def test_each_fails_when_no_commit_of_the_range_is_a_move(self):
        # R3 #6: after a squash, or with subjects spelled otherwise, nothing is checked: that is no proof.
        move_mover(self.repo)
        self.repo.commit("mover goes to b.py")
        p = self.repo.run("moves", "base", "--each")
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn('moves --each: no commit of base..HEAD starts "Move:": nothing checked, FAIL', p.stdout)

    def test_rev_compares_two_commits_and_an_unknown_base_cannot_run(self):
        move_mover(self.repo, body="    return 0\n")
        self.repo.commit("edit")
        move_mover(self.repo)  # the working tree is a clean move again; the commit is not
        self.assertEqual(self.repo.run("moves", "base").returncode, 0)
        self.assertEqual(self.repo.run("moves", "base", "--rev", "HEAD").returncode, 1)
        p = self.repo.run("moves", "no-such-ref")
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("cannot run", p.stdout)


TEST_X = """\
import unittest


class One(unittest.TestCase):
    def test_a(self):
        pass

    def test_b(self):
        pass
"""


class TestIds(unittest.TestCase):
    def setUp(self):
        self.repo = Repo({"ext/tests/test_x.py": TEST_X, "scripts/tests/test_s.py": TEST_X})
        self.addCleanup(self.repo.close)
        self.snap = os.path.join(self.repo.dir, "ids.json")

    def ids(self, *args):
        return self.repo.run("test-ids", *args, "--python", sys.executable)

    def test_a_moved_class_passes_a_removed_or_doubled_test_fails(self):
        self.assertEqual(self.ids("--save", self.snap).returncode, 0)
        # One moves to test_x_more.py: same Class.test ids, another module.
        self.repo.write("ext/tests/test_x_more.py", TEST_X)
        os.remove(os.path.join(self.repo.dir, "ext/tests/test_x.py"))
        p = self.ids("--compare", self.snap)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("2 test(s) moved to another module", p.stdout)
        # A removed test.
        self.repo.write("ext/tests/test_x_more.py", TEST_X.replace("    def test_b(self):\n        pass\n", ""))
        p = self.ids("--compare", self.snap)
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("ext/tests: lost One.test_b x1", p.stdout)
        # A doubled class (left in both modules).
        self.repo.write("ext/tests/test_x_more.py", TEST_X)
        self.repo.write("ext/tests/test_x.py", TEST_X)
        p = self.ids("--compare", self.snap)
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("ext/tests: new or doubled One.test_a x1", p.stdout)

    def test_a_module_that_does_not_import_fails(self):
        self.repo.write("scripts/tests/test_broken.py", "import no_such_module_for_split_check\n")
        p = self.ids("--save", self.snap)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("scripts/tests: does not load", p.stdout)
        self.assertFalse(os.path.exists(self.snap))

    def test_rev_reads_a_commit_not_the_tree(self):
        self.assertEqual(self.ids("--rev", "base", "--save", self.snap).returncode, 0)
        os.remove(os.path.join(self.repo.dir, "ext/tests/test_x.py"))
        self.assertEqual(self.ids("--rev", "base", "--compare", self.snap).returncode, 0)
        self.assertEqual(self.ids("--compare", self.snap).returncode, 1)


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.sc = load("split_check", SCRIPT)

    def test_served_compare_names_what_changed(self):
        tool = {"name": "get_daily_status", "description": "Daily.", "input_schema": {"type": "object"}}
        before = {
            "tools": {"full": [tool]},
            "instructions": {"full": "abc"},
            "answers": {"full/daily/get_daily_status": {"sha256": "1", "text": '{"level":"green"}', "error": False}},
        }
        self.assertEqual(self.sc.compare_served(before, json.loads(json.dumps(before))), [])
        after = json.loads(json.dumps(before))
        after["tools"]["full"][0]["description"] = "Daily, reworded."
        after["answers"]["full/daily/get_daily_status"] = {"sha256": "2", "text": '{"level":"amber"}', "error": False}
        after["instructions"]["full"] = "abd"
        problems = self.sc.compare_served(before, after)
        self.assertEqual(problems[0], "tools/list full: get_daily_status: description changed")
        self.assertEqual(problems[1], "instructions full: changed")
        self.assertTrue(problems[2].startswith("answer full/daily/get_daily_status: differs at character 10"))

    def test_masks_take_out_what_changes_run_to_run_only(self):
        text = '{"plan_id":"0123456789abcdef0123456789abcdef","commit":{"token":"x.y-z","expires_at":"2026-12-13T13:07:41+00:00"},"ms":12,"km":12}'
        self.assertEqual(
            self.sc.mask(text),
            '{"plan_id":"<hex>","commit":{"token":"<token>","expires_at":"<wall clock>"},"ms":0,"km":12}',
        )

    def test_modules_compare_names_a_class_whose_module_changed(self):
        before = {"classes": ["plan_store.StoreError", "plan_store.PlanNotFound"]}
        after = {"classes": ["plan_store.base.StoreError", "plan_store.PlanNotFound", "plan_store.New"]}
        self.assertEqual(
            self.sc.compare_modules(before, after),
            ["plan_store.StoreError is now plan_store.base.StoreError (log lines name it)", "plan_store.New is new"],
        )
        self.assertEqual(self.sc.compare_modules(before, before), [])

    def test_ext_exceptions_keep_a_class_named_after_a_module_that_is_gone(self):
        # plan_engine.rules.PlanError keeps __module__ "plan_engine_core" (its log lines) after the module left.
        with tempfile.TemporaryDirectory() as ext:
            with open(os.path.join(ext, "split_check_new.py"), "w", encoding="utf-8") as f:
                f.write(
                    "class Kept(ValueError):\n    __module__ = 'split_check_gone'\n\n\n"
                    "class Plain(Exception):\n    pass\n"
                )
            sys.path.insert(0, ext)
            try:
                module = importlib.import_module("split_check_new")
                found = self.sc.ext_exceptions(ext, [module])
            finally:
                sys.path.remove(ext)
                sys.modules.pop("split_check_new", None)
        self.assertIn("split_check_gone.Kept", found)
        self.assertIn("split_check_new.Plain", found)

    def test_ext_module_names_walk_packages_and_leave_the_tests_out(self):
        with tempfile.TemporaryDirectory() as ext:
            for path in ("a.py", "pkg/__init__.py", "pkg/sub.py", "pkg/inner/__init__.py", "pkg/inner/x.py",
                         "tests/test_a.py", "notpkg/y.py"):  # fmt: skip
                os.makedirs(os.path.dirname(os.path.join(ext, path)), exist_ok=True)
                open(os.path.join(ext, path), "w").close()
            self.assertEqual(self.sc.ext_module_names(ext), ["a", "pkg", "pkg.sub", "pkg.inner", "pkg.inner.x"])


class Served(unittest.TestCase):
    def setUp(self):
        self.ss = load("split_served", os.path.join(ROOT, "scripts", "split_served.py"))

    def test_every_golden_plan_gives_arguments_in_the_plan_worlds_week(self):
        calls = self.ss.golden_calls(ROOT)
        goldens = [f for f in os.listdir(os.path.join(ROOT, "ext", "tests", "fixtures", "plan")) if f.startswith("g")]
        self.assertEqual(len(calls), 3 * len(goldens))
        with open(os.path.join(ROOT, "ext", "tests", "fixtures", "plan", "g1.json"), encoding="utf-8") as f:
            g1 = json.load(f)["plan"]
        args = self.ss.plan_args(g1)
        # Moved by whole weeks: the weekday stays, and the plan starts in the plan world's week.
        old, new = dt.date.fromisoformat(g1["inputs"]["race_date"]), dt.date.fromisoformat(args["race_date"])
        self.assertEqual((old - new).days % 7, 0)
        self.assertEqual(args["goal_time"], "3:52:00")
        self.assertEqual(args["run_days"], "tue,wed,thu,sat,sun")
        self.assertEqual(args["b_races"], f"{(dt.date(2028, 1, 28) - (old - new)).isoformat()}:tri_half")
        self.assertNotIn("long_share", args)

    def test_a_call_names_an_earlier_answer(self):
        answers = {"g1_preview": {"stored": {"plan_id": "abc"}}}
        self.assertEqual(self.ss._resolve({"plan_id": "$g1_preview.stored.plan_id"}, answers), {"plan_id": "abc"})
        self.assertEqual(self.ss._resolve({"plan_id": "$gone.stored.plan_id"}, answers), {"plan_id": ""})


if __name__ == "__main__":
    unittest.main()
