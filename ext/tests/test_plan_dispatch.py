"""plan_engine reaches the other planners through one entry, plan_engine._planner() (in plan_engine.planners), which
imports only the planner it is asked for. Standard library only.

Each planner module imports plan_engine, so plan_engine and its modules (ext/plan_engine/*.py) cannot import them at
the top; a run plan must not load the multisport modules (the lab bundle's closure, lab/make_bundle.py --check, is
the run planner's).
"""

from __future__ import annotations

import ast
import glob
import json
import os
import subprocess
import sys
import unittest

import plan_engine as pe

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.dirname(HERE)  # ext/: the modules under test
# The engine package's files (one package since 1.4.3): the engine's own imports among them are allowed.
ENGINE_FILES = sorted(glob.glob(os.path.join(EXT, "plan_engine", "*.py")))
ENGINE_MODULES = {"plan_engine"} | {
    "plan_engine." + os.path.splitext(os.path.basename(p))[0] for p in ENGINE_FILES if not p.endswith("__init__.py")
}
ENTRY = "_planner"
PLANNERS = {
    "fitness": "plan_fitness",
    "multi": "plan_multi",
    "swim": "plan_swim",
    "ride": "plan_ride",
    "bike": "plan_bike",
}


def _planner_imports() -> list:
    """(enclosing function or None, module) for every `import plan_*` / `from plan_* import` in the engine's files,
    leaving out the engine's own modules (plan_engine, plan_engine.*)."""
    found = []

    def visit(node: ast.AST, owner) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, child.name)
                continue
            names = []
            if isinstance(child, ast.Import):
                names = [a.name for a in child.names]
            elif isinstance(child, ast.ImportFrom) and child.module:
                names = [child.module]
            found.extend((owner, n) for n in names if n.split(".")[0].startswith("plan_") and n not in ENGINE_MODULES)
            visit(child, owner)

    for path in ENGINE_FILES:
        with open(path, encoding="utf-8") as fh:
            visit(ast.parse(fh.read()), None)
    return found


# A fresh interpreter: the run goldens built, assessed and checked as plan_tools does, then the plan modules loaded.
# Its arguments: ext/ (plan_engine) and ext/tests/ (test_plan_engine's goldens).
_PROBE = r"""
import json, sys
sys.path[:0] = sys.argv[1:]
import plan_engine as pe
import test_plan_engine as t
for name, case in t.GOLDEN.items():
    pe.check_inputs(case["inputs"])
    pe.build_plan(case["inputs"], case["snapshot"])
    pe.assess(case["inputs"], case["snapshot"])
print(json.dumps(sorted(m for m in sys.modules if m.startswith("plan_"))))
"""


class TestOneEntry(unittest.TestCase):
    def test_the_engine_files_are_found(self):
        self.assertIn("plan_engine", ENGINE_MODULES)
        self.assertIn("plan_engine.planners", ENGINE_MODULES)

    def test_only_the_entry_imports_a_planner(self):
        found = _planner_imports()
        self.assertEqual(
            [(owner, m) for owner, m in found if owner != ENTRY and m != "plan_sports"],
            [],
            "plan_engine reaches another planner through _planner() only",
        )
        self.assertEqual(sorted({m for owner, m in found if owner is None}), ["plan_sports"])
        self.assertEqual(sorted(m for owner, m in found if owner == ENTRY), sorted(PLANNERS.values()))

    def test_the_entry_returns_the_module_asked_for(self):
        for name, module in PLANNERS.items():
            with self.subTest(name=name):
                self.assertIs(pe._planner(name), sys.modules[module])

    def test_an_unknown_name_is_an_error(self):
        with self.assertRaises(ValueError):
            pe._planner("tri")


class TestRunPlanLoadsNoOtherPlanner(unittest.TestCase):
    def test_a_run_plan_leaves_the_other_planners_unloaded(self):
        out = subprocess.run(
            [sys.executable, "-B", "-c", _PROBE, EXT, HERE],
            capture_output=True,
            text=True,
            check=True,
            cwd=EXT,
            timeout=300,
        )
        loaded = set(json.loads(out.stdout.strip().splitlines()[-1]))
        self.assertIn("plan_engine", loaded)
        self.assertEqual(loaded & set(PLANNERS.values()), set(), loaded)


if __name__ == "__main__":
    unittest.main()
