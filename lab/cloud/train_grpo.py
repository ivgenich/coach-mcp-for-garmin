"""RL with GRPO on the plan-edit task (lab/README.md step 5), in the cloud notebook: TRL GRPOTrainer + PEFT, the
plan engine as the reward (lab/reward.py through common.make_reward_func).

  python lab/cloud/train_grpo.py --model runs/sft/merged --data lab/data --out runs/grpo \
      [--rows 1200] [--max-steps 300] [--num-generations 8] [--batch 8] [--grad-accum 4] [--lr 1e-5] \
      [--beta 0.0] [--lora-r 16] [--max-completion 192] [--temperature 0.9] [--save-steps 50] [--resume] \
      [--vllm] [--mlruns mlruns] [--dry-run]

Each optimizer step generates batch x grad_accum completions (default 32 = 4 requests x 8 attempts) and scores
each with the engine on the CPU (~30 ms each). --batch x --grad-accum must be a multiple of --num-generations
(TRL's rule, checked here before anything loads). 300 steps x 4 requests = the 1200 sampled rows once. A
checkpoint every 50 steps: --resume continues from the last one after a session ends.

Watch for reward hacking in the logs: always answering [] scores only the share of negatives (~15%).
--dry-run reads the data, scores the expected answers with the reward function and prints the configuration,
without importing any ML package (runs on the Mac).

Checked against the TRL 1.19.0 docs (not run): GRPOConfig has no max_prompt_length any more (prompts are not
truncated; ours are ~1.2-1.6k tokens), beta defaults to 0.0 (no reference model), loss_type to "dapo";
chat_template_kwargs reaches apply_chat_template; reward functions get prompts, completions (conversational:
[{"role": "assistant", "content"}]), completion_ids, trainer_state, log_extra, log_metric and every other
dataset column as keyword arguments. --vllm (optional, colocate mode) needs `pip install vllm` in TRL's
supported range (vllm>=0.23,<0.35); it replaces the runtime's torch, so it is off by default.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common


def hard_rows(rows, cases, preds_path: str, keep_solved: float, seed: int = 0, min_rows: int = 16):
    """The rows the starting model gets wrong (greedy reward < 1) plus a seeded share of the solved ones (topped
    up to min_rows, so a tiny or nearly solved pool still trains). GRPO
    learns only from groups whose answers differ; in run 1 most groups were all-correct (reward 1.0, std 0), so
    the steps were spent on nothing."""
    import evaluate as ev

    scored = ev.evaluate_single(rows, cases, ev.predictions_policy(preds_path))["rows"]
    reward = {r["id"]: r["reward"] for r in scored}
    rng = random.Random(f"{seed}-hard")
    wrong = [r for r in rows if reward.get(r["id"], 0.0) < 1.0]
    solved = [r for r in rows if reward.get(r["id"], 0.0) >= 1.0]
    rng.shuffle(solved)
    n_solved = max(sum(1 for _ in solved if rng.random() < keep_solved), min_rows - len(wrong), 0)
    kept = wrong + solved[:n_solved]
    return kept, {"hard_pool": len(rows), "hard_wrong": len(wrong), "hard_kept": len(kept)}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True, help="the SFT model (runs/sft/merged) or a base model id")
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument("--out", default="runs/grpo")
    ap.add_argument("--rows", type=int, default=1200, help="train rows to sample (seeded)")
    ap.add_argument(
        "--train-file",
        action="append",
        default=[],
        help="row files in --data (or paths); repeatable; default train.jsonl",
    )
    ap.add_argument(
        "--hard-preds",
        default="",
        help="greedy answers of the starting model on these rows "
        "(predict.py output): keep the rows it gets wrong, plus --keep-solved of the others",
    )
    ap.add_argument("--keep-solved", type=float, default=0.2)
    ap.add_argument("--max-steps", type=int, default=300)
    ap.add_argument("--num-generations", type=int, default=8)
    ap.add_argument(
        "--batch",
        type=int,
        default=8,
        help="completions per device per micro-batch; batch x devices "
        "x grad_accum must be a multiple of --num-generations",
    )
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument(
        "--lr", type=float, default=1e-5, help="LoRA learning rate (TRL's 1e-6 default is for full fine-tuning)"
    )
    ap.add_argument("--beta", type=float, default=0.0, help="KL coefficient; > 0 adds a reference forward pass")
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--max-completion", type=int, default=192)
    ap.add_argument("--temperature", type=float, default=0.9)
    ap.add_argument("--save-steps", type=int, default=50)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--vllm", action="store_true", help="generate with vLLM (colocate); needs vllm installed")
    ap.add_argument("--mlruns", default="mlruns")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if (args.batch * args.grad_accum) % args.num_generations or args.num_generations < 2:
        print(
            f"--batch x --grad-accum ({args.batch * args.grad_accum}) must be a multiple of --num-generations "
            f"({args.num_generations}), which must be at least 2",
            file=sys.stderr,
        )
        return 2
    rows = [
        r
        for f in args.train_file or ["train.jsonl"]
        for r in common.read_jsonl(f if os.path.dirname(f) else os.path.join(args.data, f))
    ]
    cases = common.load_cases(args.data)
    hard_info = {}
    if args.hard_preds:
        rows, hard_info = hard_rows(rows, cases, args.hard_preds, args.keep_solved, args.seed)
    random.Random(args.seed).shuffle(rows)
    rows = rows[: args.rows]
    records = common.grpo_records(rows)
    reward_func = common.make_reward_func(cases)
    config = {k: v for k, v in vars(args).items() if k not in ("dry_run", "resume")}
    config["refuse_share"] = round(sum(1 for r in rows if r["kind"] == "refuse") / max(1, len(rows)), 3)
    config["rows_used"] = len(rows)
    config.update(hard_info)
    print(json.dumps(config, indent=1))
    if args.dry_run:
        probe = records[:8]
        scores = reward_func(
            completions=[r["expected_json"] for r in probe],
            case_id=[r["case_id"] for r in probe],
            expected_json=[r["expected_json"] for r in probe],
        )
        print(f"reward of the expected answers on {len(probe)} rows: {scores}")
        return 0 if all(s == 1.0 for s in scores) else 1

    from datasets import Dataset  # type: ignore[import-not-found]
    from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]
    from trl import GRPOConfig, GRPOTrainer  # type: ignore[import-not-found]

    mlflow_on = common.setup_mlflow(args.mlruns)
    prec = common.precision()
    tok = AutoTokenizer.from_pretrained(args.model)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(args.model, dtype=prec["dtype"])
    common.plain_generation_config(model)
    vllm = {"use_vllm": True, "vllm_mode": "colocate", "vllm_gpu_memory_utilization": 0.3} if args.vllm else {}
    cfg = GRPOConfig(
        output_dir=os.path.join(args.out, "checkpoints"),
        max_steps=args.max_steps,
        learning_rate=args.lr,
        per_device_train_batch_size=args.batch,
        gradient_accumulation_steps=args.grad_accum,
        num_generations=args.num_generations,
        max_completion_length=args.max_completion,
        temperature=args.temperature,
        beta=args.beta,
        chat_template_kwargs=dict(common.CHAT_TEMPLATE_KWARGS),
        logging_steps=5,
        log_completions=True,
        num_completions_to_print=2,
        save_steps=args.save_steps,
        save_total_limit=3,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        bf16=prec["bf16"],
        fp16=prec["fp16"],
        seed=args.seed,
        report_to=["mlflow"] if mlflow_on else "none",
        run_name="grpo",
        **vllm,
    )
    trainer = GRPOTrainer(
        model=model,
        reward_funcs=[reward_func],
        args=cfg,
        train_dataset=Dataset.from_list(records),
        processing_class=tok,
        peft_config=common.lora_config(args.lora_r),
    )
    with common.mlflow_run(mlflow_on, "grpo", {f"grpo_{k}": v for k, v in config.items()}):
        trainer.train(resume_from_checkpoint=True if args.resume else None)
    common.save_adapter_and_merged(trainer, tok, args.out)
    print(f"saved {args.out}/adapter and {args.out}/merged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
