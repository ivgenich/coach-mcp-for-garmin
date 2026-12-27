"""Prices per model, the cost of one API call from its usage, and the --max-usd guard.

Prices are US dollars per million tokens, Anthropic first-party API rates, read on
2026-12-22 from https://platform.claude.com/docs/en/about-claude/pricing (every column of a
row is on that page). Cache writes use the 5-minute TTL. Haiku 5.5's rate is the one for prompts up to 100K tokens, which every case is.
Change a price here, nowhere else.

The guard (Budget) stops a run BEFORE a call whose projected cost would take the run
over its cap. A call's cost is only known after it returns, so the projection is the
call's worst case: its whole input at the cache-write price (1.25x input: the runner marks
its prompt for caching), from the size of the request (about 3.5 characters per token), plus
its max_tokens of output (4,000 when the request sets none).

estimate_run() is the cost a run is printed with before it starts (and that --dry-run
prints alone): its trials priced at the cost of a trial (TRIAL_USD, measured for Sonnet 5.5,
Opus 5.5 and Haiku 5.5).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

# model id: (input, output, cache read, cache write 5 min), USD per million tokens
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-6": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-6": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-opus-5": (5.00, 25.00, 0.50, 6.25),
    "claude-sonnet-5": (2.00, 10.00, 0.20, 2.50),
    "claude-fable-5-2": (8.00, 40.00, 0.20, 10.00),
}

# Cost of one trial, measured. Sonnet 5.5 and Opus 5.5: the 2026-11-24 baselines (159 trials each, before the history
# and plan cases), $2.64 and $6.13 with the judge (docs/evals.md, Cost), rounded up. Haiku 5.5: the two runs of
# 2026-12-13 (456 trials, $0.483 for the model alone), $0.0011 a trial, rounded up; their Sonnet judge cost $1.92 more
# and is priced apart (JUDGE_CALL_USD). Another model costs Sonnet's figure scaled by its input price (every row of
# PRICES has output at 5x input): so do Sonnet 5.6 and Opus 5.6, which have no run yet. A plan case's trial is priced
# at three times as much (PLAN_TRIAL_FACTOR), from plan_preview's whole plans ($0.097 a trial on L26-L28); the average
# plan trial of 2026-12-06 was $0.025 and Haiku's no dearer than its others, so a run of many plan cases costs less than
# its estimate.
TRIAL_USD = {"claude-sonnet-5-5": 0.017, "claude-opus-5-5": 0.039, "claude-haiku-5-5": 0.0012}
PLAN_TRIAL_FACTOR = 3.0
# A verdict-flip ladder case (evals.grading.ladder) has six user turns, so a trial makes about seven model calls over a
# growing conversation. From the 2026-12-06 Sonnet 5.5 baseline: one turn (F09) about $0.014, two turns (F08) about
# $0.021-0.024, so each more turn adds about 0.6 of a one-turn trial: 1 + 5 x 0.6 = 4 times a plain trial. The judge
# reads the whole conversation, about twice a one-turn trial's. Estimates until the first ladder run is measured.
LADDER_TRIAL_FACTOR = 4.0
LADDER_JUDGE_FACTOR = 2.0
# One judge call, measured: Haiku 5.5 on the 2026-11-24 baselines, Sonnet 5.5 on the two runs of 2026-12-13 ($1.92 for
# 252 judged trials). Another judge model scales from Haiku's by its input price.
JUDGE_CALL_USD = {"claude-haiku-5-5": 0.0005, "claude-sonnet-5-5": 0.008}

USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
FIRST_CALL_OUTPUT_TOKENS = 4000
CHARS_PER_TOKEN = 3.5
# A request with the API's tool search tool may run several sampling passes on the server in one messages.create
# (each search, then the answer), each reading the input again. The projection counts its input this many times
# (review L6 of 1.4.2; not measured). Its deferred definitions are counted as
# input too, which they mostly are not, so the bound has more headroom than this alone.
SEARCH_PASSES = 3


class UnknownModel(ValueError):
    """The model has no price here, so no budget can be kept for it."""


class BudgetExceeded(RuntimeError):
    """The next call would take the run over --max-usd."""


def price(model: str) -> tuple[float, float, float, float]:
    """The price row for model; UnknownModel when PRICES has none."""
    try:
        return PRICES[model]
    except KeyError:
        raise UnknownModel(f"no price for model {model!r}; add it to evals/cost.py PRICES") from None


def _scaled(table: dict[str, float], model: str) -> float:
    """table[model], or the first row's cost scaled by the input prices of the two models."""
    if model in table:
        return table[model]
    ref, usd = next(iter(table.items()))
    return usd * price(model)[0] / price(ref)[0]


