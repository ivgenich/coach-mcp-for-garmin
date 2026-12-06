"""SFT with LoRA on the plan-edit data (lab/README.md step 4), in the cloud notebook: TRL SFTTrainer + PEFT.

  python lab/cloud/train_sft.py --model <student model id> --data lab/data --out runs/sft \
      [--train-file train.jsonl | PATH ...] [--extra-records PATH ...] [--train-limit 0] [--epochs 2] [--max-steps -1] [--lr 2e-4] \
      [--lora-r 16] [--batch 4] [--grad-accum 4] [--max-len 2048] [--eval-steps 100] [--save-steps 100] \
      [--val-limit 200] [--mlruns mlruns] [--dry-run]

Chat format: [system (the rules), user (plan summary + request)] -> assistant (the expected edits as a JSON
list); the loss is on the answer only (a conversational prompt-completion dataset: TRL's completion_only_loss
defaults to on for it). Saves <out>/adapter (the LoRA) and <out>/merged (base + LoRA merged, the starting model
for GRPO). Logs to a local MLflow file store (--mlruns) when mlflow is installed.

Prompts are ~1.2-1.6k tokens (Qwen tokenizers split digits, and the plan summary is mostly dates), so
--max-len 2048 never truncates. The effective batch is --batch x --grad-accum (16 by default).

--dry-run reads the data and prints the configuration without importing any ML package (runs on the Mac).
Arguments checked against the TRL 1.19.0 / transformers 5.24.1 docs (not run): SFTConfig(max_length,
completion_only_loss, eval_strategy, and warmup_steps, a ratio when < 1: warmup_ratio is no longer a field),
from_pretrained(dtype=...) (torch_dtype is the deprecated name), the per-row "chat_template_kwargs" column.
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


def record_tokens(tok, record) -> int:
    ids = tok.apply_chat_template(
        list(record["prompt"]) + list(record["completion"]), tokenize=True, **record.get("chat_template_kwargs", {})
    )
    if isinstance(ids, dict) or hasattr(ids, "keys"):  # some tokenizers return a BatchEncoding
        ids = ids["input_ids"]
    return len(ids)


def train_path(data: str, train_file: str) -> str:
    """A file name inside --data, or a path (anything with a directory part)."""
    return train_file if os.path.dirname(train_file) else os.path.join(data, train_file)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument(
        "--train-file",
        action="append",
        default=[],
        help="dataset rows: a file in --data, or a path; repeat for several (default train.jsonl)",
    )
    ap.add_argument(
        "--extra-records",
        action="append",
        default=[],
        help="ready SFT records (agent/sft_data.py): a file in --data, or a path; repeatable",
    )
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--train-limit", type=int, default=0, help="only the first N train rows (smoke runs)")
    ap.add_argument("--out", default="runs/sft")
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--max-steps", type=int, default=-1)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--max-len", type=int, default=2048)
    ap.add_argument("--eval-steps", type=int, default=100)
    ap.add_argument("--save-steps", type=int, default=100)
    ap.add_argument("--val-limit", type=int, default=200)
    ap.add_argument("--mlruns", default="mlruns")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    train_rows = [r for f in args.train_file or ["train.jsonl"] for r in common.read_jsonl(train_path(args.data, f))]
    if args.train_limit:
        train_rows = train_rows[: args.train_limit]
    train = common.sft_records(train_rows)
    extra = [r for f in args.extra_records for r in common.read_jsonl(train_path(args.data, f))]
    if args.train_limit:
        extra = extra[: args.train_limit]
    train += extra
    random.Random(args.seed).shuffle(train)
    val = common.sft_records(common.read_jsonl(os.path.join(args.data, "val.jsonl"))[: args.val_limit])
    config = {
        "model": args.model,
        "train_rows": len(train_rows),
        "extra_records": len(extra),
        "val_rows": len(val),
        "epochs": args.epochs,
        "max_steps": args.max_steps,
        "lr": args.lr,
        "lora_r": args.lora_r,
        "batch": args.batch,
        "grad_accum": args.grad_accum,
        "max_len": args.max_len,
        "train_file": ",".join(args.train_file or ["train.jsonl"]),
        "extra": ",".join(args.extra_records),
    }
    print(json.dumps(config, indent=1))
    if args.dry_run:
        print(json.dumps(train[0], ensure_ascii=False)[:600])
        return 0

    from datasets import Dataset  # type: ignore[import-not-found]
    from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]
    from trl import SFTConfig, SFTTrainer  # type: ignore[import-not-found]

    mlflow_on = common.setup_mlflow(args.mlruns)
    prec = common.precision()
    tok = AutoTokenizer.from_pretrained(args.model)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    kept = [r for r in train if record_tokens(tok, r) <= args.max_len]
    if len(kept) < len(train):
        # TRL truncates from the right, which would cut the answer: drop over-long records instead
        print(f"dropped {len(train) - len(kept)} records longer than {args.max_len} tokens")
    train = kept
    model = AutoModelForCausalLM.from_pretrained(args.model, dtype=prec["dtype"])
    cfg = SFTConfig(
        output_dir=os.path.join(args.out, "checkpoints"),
        num_train_epochs=args.epochs,
        max_steps=args.max_steps,
        per_device_train_batch_size=args.batch,
        per_device_eval_batch_size=args.batch,
        gradient_accumulation_steps=args.grad_accum,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_steps=0.03,
        logging_steps=10,
        eval_strategy="steps",
        eval_steps=args.eval_steps,
        save_steps=args.save_steps,
        save_total_limit=2,
        max_length=args.max_len,
        completion_only_loss=True,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        bf16=prec["bf16"],
        fp16=prec["fp16"],
        report_to=["mlflow"] if mlflow_on else "none",
        run_name="sft",
    )
    trainer = SFTTrainer(
        model=model,
        args=cfg,
        train_dataset=Dataset.from_list(train),
        eval_dataset=Dataset.from_list(val),
        processing_class=tok,
        peft_config=common.lora_config(args.lora_r),
    )
    with common.mlflow_run(mlflow_on, "sft", {f"sft_{k}": v for k, v in config.items()}):
        trainer.train()
    common.save_adapter_and_merged(trainer, tok, args.out)
    print(f"saved {args.out}/adapter and {args.out}/merged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
