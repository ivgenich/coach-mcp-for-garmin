"""lab/make_bundle.py: ENGINE_FILES matches the real imports, and the bundle runs in an empty folder with the
standard library only (python -I -S: no site-packages, no PYTHONPATH, nothing from this repo)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

import make_bundle as mb
from test_support import write_tiny

# runs inside the unzipped bundle: rebuild the cases, score every label, play oracle episodes, then check that
# every module came from the bundle or the standard library
PROBE = r"""
import json, os, sys, sysconfig
root = os.getcwd()
sys.path[:0] = [os.path.join(root, "lab"), os.path.join(root, "lab", "cloud")]
import build_dataset as bd, reward as rw, evaluate, common, train_sft, train_grpo, paraphrase
from agent import run, episodes
cases = bd.load_cases("lab/data/cases.jsonl")
rows = common.read_jsonl("lab/data/test.jsonl")
assert all(rw.reward(cases[r["case_id"]], json.dumps(r["expected"]), r["expected"]) == 1.0 for r in rows)
out = run.run_all(episodes.build_episodes(rows, cases, 6), cases, run.oracle)
assert out["report"]["success_rate"] == 1.0 and out["report"]["violations"] == 0, out["report"]
stdlib = os.path.realpath(sysconfig.get_paths()["stdlib"])
outside = sorted(m.__name__ for m in list(sys.modules.values())
                 if getattr(m, "__file__", None)
                 and not os.path.realpath(m.__file__).startswith((os.path.realpath(root), stdlib)))
assert not outside, outside
print("bundle ok", len(rows))
"""


class Bundle(unittest.TestCase):
    def test_engine_files_match_the_imports(self):
        self.assertEqual(sorted(mb.imported_engine_files()), sorted(mb.ENGINE_FILES))

    def test_the_bundle_runs_alone_with_the_standard_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = write_tiny(tmp)
            zpath = os.path.join(tmp, "lab_bundle.zip")
            names = mb.make(zpath, data)
            self.assertIn("ext/plan_engine/__init__.py", names)
            self.assertIn("ext/test_plan_engine.py", names)  # from ext/tests/, beside the engine as before
            self.assertIn("lab/cloud/lab_pipeline.ipynb", names)
            self.assertIn("lab/data/cases.jsonl", names)
            self.assertFalse([n for n in names if n.startswith("lab/") and os.path.basename(n).startswith("test_")])
            run_dir = os.path.join(tmp, "fresh")
            os.makedirs(run_dir)
            with zipfile.ZipFile(zpath) as z:
                z.extractall(run_dir)
            env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
            out = subprocess.run(
                [sys.executable, "-I", "-S", "-c", PROBE],
                cwd=run_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
            )
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            self.assertIn("bundle ok", out.stdout)

    def test_no_data_means_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                mb.make(os.path.join(tmp, "b.zip"), os.path.join(tmp, "nothing"))


if __name__ == "__main__":
    unittest.main()
