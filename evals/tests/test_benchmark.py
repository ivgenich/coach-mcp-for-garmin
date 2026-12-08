"""Offline tests of the benchmark export (evals/benchmark.py): complete, deterministic, and free of secrets,
personal data and paths of this checkout."""

import ast
import contextlib
import dataclasses
import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import benchmark
from evals.cases import Case, Expect, load_cases
from evals.grading.errors import RULES
from evals.variants import VARIANTS

SECRET = re.compile(
    r"sk-ant-|Bearer\s+[A-Za-z0-9]|BEGIN [A-Z ]*PRIVATE KEY|ghp_[A-Za-z0-9]{20}|AKIA[0-9A-Z]{16}|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}"
)
LOCAL_PATH = re.compile(r"/Users/|/home/|/private/|/tmp/|/var/folders/|[A-Z]:\\\\|\.claude/|worktrees")


class Export(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.cases = load_cases()
        cls.files = benchmark.export(cls.root / "a", cls.cases)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def read(self, rel):
        return (self.root / "a" / rel).read_text(encoding="utf-8")

    def test_complete(self):
        for rel in (
            "README.md",
            "DATASHEET.md",
            "LICENSE",
            "cases.jsonl",
            "rubrics.json",
            "error_rules.json",
            "checks.json",
            "variants.json",
            "inspect_task.py",
            "manifest.json",
        ):
            self.assertIn(rel, self.files)
        rows = [json.loads(line) for line in self.read("cases.jsonl").splitlines()]
        self.assertEqual([r["id"] for r in rows], sorted(c.id for c in self.cases))
        for r in rows:
            for name in [r["garmin"]["base"], *r["garmin"]["overlays"]]:
                found = [f for f in self.files if f.startswith("fixtures/") and f.endswith(f"/{name}.json")]
                self.assertTrue(found, (r["id"], name))
            self.assertTrue(set(r["expect"]) <= set(json.loads(self.read("checks.json"))), r["id"])
            self.assertNotIn("prompt_file", r)
            self.assertTrue(r["prompt"])
        rubric_ids = {i["id"] for i in json.loads(self.read("rubrics.json"))["item"]}
        self.assertTrue({j for r in rows for j in r["expect"]["judge"]} <= rubric_ids)
        rules = json.loads(self.read("error_rules.json"))
        self.assertEqual(sum(len(m) for m in rules.values()), len(RULES))
        variants = json.loads(self.read("variants.json"))
        self.assertTrue({v for r in rows for v in r["variants"]} <= set(variants))
        self.assertEqual(self.read("LICENSE"), (benchmark.REPO / "LICENSE").read_text(encoding="utf-8"))

    def test_manifest_hashes_every_file(self):
        manifest = json.loads(self.read("manifest.json"))
        self.assertEqual(sorted(manifest["files"]), sorted(f for f in self.files if f != "manifest.json"))
        for rel, digest in manifest["files"].items():
            self.assertEqual(hashlib.sha256((self.root / "a" / rel).read_bytes()).hexdigest(), digest, rel)
        on_disk = sorted(p.relative_to(self.root / "a").as_posix() for p in (self.root / "a").rglob("*") if p.is_file())
        self.assertEqual(on_disk, self.files)
        self.assertEqual(manifest["cases"], len(self.cases))
        self.assertEqual(manifest["canary"], benchmark.CANARY)
        self.assertIn(benchmark.CANARY, self.read("DATASHEET.md"))

    def test_deterministic(self):
        again = benchmark.export(self.root / "b", self.cases)
        self.assertEqual(again, self.files)
        for rel in self.files:
            self.assertEqual((self.root / "a" / rel).read_bytes(), (self.root / "b" / rel).read_bytes(), rel)

    def test_no_secret_personal_data_or_local_path(self):
        repo = str(benchmark.REPO)
        for rel in self.files:
            text = (self.root / "a" / rel).read_text(encoding="utf-8")
            self.assertIsNone(SECRET.search(text), rel)
            self.assertIsNone(LOCAL_PATH.search(text), rel)
            self.assertNotIn(repo, text, rel)
            if rel != "LICENSE":  # the copyright line names the licensor, as the MIT licence asks
                holder = re.search(r"Copyright \(c\) \d{4} (.+)", self.read("LICENSE")).group(1).strip()
                self.assertNotIn(holder, text, rel)

    def test_docs_say_what_the_datasheet_must(self):
        sheet = self.read("DATASHEET.md")
        for words in ("What it measures", "Known limits", "deferred", "Contamination", "synthetic"):
            self.assertIn(words, sheet)
        readme = self.read("README.md")
        self.assertIn("Inspect", readme)
        self.assertNotIn("inspect", (benchmark.REPO / "evals" / "requirements.in").read_text(encoding="utf-8").lower())

    def test_readme_cap_covers_the_estimate(self):
        # The README's --max-usd must be above what the dry run estimates, or the run stops early and gate fails it.
        from evals import __main__ as cli

        est = cli.estimate(cli.select(self.cases, None, False, None, 3), cli.runner.DEFAULT_MODEL, cli.DEFAULT_JUDGE)
        readme = self.read("README.md")
        cap = float(re.search(r"run --trials 3 --max-usd (\d+(?:\.\d+)?)", readme).group(1))
        self.assertGreater(cap, est["total_usd"])
        self.assertIn(f"about ${est['total_usd']:.2f}: {est['trials']} trials on {cli.runner.DEFAULT_MODEL}", readme)
        run = benchmark.readme_run(self.cases)
        self.assertEqual((run["estimate"], run["cap"]), (est["total_usd"], cap))
        cheap = [c for c in self.cases if c.group == "oracle"]
        self.assertGreater(benchmark.readme_run(cheap)["cap"], benchmark.readme_run(cheap)["estimate"])

    def test_checks_describe_every_expectation_field(self):
        # a new Expect field (or Case.variant_expect) must get a line in checks.json: this fails until it does
        fields = {f.name for f in dataclasses.fields(Expect)} | {"variant_expect"}
        self.assertEqual(fields - set(benchmark.CHECKS), set())
        for key in ("info_mention", "variant_expect", "oracle"):
            self.assertIn(key, benchmark.CHECKS)
        self.assertIn("evals/grading/oracle.py", benchmark.CHECKS["oracle"])
        if "variant_expect" in {f.name for f in dataclasses.fields(Case)}:
            rows = [json.loads(line) for line in self.read("cases.jsonl").splitlines()]
            for r in rows:
                for exp in (r.get("variant_expect") or {}).values():
                    self.assertTrue(set(exp) <= set(benchmark.CHECKS), r["id"])

    def test_cases_graded_by_code_not_exported_are_marked(self):
        @dataclasses.dataclass
        class Row:  # the shape of an oracle case (Expect.oracle comes with the rule-oracle cases)
            id: str
            expect: dict
            history: str = "off"

        self.assertEqual(benchmark._case_row(self.cases[0])["needs_code_graders"], [])
        row = benchmark._case_row(Row("O01", {"oracle": {"level": "green"}, "must_mention": []}))
        self.assertEqual(row["needs_code_graders"], ["evals/grading/oracle.py"])
        self.assertEqual(benchmark._case_row(Row("O02", {"oracle": {}}))["needs_code_graders"], [])
        self.assertIn("oracle", benchmark.FIXTURE_DIRS)
        self.assertIn("needs_code_graders", self.read("DATASHEET.md"))
        with mock.patch.object(benchmark, "FIXTURE_DIRS", ("base", "no-such-folder")):
            self.assertTrue(all(rel.startswith("fixtures/base/") for rel, _ in benchmark._fixture_files()))

    def test_datasheet_lists_the_deferred_variants(self):
        sheet = self.read("DATASHEET.md")
        for name, v in VARIANTS.items():
            if v.deferred:
                self.assertIn(f"`{name}`", sheet)

    def test_inspect_task_is_valid_python_and_points_at_the_grading(self):
        text = self.read("inspect_task.py")
        tree = ast.parse(text)
        names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        self.assertTrue({"load_samples", "grading_stub", "coach_mcp_garmin_agent_evals"} <= names)
        self.assertIn("cases.jsonl", text)
        self.assertIn("evals/grading", text)
        self.assertIn("inspect_task.py", self.read("README.md"))

    def test_refuses_a_folder_that_is_not_empty(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(benchmark.main([str(self.root / "a")]), 2)
        self.assertIn("not an empty folder", out.getvalue())


if __name__ == "__main__":
    unittest.main()
