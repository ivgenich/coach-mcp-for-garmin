"""Tests for scripts/ci-structure.py size and imports: the 800-line rule and the import direction of AGENTS.md
"Small files".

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


class Imports(unittest.TestCase):
    """imports: module-level imports go to the same layer or a lower one (1.4.3, P3's design)."""

    def setUp(self):
        self.cs = load()
        self.tmp = tempfile.mkdtemp(prefix="ci-structure-imports-")
        self.addCleanup(shutil.rmtree, self.tmp)
        subprocess.run(["git", "init", "-q", self.tmp], check=True)
        self.table = {
            "limit": 800,
            "exempt": {},
            "over": {},
            "layers": [
                {"name": "core", "modules": ["base", "util"]},
                {"name": "rules", "modules": ["rules", "pkg"]},
                {"name": "tools", "modules": ["tools"]},
            ],
            "lazy_upward": [],
            "packages": {},
        }
        self.write("ext/base.py", "import os\n")
        self.write("ext/util.py", "import base\n")
        self.write("ext/rules.py", "import base\nfrom util import x\n")
        self.write("ext/pkg/__init__.py", "from pkg.core import thing\nfrom .extra import more\n")
        self.write("ext/pkg/core.py", "import rules\n")
        self.write("ext/pkg/extra.py", "from . import core\n")
        self.write("ext/tools.py", "import pkg\nimport rules\n")
        self.write("ext/tests/test_tools.py", "import tools\nimport pkg.core\n")  # tests are left out

    def save(self):
        os.makedirs(os.path.join(self.tmp, "scripts"), exist_ok=True)
        with open(os.path.join(self.tmp, "scripts", "ci-structure.json"), "w", encoding="utf-8") as f:
            json.dump(self.table, f)

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def run_imports(self, *flags):
        self.save()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = self.cs.main(["imports", *flags], root=self.tmp)
        return rc, out.getvalue()

    def test_imports_to_the_same_or_a_lower_layer_pass(self):
        rc, out = self.run_imports()
        self.assertEqual(rc, 0, out)
        self.assertIn("7 files of ext/ checked against 3 layers: PASS", out)

    def test_a_module_level_import_upward_fails(self):
        self.write("ext/base.py", "import os\ntry:\n    import rules\nexcept ImportError:\n    rules = None\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn(
            "ext/base.py:3: base imports rules (layer rules) from layer core: imports go to the same layer or a lower one",
            out,
        )

    def test_a_class_body_and_import_module_count_as_module_level(self):
        self.write("ext/util.py", "import importlib\n\n\nclass A:\n    t = importlib.import_module('tools')\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn("util imports tools (layer tools) from layer core", out)

    def test_a_type_checking_import_is_not_counted(self):
        self.write("ext/base.py", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import tools\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 0, out)

    def test_a_lazy_upward_import_needs_its_pair_listed_and_update_only_takes_pairs_off(self):
        self.write("ext/base.py", "def late():\n    import tools\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn(
            'inside a function from layer core: an upward import; move the code down, or list "base -> tools"', out
        )
        self.table["lazy_upward"] = ["base -> tools", "util -> rules"]
        rc, out = self.run_imports()
        self.assertEqual(rc, 0, out)
        self.assertIn('note: "util -> rules": no such upward import any more', out)
        rc, out = self.run_imports("--update")
        self.assertEqual(rc, 0, out)
        with open(os.path.join(self.tmp, "scripts", "ci-structure.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["lazy_upward"], ["base -> tools"])
        # A lazy import to the same or a lower layer needs nothing.
        self.write("ext/tools.py", "def late():\n    import base\n")
        self.table["lazy_upward"] = ["base -> tools"]
        self.assertEqual(self.run_imports()[0], 0)

    def test_a_module_in_no_layer_fails_and_one_in_two_fails(self):
        self.write("ext/newbie.py", "import base\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn("newbie: a module of ext/ in no layer of scripts/ci-structure.json: place it", out)
        self.table["layers"][2]["modules"] += ["newbie", "base"]
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn("base: in two layers (core and tools)", out)

    def test_a_circle_inside_one_layer_fails(self):
        self.write("ext/base.py", "import util\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn("a circle of module-level imports: base -> util", out)

    def test_a_package_is_one_module_and_others_import_the_package_only(self):
        self.write("ext/pkg/core.py", "import tools\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn("ext/pkg/core.py:1: pkg imports tools (layer tools) from layer rules", out)
        self.write("ext/pkg/core.py", "import rules\n")
        self.write("ext/tools.py", "import pkg.core\nfrom pkg.extra import more\nfrom pkg import thing\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn("ext/tools.py:1 imports pkg.core: import the package pkg", out)
        self.assertIn("ext/tools.py:2 imports pkg.extra: import the package pkg", out)
        self.assertNotIn("tools.py:3", out)

    def test_a_package_may_have_layers_of_its_own(self):
        self.table["packages"] = {"pkg": [["core"], ["extra"], ["__init__"]]}
        rc, out = self.run_imports()
        self.assertEqual(rc, 0, out)
        self.write("ext/pkg/core.py", "from pkg.extra import more\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn("pkg.core imports pkg.extra (layer 1) from layer 0", out)
        self.write("ext/pkg/core.py", "import rules\n")
        self.write("ext/pkg/late.py", "X = 1\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 1, out)
        self.assertIn('pkg.late: in no layer of "packages"["pkg"]: place it', out)

    def test_a_low_file_importing_its_own_package_facade_is_an_upward_import(self):
        # R3 #2: `from pkg import name`, `import pkg` and `from . import name` inside the package load its
        # __init__.py, the top layer.
        self.table["packages"] = {"pkg": [["core"], ["extra"], ["__init__"]]}
        for line in ("from pkg import thing\n", "import pkg\n", "from . import thing\n"):
            with self.subTest(line=line):
                self.write("ext/pkg/core.py", line)
                rc, out = self.run_imports()
                self.assertEqual(rc, 1, out)
                self.assertIn("ext/pkg/core.py:1: pkg.core imports pkg.__init__ (layer 2) from layer 0", out)
        # Naming a file of the package still targets that file, and __init__.py may use its own names.
        for line in ("from pkg import extra\n", "from . import extra\n", "import pkg.extra\n"):
            with self.subTest(line=line):
                self.write("ext/pkg/core.py", line)
                rc, out = self.run_imports()
                self.assertEqual(rc, 1, out)
                self.assertIn("pkg.core imports pkg.extra (layer 1) from layer 0", out)
                self.assertNotIn("pkg.__init__", out)
        self.write("ext/pkg/core.py", "import rules\n")
        self.write("ext/pkg/__init__.py", "from pkg.core import thing\nfrom .extra import more\nimport pkg\n")
        rc, out = self.run_imports()
        self.assertEqual(rc, 0, out)

    def test_a_bad_table_stops_with_status_2(self):
        self.table["layers"] = [["base"]]
        rc, out = self.run_imports()
        self.assertEqual(rc, 2, out)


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

    def test_the_checked_in_layers_pass_on_the_tree(self):
        r = subprocess.run([sys.executable, "-B", SCRIPT, "imports"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS", r.stdout)
        self.assertNotIn("note:", r.stdout)

    def test_ci_and_the_local_run_both_run_the_import_check(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            ci = f.read()
        self.assertIn("        run: python -B scripts/ci-structure.py imports\n", ci)
        self.assertLess(ci.index("scripts/ci-structure.py size\n"), ci.index("scripts/ci-structure.py imports\n"))
        with open(os.path.join(ROOT, "scripts", "ci-local.sh"), encoding="utf-8") as f:
            local = f.read()
        lint_steps = local[local.index("\nlint_steps() {") :]
        lint_steps = lint_steps[: lint_steps.index("\n}\n")]
        self.assertIn('step imports "$(any_python)" -B scripts/ci-structure.py imports\n', lint_steps)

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
