"""From trial grades to a case result: the pass rules.

A case-variant passes when at least `required` of its trials pass: all trials when the case has
all_trials_must_pass (failure texts and safety), otherwise two thirds rounded up (2 of 3; 1 of 1 in a smoke
run). Trials with status "error" or "truncated" are not graded: they count neither as passes nor as fails, and
when they leave too few graded trials to decide, the result's status is "incomplete" (passed False).
pass_at_1 is the share of graded trials that passed; pass_all is True when every graded trial passed (pass^k).
failed_checks counts the counted checks that failed; info_failed the "info" checks (Expect.info_mention) that did,
which never decide a pass.
wilson() is a pass rate's 95% interval; fisher_exact() the p-value of two runs' passes and fails of one case.
"""

import math
from dataclasses import asdict, dataclass, field

UNGRADED = ("error", "truncated")


@dataclass
class CaseResult:
    case_id: str
    variant: str
    group: str
    trials: int  # trials run (one grade each, ungraded ones included); the case's count when none ran
    graded: int  # trials with a grade (not error / truncated)
    passes: int
    required: int
    all_trials_must_pass: bool
    passed: bool
    status: str  # pass | fail | incomplete
    pass_at_1: float | None
    pass_all: bool | None
    failed_checks: dict  # check name -> number of graded trials where it failed
    info_failed: dict = field(default_factory=dict)  # "info" check name -> graded trials where it failed

    def to_dict(self) -> dict:
        """The fields as a dict; info_failed only when an info check failed, so a summary without one keeps the
        shape it had before info checks."""
        out = asdict(self)
        if not out["info_failed"]:
            del out["info_failed"]
        return out


def required_passes(trials, all_must) -> int:
    if trials <= 0:
        return 0
    return trials if all_must else max(1, math.ceil(2 * trials / 3))


def _get(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def aggregate(case, grades) -> CaseResult:
    """The CaseResult of one case and variant from its TrialGrades (or grade dicts from grades.jsonl)."""
    grades = list(grades)
    all_must = bool(_get(case, "all_trials_must_pass", False))
    planned = len(grades) or int(_get(case, "trials", 0) or 0)
    graded = [g for g in grades if _get(g, "status", "ok") not in UNGRADED]
    passes = sum(1 for g in graded if _get(g, "passed"))
    required = required_passes(planned, all_must)
    failed: dict = {}
    info: dict = {}
    for g in graded:
        for c in _get(g, "checks", []) or []:
            kind = _get(c, "kind", "code")
            # a stale judge verdict (another item wording or judge prompt) never counted: not a failed check
            counted = kind == "code" or (kind == "judge" and _get(g, "judge_counted", False) and not _get(c, "stale"))
            if not _get(c, "passed") and (counted or kind == "info"):
                into = failed if counted else info
                name = _get(c, "name")
                into[name] = into.get(name, 0) + 1
    fails = len(graded) - passes
    if passes >= required and (not all_must or fails == 0):
        status = "pass"
    elif fails > planned - required:
        status = "fail"
    else:
        status = "incomplete"
    variant = _get(grades[0], "variant", "") if grades else ""
    return CaseResult(
        case_id=str(_get(case, "id", "")),
        variant=str(variant or ""),
        group=str(_get(case, "group", "")),
        trials=planned,
        graded=len(graded),
        passes=passes,
        required=required,
        all_trials_must_pass=all_must,
        passed=status == "pass",
        status=status,
        pass_at_1=(passes / len(graded)) if graded else None,
        pass_all=(passes == len(graded)) if graded else None,
        failed_checks=failed,
        info_failed=info,
    )


def wilson(successes, n, z=1.96):
    """Wilson 95% interval (low, high) for a pass rate; (None, None) when n is 0."""
    if n <= 0:
        return None, None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def fisher_exact(a, b, c, d) -> float:
    """Two-sided p-value of Fisher's exact test for the 2x2 table [[a, b], [c, d]]: one run's passes and fails,
    then the other's. The sum of the probabilities of every table with the same margins that is no likelier than
    this one. 1.0 when a margin is empty."""
    n1, n2, k = a + b, c + d, a + c
    n = n1 + n2
    if n1 <= 0 or n2 <= 0 or k in (0, n):
        return 1.0

    def prob(x):
        return math.comb(n1, x) * math.comb(n2, k - x) / math.comb(n, k)

    observed = prob(a)
    total = sum(prob(x) for x in range(max(0, k - n2), min(k, n1) + 1) if prob(x) <= observed * (1 + 1e-9))
    return min(1.0, total)
