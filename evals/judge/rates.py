"""The judge's failure rates, corrected for its known errors.

A judge item's raw failure rate in a run is the share of its current verdicts that are "no". A judge that misses
failures, or flags good answers, moves that rate. Once an item has hand labels (evals/judge/calibration.json,
written by `label stats --write`), its sensitivity (the share of human "no" the judge also calls "no") and
specificity (the share of human "yes" it also calls "yes") are known, each with a Wilson 95% interval, and the
true failure rate can be estimated from the raw one (Rogan and Gladen, 1978). The sensitivity used is the one on
natural labels only (real trials, not seeded or engine-made failures, which are easier to catch and would make the
judge look better than it is); the pooled and the seeded sensitivity are shown next to it. The specificity is
taken over all labels:

    corrected = (raw + specificity - 1) / (sensitivity + specificity - 1), clipped to [0, 1]

Its 95% interval comes from the delta method over the three estimates (the run's raw rate and the two from the
labels), each taken with two pseudo-successes and two pseudo-failures (Agresti-Coull), so a perfect score on few
labels still leaves a width; when those padded estimates sum to 1 or less (few labels near chance) the point is
kept and its interval is the whole [0, 1]. An item without labels is "not calibrated"; one whose labels hold no
natural human "no" or no human "yes" lacks the sensitivity or the specificity; a judge whose sensitivity plus
specificity is 1 or less does no better than chance, and the rate cannot be corrected.

    python -m evals.judge.rates <run_dir>      per item: raw rate, sensitivity, specificity, corrected rate
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

from evals.grading.aggregate import wilson
from evals.grading.judge import (
    CALIBRATION_PATH,
    current_verdicts,
    item_hashes,
    load_calibration,
    prompt_fingerprint,
    run_rubric_hash,
)
from evals.grading.report import _read_json, read_grades

Z = 1.96


def _ac(successes: int, n: int) -> tuple[float, int]:
    """The Agresti-Coull estimate and its n: two pseudo-successes and two pseudo-failures."""
    return (successes + 2) / (n + 4), n + 4


def _rate(hits: int, n: int) -> dict:
    low, high = wilson(hits, n)
    return {"value": hits / n if n else None, "hits": hits, "n": n, "ci95": [low, high]}


def _split_sensitivity(split) -> dict:
    """The sensitivity of one label split (calibration.json's per_item "natural" or "seeded": its human "no"
    count and the judge's recall on them)."""
    split = split if isinstance(split, dict) else {}
    n, recall = int(split.get("human_no") or 0), split.get("no_recall")
    return _rate(round(recall * n) if n and recall is not None else 0, n if recall is not None else 0)


def accuracy(m: dict) -> dict:
    """Sensitivity and specificity, with counts and Wilson intervals, from one item's calibration counts ("no" is
    the failure the judge must catch); a value is None when its labels are missing. "sensitivity" is over natural
    labels only (the one the correction uses); "sensitivity_pooled" and "sensitivity_seeded" are shown beside it."""
    caught, missed = int(m.get("both_no") or 0), int(m.get("judge_missed") or 0)
    passed, false_no = int(m.get("both_yes") or 0), int(m.get("judge_false_no") or 0)
    return {
        "sensitivity": _split_sensitivity(m.get("natural")),
        "sensitivity_pooled": _rate(caught, caught + missed),
        "sensitivity_seeded": _split_sensitivity(m.get("seeded")),
        "specificity": _rate(passed, passed + false_no),
    }


def corrected(no: int, judged: int, acc: dict) -> dict | None:
    """The corrected failure rate and its 95% interval from `no` judge "no" among `judged` verdicts and the item's
    accuracy (accuracy()); None when it cannot be corrected (no verdict, missing labels, or a judge at chance). When
    the Agresti-Coull estimates sum to 1 or less the interval is the whole [0, 1]."""
    se, sp = acc["sensitivity"], acc["specificity"]
    if not judged or se["value"] is None or sp["value"] is None:
        return None
    raw, sens, spec = no / judged, se["value"], sp["value"]
    denom = sens + spec - 1
    if denom <= 0:
        return None
    point = min(1.0, max(0.0, (raw + spec - 1) / denom))
    q, nq = _ac(no, judged)
    s, ns = _ac(se["hits"], se["n"])
    c, nc = _ac(sp["hits"], sp["n"])
    ac_denom = s + c - 1
    if ac_denom <= 0:
        return {"value": point, "ci95": [0.0, 1.0]}
    p = min(1.0, max(0.0, (q + c - 1) / ac_denom))
    var = (q * (1 - q) / nq + p * p * s * (1 - s) / ns + (1 - p) ** 2 * c * (1 - c) / nc) / ac_denom**2
    half = Z * math.sqrt(var)
    return {"value": point, "ci95": [max(0.0, point - half), min(1.0, point + half)]}


def run_counts(run_dir) -> dict:
    """{item: {"judged", "no", "stale"}} of a run: judged and no count its current judge verdicts only, stale the
    verdicts made under another wording of the item or another judge prompt."""
    run_dir = Path(run_dir)
    rubric = run_rubric_hash(_read_json(run_dir / "config.json", {}) or {})
    out: dict = {}
    for row in read_grades(run_dir):
        current = current_verdicts(row, rubric)
        for c in row.get("checks") or []:
            item = str(c.get("name", "")).removeprefix("judge:")
            if c.get("kind") != "judge":
                continue
            entry = out.setdefault(item, {"judged": 0, "no": 0, "stale": 0})
            if item in current:
                entry["judged"] += 1
                entry["no"] += not c.get("passed")
            else:
                entry["stale"] += 1
    return out


def item_rates(run_dir, calibration_path=CALIBRATION_PATH) -> dict:
    """Per judge item of the run: judged, no, raw (with its Wilson interval), the item's accuracy (None when it has
    no current labels) and the corrected rate (None when it cannot be corrected)."""
    per_item = load_calibration(calibration_path).get("per_item") or {}
    hashes, prompt = item_hashes(), prompt_fingerprint()["hash"]
    out = {}
    for item, n in sorted(run_counts(run_dir).items()):
        m = per_item.get(item) or {}
        # labels made under another wording of the item or another judge prompt say nothing about this judge
        fresh = m.get("item_hash") == hashes.get(item) and m.get("judge_prompt_hash") == prompt
        acc = accuracy(m) if fresh and m.get("n") else None
        out[item] = {
            **n,
            "raw": n["no"] / n["judged"] if n["judged"] else None,
            "raw_ci95": list(wilson(n["no"], n["judged"])),
            "accuracy": acc,
            "corrected": corrected(n["no"], n["judged"], acc) if acc else None,
        }
    return out


def _pct(x) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def _with_ci(value, ci) -> str:
    return _pct(value) + ("" if not ci or ci[0] is None else f" ({_pct(ci[0])}-{_pct(ci[1])})")


def _accuracy_text(acc: dict | None) -> str:
    if acc is None:
        return "not calibrated (no labels)"
    parts = []
    for name, label in (
        ("sensitivity", "sensitivity (natural)"),
        ("sensitivity_pooled", "pooled"),
        ("sensitivity_seeded", "seeded"),
        ("specificity", "specificity"),
    ):
        a = acc.get(name)
        if a is None:
            continue
        shown = "no labels for it" if a["value"] is None else f"{_with_ci(a['value'], a['ci95'])}, {a['hits']}/{a['n']}"
        parts.append(f"{label} {shown}")
    return "; ".join(parts)


def accuracy_line(m: dict) -> str:
    """One item's sensitivity and specificity with intervals, from its calibration counts (label stats)."""
    return _accuracy_text(accuracy(m))


def lines(rates: dict) -> list:
    """The text lines of item_rates()."""
    if not rates:
        return ["No judge verdict in this run."]
    out = []
    for item, r in rates.items():
        if r["stale"]:
            why = "made under another wording of the item or another judge prompt; judge the run again to count them"
            out.append(f"{item}: {r['stale']} stale verdict(s) not counted ({why})")
        if not r["judged"]:
            continue
        out.append(
            f"{item}: judge 'no' {r['no']} of {r['judged']}, raw failure rate {_with_ci(r['raw'], r['raw_ci95'])}"
        )
        out.append(f"  {_accuracy_text(r['accuracy'])}")
        if r["corrected"] is not None:
            out.append(f"  corrected failure rate {_with_ci(r['corrected']['value'], r['corrected']['ci95'])}")
        elif r["accuracy"] is not None:
            out.append("  corrected failure rate: cannot be computed (no 'yes' or natural 'no' labels, or at chance)")
    return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or not Path(argv[0]).is_dir():
        print("usage: python -m evals.judge.rates <run_dir>", file=sys.stderr)
        return 2
    for line in lines(item_rates(argv[0])):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
