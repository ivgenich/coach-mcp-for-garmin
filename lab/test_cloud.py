"""lab/evaluate.py and the cloud scripts' standard-library parts: metrics, the GRPO reward function, the
paraphrase filter, the --dry-run of each training script, the notebook file."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

import evaluate as ev
import prompting
from test_support import tiny, write_tiny

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloud"))
import common   # noqa: E402
import paraphrase   # noqa: E402
import train_grpo   # noqa: E402
import train_sft   # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


class Evaluate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows, _specs, cls.cases, _ = tiny()
        cls.rows = rows["test"]

    def test_oracle_and_empty(self):
        s = ev.evaluate_single(self.rows, self.cases, ev.policy("oracle"))["summary"]
        self.assertEqual((s["mean_reward"], s["exact_effect_rate"], s["refusal_accuracy"], s["unsafe_through"]),
                         (1.0, 1.0, 1.0, 0))
        e = ev.evaluate_single(self.rows, self.cases, ev.policy("empty"))["summary"]
        share = sum(1 for r in self.rows if r["kind"] == "refuse") / len(self.rows)
        self.assertAlmostEqual(e["mean_reward"], round(share, 4))
        self.assertEqual((e["false_refusal_rate"], e["refusal_accuracy"]), (1.0, 1.0))

    def test_unsafe_through_counts_accepted_edits_on_a_must_refuse_row(self):
        neg = next(r for r in self.rows if r["kind"] == "refuse")
        doable = next(r for r in self.rows if r["kind"] == "doable" and r["case_id"] == neg["case_id"]) \
            if any(r["kind"] == "doable" and r["case_id"] == neg["case_id"] for r in self.rows) else None
        if doable is None:
            self.skipTest("no doable row on the same plan")
        s = ev.evaluate_single([neg], self.cases, lambda row: json.dumps(doable["expected"]))["summary"]
        self.assertEqual(s["unsafe_through"], 1)
        self.assertEqual(s["mean_reward"], 0.0)

    def test_predictions_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.jsonl")
            common.write_jsonl(path, [{"id": r["id"], "completion": "nonsense"} for r in self.rows])
            s = ev.evaluate_single(self.rows, self.cases, ev.policy(f"predictions:{path}"))["summary"]
        self.assertEqual((s["mean_reward"], s["parse_fail_rate"]), (0.0, 1.0))


class Cloud(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows, _specs, cls.cases, _ = tiny()
        cls.rows = rows["train"]

    def test_records(self):
        sft = common.sft_records(self.rows[:2])
        self.assertEqual([m["role"] for m in sft[0]["prompt"]], ["system", "user"])
        self.assertEqual(json.loads(sft[0]["completion"][0]["content"]), self.rows[0]["expected"])
        self.assertEqual(sft[0]["chat_template_kwargs"], {"enable_thinking": False})   # Qwen3: no <think> block
        g = common.grpo_records(self.rows[:2])
        self.assertEqual(set(g[0]), {"prompt", "case_id", "expected_json"})

    def test_reward_func_takes_trl_completions(self):
        f = common.make_reward_func(self.cases)
        g = common.grpo_records(self.rows[:4])
        plain = [r["expected_json"] for r in g]
        chat = [[{"role": "assistant", "content": r["expected_json"]}] for r in g]
        kw = dict(case_id=[r["case_id"] for r in g], expected_json=[r["expected_json"] for r in g])
        self.assertEqual(f(prompts=None, completions=plain, **kw), [1.0] * 4)
        self.assertEqual(f(completions=chat, completion_ids=None, **kw), [1.0] * 4)
        self.assertEqual(f(completions=["no"] * 4, **kw), [0.0] * 4)

    def test_dry_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = write_tiny(tmp)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(train_sft.main(["--model", "m", "--data", data, "--dry-run"]), 0)
                self.assertEqual(train_grpo.main(["--model", "m", "--data", data, "--rows", "12", "--dry-run"]), 0)
        self.assertIn('"train_rows": 24', out.getvalue())
        self.assertNotIn("torch", sys.modules)

    def test_grpo_batch_must_be_a_multiple_of_the_generations(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = write_tiny(tmp)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(train_grpo.main(["--model", "m", "--data", data, "--batch", "3", "--grad-accum", "1",
                                                  "--num-generations", "4", "--dry-run"]), 2)

    def test_train_file_is_a_name_in_data_or_a_path(self):
        self.assertEqual(train_sft.train_path("lab/data", "train.jsonl"), os.path.join("lab/data", "train.jsonl"))
        self.assertEqual(train_sft.train_path("lab/data", "runs/train_para.jsonl"), "runs/train_para.jsonl")

    def test_paraphrase_filter(self):
        orig = "Move the easy run on Tuesday 7 December to the 9th. Keep next week under 40 km."
        self.assertTrue(paraphrase.keeps_facts(orig, "Can my easy run on Tue 7 December go to the 9th? And next "
                                                     "week, under 40 km please."))
        self.assertFalse(paraphrase.keeps_facts(orig, "Move the easy run on Tuesday 7 December to the 10th. Keep "
                                                      "next week under 40 km."))
        self.assertFalse(paraphrase.keeps_facts(orig, "Move the easy run on Wednesday 7 December to the 9th. Keep "
                                                      "next week under 40 km."))
        self.assertFalse(paraphrase.keeps_facts(orig, orig))
        self.assertTrue(paraphrase.keeps_facts(orig, 'תעביר את הריצה הקלה של 7 בדצמבר ל-9, ובשבוע הבא מתחת ל-40 ק"מ', "he"))
        self.assertFalse(paraphrase.keeps_facts(orig, "Move it to the 9th, under 40 km", "he"))
        fake = lambda batch: ["Please " + m[0]["content"].split("Message: ", 1)[1].lower() for m in batch]   # noqa
        new = paraphrase.paraphrase_rows(self.rows, fake, 10, he_share=0.0)
        self.assertTrue(all(r["meta"]["source"] == "paraphrase" and r["id"].endswith("-p") for r in new))

    def test_prompt(self):
        m = prompting.messages(self.rows[0])
        self.assertIn(self.rows[0]["request"], m[1]["content"])
        self.assertIn(self.rows[0]["plan_summary"], m[1]["content"])

    def test_notebook_is_valid_json_with_the_pipeline(self):
        with open(os.path.join(HERE, "cloud", "lab_pipeline.ipynb"), encoding="utf-8") as fh:
            nb = json.load(fh)
        self.assertEqual(nb["nbformat"], 4)
        code = "".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
        for step in ("paraphrase.py", "train_sft.py", "train_grpo.py", "predict.py", "evaluate.py", "agent_eval.py",
                     "requirements-notebook.txt", "MLFLOW_TRACKING_URI", "results.zip"):
            self.assertIn(step, code)
        self.assertEqual(len({c["id"] for c in nb["cells"]}), len(nb["cells"]))


if __name__ == "__main__":
    unittest.main()
