"""Tests for scripts/ci-structure.py size: the 800-line rule of AGENTS.md "Small files".

The rules run on a throwaway git tree; the checked-in table runs on the real one. Standard library only.
"""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPT = os.path.join(ROOT, "scripts", "ci-structure.py")


def load():
    spec = importlib.util.spec_from_file_location("ci_structure", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Size(unittest.TestCase):
    def setUp(self):
        self.cs = load()
        self.tmp = tempfile.mkdtemp(prefix="ci-structure-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        subprocess.run(["git", "init", "-q", self.tmp], check=True)
        self.table = {
            "limit": 10,
            "exempt": {"vendor/": "upstream", "CHANGELOG.md": "grows", "docs/ref.md": "reference"},
            "over": {"big.py": 20},
        }
        self.save()
        self.write("big.py", 20)
        self.write("small.py", 5)

    def save(self):
        os.makedirs(os.path.join(self.tmp, "scripts"), exist_ok=True)
        with open(os.path.join(self.tmp, "scripts", "ci-structure.json"), "w", encoding="utf-8") as f:
            json.dump(self.table, f)

    def saved(self):
        with open(os.path.join(self.tmp, "scripts", "ci-structure.json"), encoding="utf-8") as f:
            return json.load(f)

    def write(self, rel, lines):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("x = 1\n" * lines)

    def run_size(self, *flags):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = self.cs.main(["size", *flags], root=self.tmp)
        return rc, out.getvalue()

    def test_the_tree_as_recorded_passes(self):
        rc, out = self.run_size()
        self.assertEqual(rc, 0, out)
        self.assertIn("PASS", out)
        self.assertNotIn("note:", out)

    def test_a_new_file_over_the_limit_fails_also_before_it_is_committed(self):
        for rel in ("new.py", "tools/new.sh", "docs/new.md"):
            with self.subTest(rel=rel):
                self.write(rel, 11)
                rc, out = self.run_size()
                self.assertEqual(rc, 1, out)
                self.assertIn(f"{rel}: 11 lines, over the limit (10): a new file over the limit", out)
                os.remove(os.path.join(self.tmp, rel))

    def test_a_file_at_the_limit_and_other_types_pass(self):
        self.write("edge.py", 10)
        self.write("data.json", 50)
        self.write("notes.txt", 50)
        rc, out = self.run_size()
        self.assertEqual(rc, 0, out)

    def test_a_listed_file_that_grew_fails(self):
        self.write("big.py", 23)
        rc, out = self.run_size()
        self.assertEqual(rc, 1, out)
        self.assertIn("big.py: 23 lines, recorded 20: grew by 3", out)

    def test_a_listed_file_that_shrank_passes_with_a_note(self):
        self.write("big.py", 15)
        rc, out = self.run_size()
        self.assertEqual(rc, 0, out)
        self.assertIn("note: big.py: 15 lines, recorded 20: the number can be lowered", out)

    def test_a_listed_file_now_under_the_limit_or_gone_is_noted(self):
        self.write("big.py", 8)
        rc, out = self.run_size()
        self.assertEqual(rc, 0, out)
        self.assertIn("note: big.py: 8 lines, at or under the limit (10): take it off the table", out)
        os.remove(os.path.join(self.tmp, "big.py"))
        rc, out = self.run_size()
        self.assertEqual(rc, 0, out)
        self.assertIn("note: big.py: gone; take it off the table", out)

    def test_exempt_paths_and_ignored_files_are_left_out(self):
        self.write("vendor/up.py", 50)
        self.write("CHANGELOG.md", 50)
        self.write("docs/ref.md", 50)
        self.write("build/out.py", 50)
        with open(os.path.join(self.tmp, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("build/\n")
        rc, out = self.run_size()
        self.assertEqual(rc, 0, out)
        # docs/ref.md is a file entry, not a folder: docs/ref.md.bak or docs/refx.md still count.
        self.write("docs/refx.md", 50)
        rc, out = self.run_size()
        self.assertEqual(rc, 1, out)
        self.assertIn("docs/refx.md: 50 lines", out)

    def test_an_exempt_file_on_the_list_fails(self):
        self.table["over"]["vendor/up.py"] = 50
        self.save()
        self.write("vendor/up.py", 50)
        rc, out = self.run_size()
        self.assertEqual(rc, 1, out)
        self.assertIn('vendor/up.py: listed in "over" but exempt', out)

    def test_update_lowers_and_removes_but_never_raises_or_adds(self):
        self.table["over"].update({"shrunk.py": 30, "under.py": 30, "gone.py": 30})
        self.save()
        self.write("shrunk.py", 12)
        self.write("under.py", 9)
        self.write("big.py", 25)
        self.write("new.py", 40)
        rc, out = self.run_size("--update")
        self.assertEqual(rc, 1, out)  # big.py grew and new.py is new: still failures
        self.assertEqual(self.saved()["over"], {"big.py": 20, "shrunk.py": 12})
        self.assertEqual(self.saved()["exempt"], self.table["exempt"])
        self.assertIn("grew by 5", out)
        self.assertIn("new.py: 40 lines", out)

    def test_init_writes_every_file_over_the_limit(self):
        self.write("big.py", 25)
        self.write("new.py", 40)
        self.write("vendor/up.py", 50)
        rc, out = self.run_size("--init")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.saved()["over"], {"big.py": 25, "new.py": 40})

    def test_a_bad_table_stops_with_status_2(self):
        for table in (
            [],
            {"limit": "800", "exempt": {}, "over": {}},
            {"limit": 800, "exempt": [], "over": {}},
            {"limit": 800, "exempt": {}, "over": {"a.py": True}},
        ):
            with self.subTest(table=table):
                self.table = table
                self.save()
                rc, out = self.run_size()
                self.assertEqual(rc, 2, out)
                self.assertIn("ci-structure.json", out)

    def test_lines_are_counted_as_wc_counts_them_plus_a_last_unended_line(self):
        path = os.path.join(self.tmp, "f.py")
        for data, want in ((b"", 0), (b"a\n", 1), (b"a\nb", 2), (b"a\r\nb\r\n", 2), (b"a\x0bb\xe2\x80\xa8c\n", 1)):
            with self.subTest(data=data):
                with open(path, "wb") as f:
                    f.write(data)
                self.assertEqual(self.cs.count_lines(path), want)


class TheRealTree(unittest.TestCase):
    def test_the_checked_in_table_passes_on_the_tree(self):
        r = subprocess.run([sys.executable, "-B", SCRIPT, "size"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS", r.stdout)

    def test_the_table_lists_only_paths_that_exist_and_the_rule_of_agents_md(self):
        with open(os.path.join(ROOT, "scripts", "ci-structure.json"), encoding="utf-8") as f:
            table = json.load(f)
        self.assertEqual(table["limit"], 800)
        for rel in table["exempt"]:
            self.assertTrue(os.path.exists(os.path.join(ROOT, rel)), rel)
        for rel, lines in table["over"].items():
            self.assertGreater(lines, 800, rel)
        with open(os.path.join(ROOT, "AGENTS.md"), encoding="utf-8") as f:
            agents = f.read()
        self.assertTrue("under 800 lines" in agents, "AGENTS.md no longer states the limit")
        self.assertTrue("scripts/ci-structure.py size" in agents, "AGENTS.md no longer names the guard")
        for rel in (
            "vendor/",
            "evals/baselines/",
            "CHANGELOG.md",
            "docs/training-plan.md",
            "docs/evals.md",
            "docs/maintenance.md",
        ):
            self.assertIn(rel, table["exempt"])

    def test_ci_and_the_local_run_both_run_the_guard(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            ci = f.read()
        self.assertIn("        run: python -B scripts/ci-structure.py size\n", ci)
        # In the lint job, after the ruff size ratchet.
        lint = ci.index("\n  lint:\n")
        self.assertLess(lint, ci.index("scripts/ci-checks.py complexity\n"), "the ratchet step moved")
        self.assertLess(ci.index("scripts/ci-checks.py complexity\n"), ci.index("scripts/ci-structure.py size\n"))
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            local = f.read()
        lint_steps = local[local.index("\nlint_steps() {") :]
        lint_steps = lint_steps[: lint_steps.index("\n}\n")]
        self.assertIn('step file-size "$(any_python)" -B scripts/ci-structure.py size\n', lint_steps)


if __name__ == "__main__":
    unittest.main()