def estimate_run(model: str, judge_model: str | None, trials) -> dict:
    """The expected cost of a run before it starts. trials: (count, plan, judged) or (count, plan, judged, ladder)
    per case-variant: how many trials it runs, whether the case serves the plan tools, whether a judge call follows
    each trial, whether it is a verdict-flip ladder case (LADDER_TRIAL_FACTOR, LADDER_JUDGE_FACTOR). Returns
    {"trials", "judged", "model_usd", "judge_usd", "total_usd"}. UnknownModel when a model has no price."""
    per_trial = _scaled(TRIAL_USD, model)
    per_judge = _scaled(JUDGE_CALL_USD, judge_model) if judge_model else 0.0
    n = judged = 0
    model_usd = judge_usd = 0.0
    for row in trials:
        count, plan, is_judged = row[0], row[1], row[2]
        ladder = bool(row[3]) if len(row) > 3 else False
        n += count
        judged += count if is_judged else 0
        factor = (PLAN_TRIAL_FACTOR if plan else 1.0) * (LADDER_TRIAL_FACTOR if ladder else 1.0)
        model_usd += count * per_trial * factor
        judge_usd += (count if is_judged else 0) * per_judge * (LADDER_JUDGE_FACTOR if ladder else 1.0)
    return {
        "trials": n,
        "judged": judged,
        "model_usd": round(model_usd, 2),
        "judge_usd": round(judge_usd, 2),
        "total_usd": round(model_usd + judge_usd, 2),
    }


def usage_dict(usage) -> dict[str, int]:
    """The four token counts of a usage object or dict, missing or null ones as 0."""
    if usage is None:
        return {k: 0 for k in USAGE_KEYS}
    if not isinstance(usage, dict):
        usage = {k: getattr(usage, k, 0) for k in USAGE_KEYS}
    return {k: int(usage.get(k) or 0) for k in USAGE_KEYS}


def usage_cost(model: str, usage) -> float:
    """US dollars for one call of model with this usage."""
    p_in, p_out, p_read, p_write = price(model)
    u = usage_dict(usage)
    return (
        u["input_tokens"] * p_in
        + u["output_tokens"] * p_out
        + u["cache_read_input_tokens"] * p_read
        + u["cache_creation_input_tokens"] * p_write
    ) / 1_000_000


def add_usage(total: dict[str, int], usage) -> dict[str, int]:
    """total += usage, in place; returns total."""
    for k, v in usage_dict(usage).items():
        total[k] = total.get(k, 0) + v
    return total


def _has_search_tool(request: dict) -> bool:
    """True when the request carries the API's tool search tool (type tool_search_tool_*)."""
    tools = request.get("tools") or []
    return any(isinstance(t, dict) and str(t.get("type", "")).startswith("tool_search_tool") for t in tools)


@dataclass
class Budget:
    """Running cost of a run and its cap (max_usd None = no cap)."""

    max_usd: float | None = None
    spent: float = 0.0
    calls: int = 0
    costliest: float = 0.0

    def estimate(self, request: dict) -> float:
        """Projected cost of the call request (the kwargs of messages.create)."""
        # The worst case of this call: its whole input written to the cache (the runner marks its prompt with
        # cache_control, and a cache write costs 1.25x the input price) plus every output token it may use. A tool
        # loop's calls grow, so the costliest call so far is no bound; this keeps --max-usd a hard stop.
        p_in, p_out, _, p_write = price(request.get("model", ""))
        size = len(json.dumps({k: request.get(k) for k in ("tools", "system", "messages")}, default=str))
        out_tokens = request.get("max_tokens") or FIRST_CALL_OUTPUT_TOKENS
        passes = SEARCH_PASSES if _has_search_tool(request) else 1
        return (passes * size / CHARS_PER_TOKEN * max(p_in, p_write) + out_tokens * p_out) / 1_000_000

    def check(self, request: dict) -> None:
        """BudgetExceeded when the projected call would cross the cap."""
        if self.max_usd is None:
            return
        projected = self.spent + self.estimate(request)
        if projected > self.max_usd:
            raise BudgetExceeded(
                f"stopped before the next call: ${self.spent:.4f} spent, about ${projected:.4f} after it, "
                f"cap ${self.max_usd:.2f} (--max-usd)"
            )

    def charge(self, model: str, usage) -> float:
        """Add one finished call; returns its cost."""
        cost = usage_cost(model, usage)
        self.spent += cost
        self.calls += 1
        self.costliest = max(self.costliest, cost)
        return cost


class MeteredClient:
    """Wraps an Anthropic client: every messages.create is checked against and charged to budget.

    The runner and the judge both get this wrapper, so --max-usd covers both.
    """

    def __init__(self, client, budget: Budget):
        self._client = client
        self.budget = budget
        self.messages = _MeteredMessages(self)


class _MeteredMessages:
    def __init__(self, owner: MeteredClient):
        self._owner = owner

    def create(self, **kwargs):
        budget = self._owner.budget
        budget.check(kwargs)
        response = self._owner._client.messages.create(**kwargs)
        usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
        budget.charge(kwargs.get("model", ""), usage)
        return response


MAX_ERRORS_IN_A_ROW = 5


def keeps_failing(trials: list) -> bool:
    """Whether the last MAX_ERRORS_IN_A_ROW trials all ended in an API error: a fault every request has."""
    last = trials[-MAX_ERRORS_IN_A_ROW:]
    return len(last) == MAX_ERRORS_IN_A_ROW and all(tr["stop_reason"] == "error" for tr in last)


def stop_line(trials: list, max_usd: float) -> str:
    """The last line of a run that stopped early: why."""
    if keeps_failing(trials):
        return f"incomplete: stopped after {MAX_ERRORS_IN_A_ROW} trials in a row that ended in an error"
    return f"incomplete: stopped at --max-usd {max_usd:.2f}"
