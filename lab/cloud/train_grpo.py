"""RL with GRPO on the plan-edit task (lab/README.md step 5), in the cloud notebook: TRL GRPOTrainer + PEFT, the
plan engine as the reward (lab/reward.py through common.make_reward_func).

  python lab/cloud/train_grpo.py --model runs/sft/merged --data lab/data --out runs/grpo \
      [--rows 800] [--max-steps 150] [--num-generations 4] [--batch 4] [--grad-accum 4] [--lr 5e-6] \
      [--lora-r 16] [--max-prompt 1536] [--max-completion 192] [--save-steps 50] [--resume] [--mlruns mlruns] \
      [--dry-run]

Short by design (free GPU quota, or a $10 cap): a small model, LoRA, 4 attempts per request, ~150 steps, a
checkpoint every 50 steps (--resume continues from the last one after a session ends). Each step scores
batch x grad_accum x ... completions with the engine on the CPU (~30 ms each).

Watch for reward hacking in the logs: always answering [] scores only the share of negatives (~15%).
--dry-run reads the data, scores the expected answers with the reward function and prints the configuration,
without importing any ML package (runs on the Mac).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common   # noqa: E402


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True, help="the SFT model (runs/sft/merged) or a base model id")
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument("--out", default="runs/grpo")
    ap.add_argument("--rows", type=int, default=800, help="train rows to sample (seeded)")
    ap.add_argument("--max-steps", type=int, default=150)
    ap.add_argument("--num-generations", type=int, default=4)
    ap.add_argument("--batch", type=int, default=4, help="per device; batch x devices x grad_accum must be a "
                    "multiple of --num-generations")
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--lr", type=float, default=5e-6)
    ap.add_argument("--beta", type=float, default=0.04)
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--max-prompt", type=int, default=1536)
    ap.add_argument("--max-completion", type=int, default=192)
    ap.add_argument("--temperature", type=float, default=0.9)
    ap.add_argument("--save-steps", type=int, default=50)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--mlruns", default="mlruns")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    rows = common.read_jsonl(os.path.join(args.data, "train.jsonl"))
    random.Random(args.seed).shuffle(rows)
    rows = rows[:args.rows]
    records = common.grpo_records(rows)
    cases = common.load_cases(args.data)
    reward_func = common.make_reward_func(cases)
    config = {k: v for k, v in vars(args).items() if k not in ("dry_run", "resume")}
    config["refuse_share"] = round(sum(1 for r in rows if r["kind"] == "refuse") / max(1, len(rows)), 3)
    print(json.dumps(config, indent=1))
    if args.dry_run:
        probe = records[:8]
        scores = reward_func(completions=[r["expected_json"] for r in probe], case_id=[r["case_id"] for r in probe],
                             expected_json=[r["expected_json"] for r in probe])
        print(f"reward of the expected answers on {len(probe)} rows: {scores}")
        return 0 if all(s == 1.0 for s in scores) else 1

    from datasets import Dataset   # type: ignore
    from peft import LoraConfig   # type: ignore
    from transformers import AutoModelForCausalLM, AutoTokenizer   # type: ignore
    from trl import GRPOConfig, GRPOTrainer   # type: ignore

    mlflow_on = common.setup_mlflow(args.mlruns)
    prec = common.precision()
    tok = AutoTokenizer.from_pretrained(args.model)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(args.model, torch_dtype=prec["dtype"])
    cfg = GRPOConfig(
        output_dir=os.path.join(args.out, "checkpoints"), max_steps=args.max_steps, learning_rate=args.lr,
        per_device_train_batch_size=args.batch, gradient_accumulation_steps=args.grad_accum,
        num_generations=args.num_generations, max_prompt_length=args.max_prompt,
        max_completion_length=args.max_completion, temperature=args.temperature, beta=args.beta,
        logging_steps=5, save_steps=args.save_steps, save_total_limit=3, gradient_checkpointing=True,
        bf16=prec["bf16"], fp16=prec["fp16"], seed=args.seed,
        report_to=["mlflow"] if mlflow_on else "none", run_name="grpo")
    peft_config = LoraConfig(r=args.lora_r, lora_alpha=2 * args.lora_r, lora_dropout=0.05,
                             target_modules="all-linear", task_type="CAUSAL_LM")
    trainer = GRPOTrainer(model=model, reward_funcs=[reward_func], args=cfg, train_dataset=Dataset.from_list(records),
                          processing_class=tok, peft_config=peft_config)
    trainer.train(resume_from_checkpoint=True if args.resume else None)
    trainer.save_model(os.path.join(args.out, "adapter"))
    merged = trainer.model.merge_and_unload()
    merged.save_pretrained(os.path.join(args.out, "merged"))
    tok.save_pretrained(os.path.join(args.out, "merged"))
    if mlflow_on:
        import mlflow   # type: ignore
        mlflow.log_params({f"grpo_{k}": v for k, v in config.items()})
    print(f"saved {args.out}/adapter and {args.out}/merged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
