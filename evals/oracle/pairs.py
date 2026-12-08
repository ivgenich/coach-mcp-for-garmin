"""The metamorphic pairs of a run, offline: do the two answers of a pair relate as the two verdicts do?

Each pair in the manifest (evals/oracle/sample.json, or a larger set's oracle.json) names cases A and B and a
relation (evals.grading.oracle.RELATIONS). Trial t of A in a variant is compared with trial t of B in the same
variant: pair_check() reads the level and the strictness of the advice each answer reports. Standard library
only; no model, no judge.
"""

from __future__ import annotations

import json
import os

from evals.grading import oracle as og
from evals.grading.checks import answer_text


def load_manifest(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict) or not isinstance(doc.get("pairs"), list):
        raise ValueError(f"{path}: not a rule-oracle manifest (no pairs)")
    return doc


def load_transcripts(run_dir: str) -> dict:
    """{(case id, variant, trial): transcript} of a run's transcripts folder."""
    folder = os.path.join(run_dir, "transcripts")
    out = {}
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith(".json"):
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            tr = json.load(fh)
        out[(str(tr.get("case_id")), str(tr.get("variant")), int(tr.get("trial") or 0))] = tr
    return out


def pair_results(manifest: dict, transcripts: dict) -> list[dict]:
    """One row per pair, variant and trial that has both answers: {pair, a, b, relation, variant, trial, passed,
    detail}."""
    rows = []
    for p in manifest["pairs"]:
        for (cid, variant, trial), tr_a in sorted(transcripts.items()):
            if cid != p["a"]:
                continue
            tr_b = transcripts.get((p["b"], variant, trial))
            if tr_b is None:
                continue
            if tr_a.get("error") or tr_b.get("error"):
                ok, detail = False, "a trial of the pair has a run error"
            else:
                ok, detail = og.pair_check(p["relation"], answer_text(tr_a), answer_text(tr_b))
            rows.append(
                {
                    "pair": p["pair"],
                    "a": p["a"],
                    "b": p["b"],
                    "relation": p["relation"],
                    "variant": variant,
                    "trial": trial,
                    "passed": ok,
                    "detail": detail,
                }
            )
    return rows


def report(rows: list[dict]) -> str:
    if not rows:
        return "no pair has both answers in this run"
    lines = [
        f"pair {r['pair']} {r['a']}/{r['b']} {r['relation']:15} {r['variant']:8} t{r['trial']} "
        f"{'pass' if r['passed'] else 'FAIL'}  {r['detail']}"
        for r in rows
    ]
    held = sum(r["passed"] for r in rows)
    lines.append(f"{held} of {len(rows)} pair trials hold their relation")
    return "\n".join(lines)
