"""Paraphrases of template requests by a local open instruct model (lab/README.md step 2.3, second source), in
the notebook. The model only rewords; the label stays the template row's, so a paraphrase is kept only when
keeps_facts() finds the same facts in it (every number, weekday, month and relative-date word; for a Hebrew
translation every number and at least some Hebrew).

  python lab/cloud/paraphrase.py --model Qwen/Qwen3-4B-Instruct-2507 --data lab/data --n 3000 \
      [--he-share 0.3] [--batch 16] [--four-bit] [--out lab/data/train_para.jsonl]

Writes train.jsonl's rows plus the kept paraphrases (new ids "<id>-p", meta.source "paraphrase"), for
train_sft.py --train-file train_para.jsonl. Only train rows are paraphrased: val and test keep the templates
(plus the owner's real requests for the real-wording score). Claude's output is never used here.

The model (lab/README.md "Models"): Qwen3-4B-Instruct-2507 (Apache 2.0, 8 GB in bf16/fp16, no 4-bit needed on a
16 GB GPU), or Qwen3-8B (Apache 2.0, 16 GB; --four-bit on a 16 GB GPU). Sampling follows the Qwen3 cards'
non-thinking settings (temperature 0.7, top_p 0.8, top_k 20); enable_thinking=False goes to the chat template
(common.CHAT_TEMPLATE_KWARGS), so Qwen3-8B answers without a <think> block.
"""

from __future__ import annotations

import argparse
import collections
import os
import random
import re
import sys
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common   # noqa: E402

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")
RELATIVE = ("tomorrow", "next week", "this week", "week after next", "next ", "this ")
PROMPT_EN = ("Rewrite this message from a runner to their coach the way a real person might write it. Keep every "
             "date, weekday, number and request exactly; do not add or drop anything. Reply with the rewritten "
             "message only.\n\nMessage: {text}")
PROMPT_HE = ("Translate this message from a runner to their coach into natural, everyday Hebrew. Keep every "
             "number exactly (as digits); keep every date, weekday and request. Reply with the translation only."
             "\n\nMessage: {text}")


def _numbers(text: str) -> collections.Counter:
    return collections.Counter(re.findall(r"\d+(?:\.\d+)?", text))


def _words(text: str, vocab: Sequence[str], abbrev: bool = True) -> collections.Counter:
    low = text.lower()
    out: collections.Counter = collections.Counter()
    for i, w in enumerate(vocab):
        pat = rf"\b({w}|{w[:3]})\b" if abbrev else rf"\b{w}\b"
        out[i] += len(re.findall(pat, low))
    return +out


def facts(text: str) -> Dict[str, Any]:
    low = " " + text.lower() + " "
    return {"numbers": _numbers(text), "weekdays": _words(text, WEEKDAYS), "months": _words(text, MONTHS),
            "relative": sorted(r.strip() for r in RELATIVE if r in low)}


def keeps_facts(original: str, new: str, lang: str = "en") -> bool:
    new = (new or "").strip()
    if not new or len(new) > 3 * len(original) + 40 or "\n\n" in new:
        return False
    if lang == "he":
        return _numbers(original) == _numbers(new) and bool(re.search(r"[֐-׿]", new))
    return facts(original) == facts(new) and new.lower() != original.lower()


def paraphrase_rows(rows: Sequence[Mapping[str, Any]], generate: Callable[[List[List[Dict[str, str]]]], List[str]],
                    n: int, he_share: float = 0.3, seed: int = 0, batch: int = 8) -> List[Dict[str, Any]]:
    """Up to n new rows from English train rows. generate(list of chat message lists) -> replies."""
    rng = random.Random(f"{seed}-para")
    pool = [r for r in rows if r["lang"] == "en"]
    rng.shuffle(pool)
    pool = pool[:n]
    langs = ["he" if rng.random() < he_share else "en" for _ in pool]
    out: List[Dict[str, Any]] = []
    for i in range(0, len(pool), batch):
        chunk, chunk_langs = pool[i:i + batch], langs[i:i + batch]
        prompts = [[{"role": "user", "content": (PROMPT_HE if lg == "he" else PROMPT_EN).format(text=r["request"])}]
                   for r, lg in zip(chunk, chunk_langs)]
        for r, lg, reply in zip(chunk, chunk_langs, generate(prompts)):
            reply = (reply or "").strip().strip('"')
            if keeps_facts(r["request"], reply, lg):
                out.append(dict(r, id=r["id"] + "-p", request=reply, lang=lg,
                                meta=dict(r.get("meta") or {}, source="paraphrase", template=r["request"])))
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument("--n", type=int, default=3000)
    ap.add_argument("--he-share", type=float, default=0.3)
    ap.add_argument("--four-bit", action="store_true")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    rows = common.read_jsonl(os.path.join(args.data, "train.jsonl"))
    model, tok = common.load_model(args.model, four_bit=args.four_bit)
    generate = common.make_generate(model, tok, max_new_tokens=160, temperature=0.7, top_p=0.8, top_k=20)
    new = paraphrase_rows(rows, generate, args.n, args.he_share, batch=args.batch)
    out = args.out or os.path.join(args.data, "train_para.jsonl")
    common.write_jsonl(out, list(rows) + new)
    print(f"kept {len(new)} of {min(args.n, len(rows))} paraphrases; wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
