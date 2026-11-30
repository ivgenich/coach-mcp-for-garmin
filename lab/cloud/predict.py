"""Single-step answers of a model on a split, for lab/evaluate.py (--policy predictions:PATH). Notebook only.

  python lab/cloud/predict.py --model runs/grpo/merged [--adapter DIR] --data lab/data --split test \
      --out reports/pred-grpo.jsonl [--batch 8] [--limit 0]

Writes one line per row: {"id", "completion", "ms"} (greedy decoding, the prompt of lab/prompting.py).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common   # noqa: E402
import prompting   # noqa: E402


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--adapter", default=None)
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument("--split", default="test")
    ap.add_argument("--out", required=True)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)
    rows = common.read_jsonl(os.path.join(args.data, f"{args.split}.jsonl"))
    rows = rows[:args.limit] if args.limit else rows
    model, tok = common.load_model(args.model, args.adapter)
    generate = common.make_generate(model, tok)
    out = []
    for i in range(0, len(rows), args.batch):
        chunk = rows[i:i + args.batch]
        t0 = time.perf_counter()
        replies = generate([prompting.messages(r) for r in chunk])
        ms = (time.perf_counter() - t0) * 1000.0 / len(chunk)
        out += [{"id": r["id"], "completion": c, "ms": round(ms, 1)} for r, c in zip(chunk, replies)]
    common.write_jsonl(args.out, out)
    print(f"wrote {len(out)} answers to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
