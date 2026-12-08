"""Offline tests of the benchmark export (evals/benchmark.py): complete, deterministic, and free of secrets,
personal data and paths of this checkout."""

import contextlib
import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from evals import benchmark
from evals.cases import load_cases
from evals.grading.errors import RULES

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

    def test_refuses_a_folder_that_is_not_empty(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(benchmark.main([str(self.root / "a")]), 2)
        self.assertIn("not an empty folder", out.getvalue())


if __name__ == "__main__":
    unittest.main()
