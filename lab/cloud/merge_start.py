"""The starting model of a follow-up run (run 2): a base model with earlier LoRA adapters merged in, in order.
Notebook only.

  python lab/cloud/merge_start.py --model Qwen/Qwen3-1.7B --adapter start/runs/sft/adapter \
      --adapter start/runs/grpo/adapter --out runs/start/merged

Run 1 trained SFT on the base, merged it, then trained GRPO on that merged model: so the run-1 GRPO model is base
+ the SFT adapter (merged) + the GRPO adapter (merged), which this rebuilds from results.zip's adapters.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common   # noqa: E402


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--adapter", action="append", required=True, help="repeat; merged in the order given")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    from peft import PeftModel   # type: ignore[import-not-found]
    from transformers import AutoModelForCausalLM, AutoTokenizer   # type: ignore[import-not-found]
    tok = AutoTokenizer.from_pretrained(args.model)
    model = AutoModelForCausalLM.from_pretrained(args.model, dtype=common.precision()["dtype"])
    for path in args.adapter:
        model = PeftModel.from_pretrained(model, path).merge_and_unload()
        print(f"merged {path}")
    model.config.use_cache = True
    common.plain_generation_config(model)
    model.save_pretrained(args.out)
    tok.save_pretrained(args.out)
    print(f"saved {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
