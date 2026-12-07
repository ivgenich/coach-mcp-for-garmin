"""lab/report.py: the summary page from a fake results folder and zip; missing files are "-" cells."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile

import report
from test_support import write_tiny


def single(mean, langs):
    return {
        "single_step": {
            "mean_reward": mean,
            "exact_effect_rate": 0.5,
            "refusal_accuracy": 1.0,
            "false_refusal_rate": 0.0,
            "unsafe_through": 0,
            "parse_fail_rate": 0.0,
            "agent_only_empty_rate": None,
            "mean_reward_by_lang": langs,
        }
    }


def write_results(root):
    reports = os.path.join(root, "reports")
    os.makedirs(reports)
    files = {
        "empty.json": single(0.25, {"en": 0.2, "ru": 0.3}),
        "sft.json": single(0.8125, {"en": 0.9}),
        "grpo-persona.json": single(0.7, {"he": 0.6}),
        "agent-grpo.json": {
            "report": {
                "episodes": 60,
                "success_rate": 0.9,
                "correct_effect_rate": 0.95,
                "violations": 0,
                "fixed_after_refusal_rate": 0.5,
                "fixed_after_refusal_n": 4,
                "step_limit_hits": 1,
            }
        },
        "run_info.json": {
            "gpu": "RTX 4090",
            "gpu_gb": 24,
            "preset": "24gb",
            "student": "Qwen/Qwen3-1.7B",
            "minutes": {"smoke/sft": 6.0, "full/sft": 60.0, "full/grpo": 30.0},
        },
    }
    for name, body in files.items():
        with open(os.path.join(reports, name), "w", encoding="utf-8") as fh:
            json.dump(body, fh)
    # the smoke run's reports must not be read as the full run's
    os.makedirs(os.path.join(root, "smoke", "reports"))
    with open(os.path.join(root, "smoke", "reports", "base.json"), "w", encoding="utf-8") as fh:
        json.dump(single(0.999, {"en": 0.999}), fh)


def row(text, model):
    return next(line for line in text.splitlines() if line.startswith(f"| {model} |"))


class Report(unittest.TestCase):
    def check(self, text):
        test_part, rest = text.split("## Persona test set", 1)
        persona_part, rest = rest.split("## Agent eval", 1)
        agent_part, time_part = rest.split("## Time and cost", 1)
        self.assertIn("| empty | 0.250 | 0.500 | 1.000 | 0.000 | 0 | 0.000 | - | 0.200 | 0.300 |", test_part)
        self.assertIn("| sft | 0.812 |", test_part)
        self.assertEqual(row(test_part, "base").count("| - "), len(report.SINGLE_COLUMNS) + 2)
        self.assertNotIn("0.999", text)
        self.assertIn("reward he", persona_part)
        self.assertIn("| grpo | 0.700 |", persona_part)
        self.assertTrue(row(persona_part, "claude").startswith("| claude | - |"))
        self.assertIn("| grpo | 60 | 0.900 | 0.950 | 0 | 0.500 (n=4) | 1 |", agent_part)
        self.assertIn("| sft | - | - | - | - | - | - |", agent_part)
        self.assertIn("| full/sft | 60.0 | $0.60 |", time_part)
        self.assertIn("| **full total** | 90.0 | $0.90 |", time_part)
        self.assertIn("| **all stages** | 96.0 | $0.96 |", time_part)

    def test_folder_and_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "results")
            write_results(root)
            self.check(report.build(root, {}, os.path.join(tmp, "nodata"), 0.60))
            self.check(report.build(os.path.join(root, "reports"), {}, "", 0.60))
            zpath = os.path.join(tmp, "results.zip")
            with zipfile.ZipFile(zpath, "w") as z:
                for folder, _, names in os.walk(root):
                    for name in names:
                        path = os.path.join(folder, name)
                        z.write(path, os.path.relpath(path, root))
            self.check(report.build(zpath, {}, "", 0.60))

    def test_empty_results_are_dashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out", "summary.md")
            self.assertEqual(report.main([tmp, "--out", out, "--price", "1"]), 0)
            with open(out, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("| grpo | - | - |", text)
            self.assertIn("cost at $1.00/h", text)

    def test_claude_predictions_are_scored(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = write_tiny(tmp)
            with open(os.path.join(data, "test.jsonl"), encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh if line.strip()]
            pred = os.path.join(tmp, "claude-test.jsonl")
            with open(pred, "w", encoding="utf-8") as fh:
                fh.writelines(json.dumps({"id": r["id"], "completion": json.dumps(r["expected"])}) + "\n" for r in rows)
            text = report.build(tmp, {"test": pred, "persona": pred}, data, 0.60)
            test_part = text.split("## Persona test set", 1)[0]
            self.assertTrue(row(test_part, "claude").startswith("| claude | 1.000 |"))
            # no persona.jsonl in the tiny data: a dash, not a crash
            persona_part = text.split("## Persona test set", 1)[1].split("## Agent eval", 1)[0]
            self.assertTrue(row(persona_part, "claude").startswith("| claude | - |"))


if __name__ == "__main__":
    unittest.main()
