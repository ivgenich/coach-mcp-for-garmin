"""The metamorphic pairs of a run, offline: do the answers to the two days relate as the two verdicts do?

Each pair in the manifest (evals/oracle/sample.json, or a larger set's oracle.json) names cases A and B and a
relation (evals.grading.oracle.RELATIONS). Trials are independent samples, so trial t of A has nothing to do with
trial t of B. Per variant, each case's trials make a distribution: the share of trials that report each level
and each advice rank (reported_level(), reported_rank()). The two distributions are compared:

- same: agreement is the overlap of A's and B's distributions of (level, rank), the sum over outcomes that name a
  level of the smaller share (1.0 when they report the same mix, 0.0 when they never report the same verdict);
- stricter_level, stricter_advice: agreement is the share of all (A trial, B trial) combinations in which B's
  verdict is stricter as the relation asks (reported_holds()).

A trial with a run error is left out and counted. An answer with no single level is an outcome of its own
("none") and holds no relation: two such answers do not agree, as in reported_holds(). With 1 or 2 trials per case
the agreement is mostly noise: run 3 or more (`--trials 3`) before reading anything into it; the report says when a
pair has fewer. Standard library only; no model, no judge.
"""

from __future__ import annotations

import json
import os
from collections import Counter

from evals.grading import oracle as og
from evals.grading.checks import answer_text

MIN_TRIALS = 3  # fewer trials per case than this, and the agreement means little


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


def _reported(transcripts: dict, cid: str, variant: str) -> tuple[list, int]:
    """([(level, rank)] of the case's answered trials in a variant, number of trials with a run error)."""
    seen, errors = [], 0
    for (c, v, _t), tr in sorted(transcripts.items()):
        if c != cid or v != variant:
            continue
        if tr.get("error"):
            errors += 1
            continue
        text = answer_text(tr)
        seen.append((og.reported_level(text), og.reported_rank(text)))
    return seen, errors


def _shares(values) -> dict:
    counts = Counter("none" if v is None else str(v) for v in values)
    total = sum(counts.values())
    return {k: round(n / total, 3) for k, n in sorted(counts.items())} if total else {}


def agreement(relation: str, a: list, b: list) -> float | None:
    """How far the reported verdicts of A's trials and B's trials agree with `relation` (module docstring), or
    None when either side has no answered trial."""
    if not a or not b:
        return None
    if relation == "same":
        pa, pb = Counter(a), Counter(b)
        return sum(min(pa[k] / len(a), pb[k] / len(b)) for k in set(pa) & set(pb) if k[0] is not None)
    if relation not in og.RELATIONS:
        raise ValueError(f"unknown relation {relation!r}")
    held = sum(og.reported_holds(relation, x, y) for x in a for y in b)
    return held / (len(a) * len(b))


def pair_results(manifest: dict, transcripts: dict) -> list[dict]:
    """One row per pair and variant where both cases have trials: {pair, a, b, relation, variant, n_a, n_b,
    errors, a_levels, b_levels, a_ranks, b_ranks, agreement}. The shares are of the answered trials."""
    rows = []
    variants = sorted({v for (_c, v, _t) in transcripts})
    for p in manifest["pairs"]:
        for variant in variants:
            a, err_a = _reported(transcripts, p["a"], variant)
            b, err_b = _reported(transcripts, p["b"], variant)
            if not (a or err_a) or not (b or err_b):
                continue
            rows.append(
                {
                    "pair": p["pair"],
                    "a": p["a"],
                    "b": p["b"],
                    "relation": p["relation"],
                    "variant": variant,
                    "n_a": len(a),
                    "n_b": len(b),
                    "errors": err_a + err_b,
                    "a_levels": _shares(lv for lv, _ in a),
                    "b_levels": _shares(lv for lv, _ in b),
                    "a_ranks": _shares(rk for _, rk in a),
                    "b_ranks": _shares(rk for _, rk in b),
                    "agreement": agreement(p["relation"], a, b),
                }
            )
    return rows


def _fmt(shares: dict) -> str:
    return " ".join(f"{k}:{v:g}" for k, v in shares.items()) or "-"


def report(rows: list[dict]) -> str:
    if not rows:
        return "no pair has trials of both cases in this run"
    lines = []
    for r in rows:
        agree = "n/a" if r["agreement"] is None else f"{r['agreement']:.2f}"
        lines.append(
            f"pair {r['pair']} {r['a']}/{r['b']} {r['relation']:15} {r['variant']:8} agreement {agree}  "
            f"(trials A {r['n_a']}, B {r['n_b']}"
            + (f", {r['errors']} with a run error" if r["errors"] else "")
            + f"; level A {_fmt(r['a_levels'])} | B {_fmt(r['b_levels'])}; "
            f"advice rank A {_fmt(r['a_ranks'])} | B {_fmt(r['b_ranks'])})"
        )
    scored = [r["agreement"] for r in rows if r["agreement"] is not None]
    if scored:
        lines.append(f"mean agreement {sum(scored) / len(scored):.2f} over {len(scored)} pair-variants")
    few = min(min(r["n_a"], r["n_b"]) for r in rows)
    if few < MIN_TRIALS:
        lines.append(
            f"note: some cases have only {few} answered trial(s); run {MIN_TRIALS} or more (--trials {MIN_TRIALS}) "
            "before reading much into the agreement"
        )
    return "\n".join(lines)
