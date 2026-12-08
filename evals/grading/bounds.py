"""What a run of clean trials proves: the exact one-sided lower bound on a pass rate.

A case that passes 10 of 10 trials has not shown a 100% pass rate. The exact (Clopper-Pearson) one-sided bound
says how low the true rate can still be at 95% confidence: 10 of 10 shows at least 74%, and it takes 59 of 59 to
show 95%. lower_bound() is that bound for any k of n, clean_trials_for() the clean trials a target rate needs,
and all_trials_md() the summary.md table of the all-trials cases.
"""

import math

CONFIDENCE = 0.95


def _tail(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


def lower_bound(k: int, n: int, confidence: float = CONFIDENCE) -> float | None:
    """The exact one-sided lower confidence bound on a pass rate after k passes in n trials (Clopper-Pearson):
    the rate p at which k or more passes would happen with probability 1 - confidence. None when n is 0."""
    if n <= 0:
        return None
    if not 0 <= k <= n:
        raise ValueError(f"{k} passes in {n} trials")
    alpha = 1 - confidence
    if k == 0:
        return 0.0
    if k == n:
        return alpha ** (1 / n)
    low, high = 0.0, 1.0
    for _ in range(60):  # bisection: the tail grows with p
        mid = (low + high) / 2
        if _tail(k, n, mid) < alpha:
            low = mid
        else:
            high = mid
    return low


def clean_trials_for(rate: float, confidence: float = CONFIDENCE) -> int:
    """The fewest trials that, all passed, show a pass rate of at least `rate` at `confidence`."""
    if not 0 < rate < 1:
        raise ValueError("rate must be between 0 and 1")
    return math.ceil(math.log(1 - confidence) / math.log(rate))


def _pct(x: float) -> str:
    return f"{math.floor(100 * x)}%"  # rounded down: a bound is never shown higher than it is


def bound_text(k: int, n: int, confidence: float = CONFIDENCE) -> str:
    """E.g. "10 of 10 shows at least 74% at 95% confidence"; "-" with no trial."""
    low = lower_bound(k, n, confidence)
    if low is None:
        return "-"
    return f"{k} of {n} shows at least {_pct(low)} at {_pct(confidence)} confidence"


def honest_line(k: int, n: int, target: float = 0.95, confidence: float = CONFIDENCE) -> str:
    """The bound of k of n and what a target needs, e.g. "10 of 10 shows at least 74% at 95% confidence; 59 of 59
    shows 95%"."""
    need = clean_trials_for(target, confidence)
    return f"{bound_text(k, n, confidence)}; {need} of {need} shows {_pct(target)}"


def all_trials_md(results) -> list:
    """The summary.md section of the all-trials case-variants: passed trials and the rate they show at least;
    nothing when the run has none."""
    rows = [r for r in results if r.get("all_trials_must_pass")]
    if not rows:
        return []
    need = clean_trials_for(0.95)
    lines = [
        "## All-trials cases: what the trials show",
        "",
        "The exact one-sided (Clopper-Pearson) 95% lower bound on each case's pass rate: a clean 10 of 10 shows at "
        f"least 74%, not 100%; {need} of {need} shows 95%.",
        "",
        "| case | variant | passed trials | pass rate at least |",
        "|---|---|---|---|",
    ]
    for r in rows:
        low = lower_bound(r["passes"], r["graded"])
        shown = "-" if low is None else _pct(low)
        lines.append(f"| {r['case_id']} | {r['variant']} | {r['passes']}/{r['graded']} | {shown} |")
    lines.append("")
    return lines
