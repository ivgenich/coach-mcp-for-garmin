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
import common

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
RELATIVE = ("tomorrow", "next week", "this week", "week after next", "next ", "this ")
PROMPT_EN = (
    "Rewrite this message from a runner to their coach the way a real person might write it. Keep every "
    "date, weekday, number and request exactly; do not add or drop anything. Reply with the rewritten "
    "message only.\n\nMessage: {text}"
)
PROMPT_HE = (
    "Translate this message from a runner to their coach into natural, everyday Hebrew. Keep every "
    "number exactly (as digits); keep every date, weekday and request. Reply with the translation only."
    "\n\nMessage: {text}"
)
# --style casual (run 2): how people really text a coach. Written here from general knowledge of texting style,
# not from the persona test set, which stays held out.
CASUAL_EN = (
    "Rewrite this message from a runner to their coach as a quick text message typed on a phone: {style}. Keep "
    "every number as digits and keep every date, weekday and request; do not add or drop anything. Reply with the "
    "text message only.\n\nMessage: {text}"
)
CASUAL_EN_STYLES = (
    "all lowercase, little punctuation, short",
    "abbreviations like 'tmrw', 'wk', 'k' for km, 'pls', 'LR' for long run",
    "chatty, with a short reason (tired legs, busy at work, a trip) before the request",
    "terse, a few words, no greeting",
    "friendly with an emoji, a small typo is fine",
)
CASUAL_HE = (
    "Rewrite this message from a runner to their coach as a quick, casual Hebrew text message typed on a phone "
    "({style}). Keep every number as digits; keep every date, weekday and request. Reply with the text message "
    "only.\n\nMessage: {text}"
)
CASUAL_HE_STYLES = (
    "everyday slang, short",
    "mixing in English running words such as long run, easy, tempo, km",
    "with a short reason before the request",
)
ALIASES = {"tomorrow": ("tmrw", "tmr", "tomoro", "2moro", "tmrow"), "next": ("nxt",), "week": ("wk",)}


def normalize(text: str) -> str:
    """Texting abbreviations back to the words facts() looks for ("nxt wk" -> "next week")."""
    out = text
    for word, aliases in ALIASES.items():
        for a in aliases:
            out = re.sub(rf"\b{a}\b", word, out, flags=re.IGNORECASE)
    return out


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
    text = normalize(text)
    low = " " + text.lower() + " "
    return {
        "numbers": _numbers(text),
        "weekdays": _words(text, WEEKDAYS),
        "months": _words(text, MONTHS),
        "relative": sorted(r.strip() for r in RELATIVE if r in low),
    }


def keeps_facts(original: str, new: str, lang: str = "en") -> bool:
    new = (new or "").strip()
    if not new or len(new) > 3 * len(original) + 40 or "\n\n" in new:
        return False
    if lang == "he":
        return _numbers(original) == _numbers(new) and bool(re.search(r"[֐-׿]", new))
    return facts(original) == facts(new) and new.lower() != original.lower()


def prompt_for(text: str, lang: str, style: str, rng: random.Random) -> str:
    if style == "casual":
        if lang == "he":
            return CASUAL_HE.format(text=text, style=rng.choice(CASUAL_HE_STYLES))
        return CASUAL_EN.format(text=text, style=rng.choice(CASUAL_EN_STYLES))
    return (PROMPT_HE if lang == "he" else PROMPT_EN).format(text=text)


def pick_pool(
    rows: Sequence[Mapping[str, Any]], n: int, rng: random.Random, refuse_share: Optional[float] = None
) -> List[Mapping[str, Any]]:
    """n English rows, shuffled; with refuse_share, that share of them must-refuse rows (a must-refuse row may come
    up to three times: each gets its own sampled rewording and style)."""
    pool = [r for r in rows if r["lang"] == "en"]
    rng.shuffle(pool)
    if refuse_share is None:
        return pool[:n]
    neg = [r for r in pool if r["kind"] == "refuse"]
    pos = [r for r in pool if r["kind"] != "refuse"]
    k = min(3 * len(neg), int(round(n * refuse_share)))
    out = (neg * 3)[:k] + pos[: n - k]
    rng.shuffle(out)
    return out


def paraphrase_rows(
    rows: Sequence[Mapping[str, Any]],
    generate: Callable[[List[List[Dict[str, str]]]], List[str]],
    n: int,
    he_share: float = 0.3,
    seed: int = 0,
    batch: int = 8,
    style: str = "plain",
    refuse_share: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Up to n new rows from English train rows. generate(list of chat message lists) -> replies."""
    rng = random.Random(f"{seed}-para-{style}")
    pool = pick_pool(rows, n, rng, refuse_share)
    langs = ["he" if rng.random() < he_share else "en" for _ in pool]
    suffix = "-c" if style == "casual" else "-p"
    out: List[Dict[str, Any]] = []
    seen: Dict[str, int] = {}
    for i in range(0, len(pool), batch):
        chunk, chunk_langs = pool[i : i + batch], langs[i : i + batch]
        prompts = [
            [{"role": "user", "content": prompt_for(r["request"], lg, style, rng)}] for r, lg in zip(chunk, chunk_langs)
        ]
        for r, lg, reply in zip(chunk, chunk_langs, generate(prompts)):
            reply = (reply or "").strip().strip('"')
            if keeps_facts(r["request"], reply, lg):
                seen[r["id"]] = seen.get(r["id"], 0) + 1
                rid = r["id"] + suffix + (str(seen[r["id"]]) if seen[r["id"]] > 1 else "")
                source = "paraphrase" if style == "plain" else f"paraphrase-{style}"
                out.append(
                    dict(
                        r,
                        id=rid,
                        request=reply,
                        lang=lg,
                        meta=dict(r.get("meta") or {}, source=source, template=r["request"]),
                    )
                )
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", default=os.path.join(common.LAB, "data"))
    ap.add_argument("--n", type=int, default=3000)
    ap.add_argument("--he-share", type=float, default=0.3)
    ap.add_argument("--four-bit", action="store_true")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--style", choices=("plain", "casual"), default="plain")
    ap.add_argument("--refuse-share", type=float, default=None, help="share of must-refuse rows among the sampled")
    ap.add_argument("--only-new", action="store_true", help="write only the paraphrases, not train.jsonl's rows")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    rows = common.read_jsonl(os.path.join(args.data, "train.jsonl"))
    model, tok = common.load_model(args.model, four_bit=args.four_bit)
    generate = common.make_generate(model, tok, max_new_tokens=160, temperature=0.7, top_p=0.8, top_k=20)
    new = paraphrase_rows(
        rows,
        generate,
        args.n,
        args.he_share,
        seed=args.seed,
        batch=args.batch,
        style=args.style,
        refuse_share=args.refuse_share,
    )
    out = args.out or os.path.join(args.data, "train_para.jsonl")
    common.write_jsonl(out, new if args.only_new else list(rows) + new)
    print(f"kept {len(new)} of {min(args.n, len(rows))} paraphrases; wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
