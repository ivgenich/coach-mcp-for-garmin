"""SFT with LoRA on the plan-edit data (lab/README.md step 4), in the cloud notebook: TRL SFTTrainer + PEFT.

  python lab/cloud/train_sft.py --model <student model id> --data lab/data --out runs/sft \
      [--train-file train.jsonl] [--epochs 2] [--max-steps -1] [--lr 2e-4] [--lora-r 16] [--batch 4] \
      [--grad-accum 4] [--max-len 2048] [--mlruns mlruns] [--dry-run]

Chat format: [system (the rules), user (plan summary + request)] -> assistant (the expected edits as a JSON
list); the loss is on the answer only. Saves <out>/adapter (the LoRA) and <out>/merged (base + LoRA merged, the
starting model for GRPO). Logs to a local MLflow file store (--mlruns) when mlflow is installed.

--dry-run reads the data and prints the configuration without importing any ML package (runs on the Mac).
TRL renames arguments between versions (max_seq_length -> max_length, evaluation_strategy -> eval_strategy):
check against the version the notebook installs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common   # noqa: E402


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument("--train-file", default="train.jsonl")
    ap.add_argument("--out", default="runs/sft")
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--max-steps", type=int, default=-1)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--max-len", type=int, default=2048)
    ap.add_argument("--val-limit", type=int, default=200)
    ap.add_argument("--mlruns", default="mlruns")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    train = common.sft_records(common.read_jsonl(os.path.join(args.data, args.train_file)))
    val = common.sft_records(common.read_jsonl(os.path.join(args.data, "val.jsonl"))[:args.val_limit])
    config = {"model": args.model, "train_rows": len(train), "val_rows": len(val), "epochs": args.epochs,
              "max_steps": args.max_steps, "lr": args.lr, "lora_r": args.lora_r, "batch": args.batch,
              "grad_accum": args.grad_accum, "max_len": args.max_len, "train_file": args.train_file}
    print(json.dumps(config, indent=1))
    if args.dry_run:
        print(json.dumps(train[0], ensure_ascii=False)[:600])
        return 0

    from datasets import Dataset   # type: ignore
    from peft import LoraConfig   # type: ignore
    from transformers import AutoModelForCausalLM, AutoTokenizer   # type: ignore
    from trl import SFTConfig, SFTTrainer   # type: ignore

    mlflow_on = common.setup_mlflow(args.mlruns)
    prec = common.precision()
    tok = AutoTokenizer.from_pretrained(args.model)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(args.model, torch_dtype=prec["dtype"])
    cfg = SFTConfig(
        output_dir=os.path.join(args.out, "checkpoints"), num_train_epochs=args.epochs, max_steps=args.max_steps,
        per_device_train_batch_size=args.batch, gradient_accumulation_steps=args.grad_accum,
        learning_rate=args.lr, lr_scheduler_type="cosine", warmup_ratio=0.03, logging_steps=10,
        eval_strategy="steps", eval_steps=100, save_steps=100, save_total_limit=2, max_length=args.max_len,
        completion_only_loss=True, gradient_checkpointing=True, bf16=prec["bf16"], fp16=prec["fp16"],
        report_to=["mlflow"] if mlflow_on else "none", run_name="sft")
    peft_config = LoraConfig(r=args.lora_r, lora_alpha=2 * args.lora_r, lora_dropout=0.05,
                             target_modules="all-linear", task_type="CAUSAL_LM")
    trainer = SFTTrainer(model=model, args=cfg, train_dataset=Dataset.from_list(train),
                         eval_dataset=Dataset.from_list(val), processing_class=tok, peft_config=peft_config)
    trainer.train()
    trainer.save_model(os.path.join(args.out, "adapter"))
    merged = trainer.model.merge_and_unload()
    merged.save_pretrained(os.path.join(args.out, "merged"))
    tok.save_pretrained(os.path.join(args.out, "merged"))
    if mlflow_on:
        import mlflow   # type: ignore
        mlflow.log_params({f"sft_{k}": v for k, v in config.items()})
    print(f"saved {args.out}/adapter and {args.out}/merged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
