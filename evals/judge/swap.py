"""The judge-swap check: judge a run's stored transcripts with another judge model and measure the agreement.

    python -m evals.judge.rejudge <run_dir> --swap claude-opus-5-5 --dry-run        the calls and their cost
    python -m evals.judge.rejudge <run_dir> --swap claude-opus-5-5 --max-usd 3      live (needs ANTHROPIC_API_KEY)

A verdict that changes with the judge model is a verdict about the judge, not about the answer. The swap sends
every judged trial to the other model with the same rubric and judge prompt, writes nothing into the run, and
compares each item's new verdicts with the run's current ones (a stale stored verdict is left out): the number of
pairs, raw agreement, Cohen's kappa, and how many the new judge flipped each way. agreement() is the offline part:
it takes two lists of grade rows.
"""

from __future__ import annotations

from evals.grading.judge import current_verdicts


def _verdicts(rows, run_rubric=None, current_only=True) -> dict:
    """{(case_id, variant, trial, item): passed} of the judge checks in grade rows (only current ones when asked)."""
    out = {}
    for row in rows:
        keep = current_verdicts(row, run_rubric) if current_only else None
        for c in row.get("checks") or []:
            name = str(c.get("name", ""))
            if c.get("kind") != "judge" or not name.startswith("judge:"):
                continue
            item = name[6:]
            if keep is not None and item not in keep:
                continue
            out[(row.get("case_id"), row.get("variant"), row.get("trial"), item)] = bool(c.get("passed"))
    return out


def agreement(stored_rows, new_rows, run_rubric=None) -> dict:
    """Per item: {"n", "agree", "agreement", "kappa", "yes_to_no", "no_to_yes"} of the stored (current) verdicts
    against the new ones, on the trial items both have. A new row whose judge call failed (judge_error) is left
    out."""
    from evals.judge.label import cohen_kappa  # label imports rejudge, which imports this module lazily

    stored = _verdicts(stored_rows, run_rubric)
    new = _verdicts([r for r in new_rows if not r.get("judge_error")], current_only=False)
    pairs: dict = {}
    for key in sorted(set(stored) & set(new), key=str):
        pairs.setdefault(key[3], []).append((stored[key], new[key]))
    out = {}
    for item, ps in sorted(pairs.items()):
        agree = sum(1 for a, b in ps if a == b)
        out[item] = {
            "n": len(ps),
            "agree": agree,
            "agreement": agree / len(ps),
            "kappa": cohen_kappa(ps),
            "yes_to_no": sum(1 for a, b in ps if a and not b),
            "no_to_yes": sum(1 for a, b in ps if not a and b),
        }
    return out


def lines(result: dict, stored_model, new_model) -> list:
    if not result:
        return ["No trial item has a current stored verdict and a new one: nothing to compare."]
    out = [f"Judge swap: {stored_model or 'the stored judge'} against {new_model}"]
    for item, r in result.items():
        kappa = "undefined" if r["kappa"] is None else f"{r['kappa']:.2f}"
        out.append(
            f"  {item}: {r['agree']} of {r['n']} agree ({100 * r['agreement']:.0f}%), kappa {kappa}; "
            f"the new judge turned {r['yes_to_no']} yes into no and {r['no_to_yes']} no into yes"
        )
    return out
