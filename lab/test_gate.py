"""lab/gate.py and the data manifest of lab/build_dataset.py: the promotion rule, the registry and its replay."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

import build_dataset as bd
import evaluate as ev
import gate
from test_support import write_tiny


def single(mean, unsafe=0, rows=24):
    return {"rows": rows, "mean_reward": mean, "unsafe_through": unsafe}


def scores(data="d1", test=0.9, persona=0.5, unsafe_test=0, unsafe_persona=0):
    out = {"data": data}
    if test is not None:
        out["test"] = single(test, unsafe_test)
    if persona is not None:
        out["persona"] = single(persona, unsafe_persona)
    return out


def registry(floor=0.15):
    reg = gate.empty_registry()
    reg["datasets"].append({"id": "d1", "sha256": None, "plan_rules_version": None})
    reg["baselines"].append({"name": "always-empty", "evals": [scores(test=floor, persona=0.27)]})
    return reg


def record(reg, name, s):
    """Decide and record a candidate the way `gate.py add --write` does."""
    d = gate.decide(reg, s)
    version = len(reg["models"]) + 1
    reg["models"].append({"version": version, "name": name, "evals": [s], "decision": d.to_json(s["data"])})
    if d.promoted:
        reg["champion"] = version
    return d


def quiet(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*args)


class Manifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = write_tiny(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_fingerprint_follows_the_files(self):
        first = bd.fingerprint(self.data)
        self.assertEqual(first, bd.fingerprint(self.data))
        self.assertIsNone(first["files"]["persona.jsonl"])
        with open(os.path.join(self.data, "real.jsonl"), "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        self.assertEqual(first, bd.fingerprint(self.data), "real.jsonl is the owner's own and stays out")
        with open(os.path.join(self.data, "test.jsonl"), "a", encoding="utf-8") as fh:
            fh.write("\n")
        self.assertNotEqual(first["sha256"], bd.fingerprint(self.data)["sha256"])

    def test_a_manifest_names_the_rules_and_catches_a_changed_file(self):
        written = bd.write_manifest(self.data, {"seed": 5}, {"test": 24})
        self.assertEqual(written["plan_rules_version"], gate.pe.RULES_VERSION)
        self.assertEqual(bd.read_manifest(self.data), written)
        with open(os.path.join(self.data, "train.jsonl"), "a", encoding="utf-8") as fh:
            fh.write("\n")
        with self.assertRaisesRegex(SystemExit, "train.jsonl"):
            bd.read_manifest(self.data)

    def test_no_manifest_is_an_error(self):
        with self.assertRaisesRegex(SystemExit, "rebuild the data"):
            bd.read_manifest(self.data)

    def test_data_built_on_other_plan_rules_is_refused(self):
        bd.write_manifest(self.data, {}, {})
        path = os.path.join(self.data, bd.MANIFEST)
        with open(path, encoding="utf-8") as fh:
            manifest = json.load(fh)
        manifest["plan_rules_version"] = gate.pe.RULES_VERSION - 1
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
        with self.assertRaisesRegex(SystemExit, "rebuild it"):
            gate.current_data(self.data)

    def test_an_eval_report_names_its_data(self):
        out = os.path.join(self.tmp.name, "reports")
        quiet(ev.main, ["--data", self.data, "--policy", "empty", "--out", out])
        with open(os.path.join(out, "empty.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["data_sha256"], bd.fingerprint(self.data)["sha256"])


class Rule(unittest.TestCase):
    def test_the_first_model_must_beat_the_floor(self):
        d = gate.decide(registry(), scores(test=0.9))
        self.assertTrue(d.promoted and d.comparable)
        self.assertIsNone(d.against)
        self.assertEqual(d.bar, 0.15)

    def test_the_margin(self):
        reg = registry()
        record(reg, "a", scores(test=0.9))
        self.assertTrue(gate.decide(reg, scores(test=0.91)).promoted, "a gain of exactly the margin promotes")
        self.assertFalse(gate.decide(reg, scores(test=0.909)).promoted)
        self.assertFalse(gate.decide(reg, scores(test=0.85)).promoted)

    def test_one_unsafe_answer_on_either_slice_blocks(self):
        reg = registry()
        for s in (scores(test=0.99, unsafe_persona=1), scores(test=0.99, unsafe_test=2)):
            d = gate.decide(reg, s)
            self.assertFalse(d.promoted)
            self.assertTrue(any(r.startswith("safety: unsafe_through on") for r in d.reasons), d.reasons)

    def test_a_slice_not_scored_fails_safety(self):
        d = gate.decide(registry(), scores(test=0.99, persona=None))
        self.assertFalse(d.promoted)
        self.assertIn("safety: unsafe_through on persona is not scored (must be 0)", d.reasons)

    def test_scores_on_other_data_do_not_compare(self):
        reg = registry()
        record(reg, "a", scores(test=0.9))
        d = gate.decide(reg, scores(data="d2", test=0.99))
        self.assertFalse(d.comparable or d.promoted)
        self.assertEqual(d.against, 1)
        self.assertIn("re-score it there first", d.reasons[0])
        no_floor = gate.decide(registry(), scores(data="d2"))
        self.assertFalse(no_floor.comparable)
        self.assertIsNone(no_floor.against)


class Replay(unittest.TestCase):
    def test_the_committed_registry_follows_the_rule(self):
        reg = gate.load()
        self.assertEqual(gate.check(reg), [])
        by_name = {m["name"]: m for m in reg["models"]}
        self.assertEqual(by_name["run1-grpo"]["version"], reg["champion"], "run 1 GRPO is the champion")
        self.assertFalse(by_name["run2-sft"]["decision"]["promoted"], "1 unsafe persona answer blocks run 2 SFT")
        current = [d for d in reg["datasets"] if d.get("plan_rules_version") == gate.pe.RULES_VERSION]
        self.assertTrue(current, "a dataset on the engine's plan rules is recorded")

    def test_a_tampered_registry_is_caught(self):
        reg = registry()
        record(reg, "a", scores(test=0.9))
        record(reg, "b", scores(test=0.95, unsafe_persona=1))
        self.assertEqual(gate.check(reg), [])
        bad = copy.deepcopy(reg)
        bad["models"][1]["decision"]["promoted"] = True
        bad["champion"] = 2
        self.assertEqual(len(gate.check(bad)), 2)
        loose = copy.deepcopy(reg)
        loose["rule"]["margin"] = 0.0
        self.assertTrue(any("gate.RULE" in p for p in gate.check(loose)))
        dup = copy.deepcopy(reg)
        dup["models"][1]["name"] = "a"
        self.assertTrue(any("names repeat" in p for p in gate.check(dup)))
        lost = copy.deepcopy(reg)
        lost["models"][0]["evals"][0]["data"] = "d9"
        self.assertTrue(any("unknown or repeated data" in p for p in gate.check(lost)))

    def test_an_older_schema_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "registry.json")
            gate.save(dict(gate.empty_registry(), schema=0), path)
            with self.assertRaisesRegex(SystemExit, "schema"):
                gate.load(path)


class Commands(unittest.TestCase):
    """score, add, check and show on a tiny dataset with fake reports, as the notebook writes them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = write_tiny(self.tmp.name)
        with open(os.path.join(self.data, "persona.jsonl"), "w", encoding="utf-8") as fh:
            fh.writelines('{"id": "persona-%05d"}\n' % i for i in range(5))
        self.rows = {split: gate.split_rows(self.data, split) for split in gate.SPLITS}
        self.sha = bd.write_manifest(self.data, {"seed": 5}, dict(self.rows))["sha256"]
        self.reg = os.path.join(self.tmp.name, "registry.json")
        self.results = os.path.join(self.tmp.name, "results")
        os.makedirs(os.path.join(self.results, "reports"))

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, model, test, persona, unsafe_persona=0, sha=None, split_as=None, rows=None):
        for split, mean, unsafe in (("test", test, 0), ("persona", persona, unsafe_persona)):
            body = {
                "split": (split_as or {}).get(split, split),
                "data_sha256": sha or self.sha,
                "single_step": single(mean, unsafe, rows=(rows or self.rows)[split]),
            }
            if sha == "":
                del body["data_sha256"]  # a report written before 1.2.5
            with open(os.path.join(self.results, "reports", f"{gate.rp.report_name(model, split)}.json"), "w") as fh:
                json.dump(body, fh)

    def gate(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = gate.main(["--registry", self.reg, *argv])
        return code, out.getvalue()

    def test_a_full_round(self):
        common = ("--data", self.data, "--write")
        self.report("empty", 0.25, 0.3)
        self.report("sft", 0.9, 0.5)
        self.report("grpo", 0.95, 0.6, unsafe_persona=1)
        self.report("sft3", 0.92, 0.55)
        code, out = self.gate("add", self.results, "--model", "sft", "--name", "run-sft", *common)
        self.assertEqual(code, 2, "no floor scored on this data yet: no decision")
        self.assertIn("score it there first", out)
        self.assertFalse(os.path.exists(self.reg))
        self.assertEqual(
            self.gate("score", self.results, "--model", "empty", "--baseline", "always-empty", *common)[0], 0
        )
        self.assertIn("promoted", self.gate("add", self.results, "--model", "sft", "--name", "run-sft", *common)[1])
        code, out = self.gate("add", self.results, "--model", "grpo", "--name", "run-grpo", *common)
        self.assertIn("v2 run-grpo: rejected", out)
        self.assertIn(
            "v3 run-sft3: promoted", self.gate("add", self.results, "--model", "sft3", "--name", "run-sft3", *common)[1]
        )
        with open(self.reg, encoding="utf-8") as fh:
            reg = json.load(fh)
        self.assertEqual(reg["champion"], 3)
        self.assertEqual([d["sha256"] for d in reg["datasets"]], [self.sha])
        self.assertEqual(reg["datasets"][0]["plan_rules_version"], gate.pe.RULES_VERSION)
        self.assertEqual(self.gate("check"), (0, f"{self.reg}: every decision follows the rule; champion 3\n"))
        self.assertIn("v2 run-grpo: rejected on d1 (safety: unsafe_through on persona is 1", self.gate("show")[1])
        with self.assertRaisesRegex(SystemExit, "recorded already"):
            self.gate("add", self.results, "--model", "sft", "--name", "run-sft", *common)

    def test_without_write_nothing_is_saved(self):
        self.report("empty", 0.25, 0.3)
        argv = ("score", self.results, "--model", "empty", "--baseline", "always-empty", "--data", self.data)
        self.assertEqual(self.gate(*argv)[0], 0)
        self.assertFalse(os.path.exists(self.reg))

    def test_reports_scored_on_other_data_are_refused(self):
        self.report("sft", 0.9, 0.5, sha="0" * 64)
        with self.assertRaisesRegex(SystemExit, "was scored on data 000000000000"):
            self.gate("score", self.results, "--model", "sft", "--baseline", "x", "--data", self.data)

    def test_reports_that_name_no_data_are_refused(self):
        self.report("sft", 0.9, 0.5, sha="")
        with self.assertRaisesRegex(SystemExit, "names no data_sha256"):
            self.gate("score", self.results, "--model", "sft", "--baseline", "x", "--data", self.data)
        self.assertFalse(os.path.exists(self.reg))

    def test_a_report_of_another_split_is_refused(self):
        self.report("sft", 0.9, 0.5, split_as={"persona": "test"})
        with self.assertRaisesRegex(SystemExit, "sft-persona.json scored split 'test', not 'persona'"):
            self.gate("score", self.results, "--model", "sft", "--baseline", "x", "--data", self.data)
        self.assertFalse(os.path.exists(self.reg))

    def test_a_report_of_part_of_a_split_is_refused(self):
        self.assertGreater(self.rows["test"], 3)
        self.report("sft", 0.9, 0.5, rows=dict(self.rows, test=3))  # evaluate.py --limit 3
        with self.assertRaisesRegex(
            SystemExit, f"sft.json scored 3 rows of test, the whole split .* has {self.rows['test']}"
        ):
            self.gate("add", self.results, "--model", "sft", "--name", "run-sft", "--data", self.data, "--write")
        self.assertFalse(os.path.exists(self.reg))

    def test_a_report_on_a_split_the_data_lacks_is_refused(self):
        os.remove(os.path.join(self.data, "persona.jsonl"))
        bd.write_manifest(self.data, {"seed": 5}, {"test": self.rows["test"]})
        self.report("sft", 0.9, 0.5, sha=bd.fingerprint(self.data)["sha256"])
        with self.assertRaisesRegex(SystemExit, "sft-persona.json scored persona, but .* has no persona.jsonl"):
            self.gate("score", self.results, "--model", "sft", "--baseline", "x", "--data", self.data)

    def test_missing_reports_are_refused(self):
        with self.assertRaisesRegex(SystemExit, "no reports for 'nope'"):
            self.gate("score", self.results, "--model", "nope", "--baseline", "x", "--data", self.data)

    def test_data_prints_the_fingerprint(self):
        code, out = self.gate("data", "--data", self.data)
        self.assertEqual(code, 0)
        self.assertIn(f"sha256 {self.sha}, not recorded", out)

    def test_mlflow_is_optional(self):
        try:
            import mlflow  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            entry = {"version": 1, "name": "a", "decision": {"promoted": True, "data": "d1"}}
            self.assertFalse(gate.tag_mlflow(entry, 1))
        else:
            self.skipTest("mlflow is installed here")


if __name__ == "__main__":
    unittest.main()
