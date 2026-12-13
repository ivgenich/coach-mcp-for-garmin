"""The table of a run's variants side by side: the tool-search arms and the skill variants (docs/evals-report.md).

    python -m evals.arms <run_dir> [--variants api_all,api_deferred,api_core]
    scripts/evals.sh arms <run_dir>

Offline: it reads the run's grades.jsonl, its transcripts and the cases. One row per variant (default: every variant
in the run), over the trials graded:
- pass rate: trials passed of trials graded, with the Wilson 95% interval;
- right first tool: of the trials whose case names a tool (first_tool, else the first of tools_all, else any of
  tools_any), the share whose first server tool call is it (ToolSearch and load_skill do not count as calls);
- searches a trial: the API tool searches (tool_searches) or the ToolSearch fake's calls, per trial;
- skill loads a trial: load_skill calls per trial (the skill variants);
- input tokens a trial: input, cache read and cache write tokens of the model calls, per trial;
- cost: per trial and in all (the model under test only; the judge's cost is in summary.json).

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from evals.grading.aggregate import wilson
from evals.grading.checks import LOADER_TOOLS
from evals.grading.report import read_grades

HEADER = (
    "| Variant | Trials | Pass rate (95% interval) | Right first tool | Searches a trial | Skill loads a trial "
    "| Input tokens a trial | Cost a trial | Cost |"
)
RULE = "|---|---|---|---|---|---|---|---|---|"


def expected_first(case) -> tuple:
    """The tools a right first call may be: (first_tool,), (tools_all[0],) or tools_any; () when the case names none."""
    exp = getattr(case, "expect", None)
    if exp is None:
        return ()
    if exp.first_tool:
        return (exp.first_tool,)
    if exp.tools_all:
        return (exp.tools_all[0],)
    return tuple(exp.tools_any or ())


def first_call(transcript: dict) -> str | None:
    """The first server tool the trial called (loader tools and calls refused as not loaded left out)."""
    for c in transcript.get("tool_calls") or []:
        if c.get("name") not in LOADER_TOOLS and not c.get("not_loaded"):
            return c.get("name")
    return None


def searches(transcript: dict) -> int:
    api = transcript.get("tool_searches")
    if isinstance(api, list):
        return len(api)
    return sum(1 for c in transcript.get("tool_calls") or [] if c.get("name") == "ToolSearch")


def input_tokens(transcript: dict) -> int:
    u = transcript.get("usage") or {}
    return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def rows(run_dir: str, cases: dict, only=None) -> list:
    """One dict per variant: the measures of the module docstring."""
    out: dict = {}
    for g in read_grades(run_dir):
        variant = g.get("variant")
        if only and variant not in only:
            continue
        path = os.path.join(run_dir, "transcripts", g.get("transcript") or "")
        try:
            with open(path, encoding="utf-8") as f:
                tr = json.load(f)
        except (OSError, ValueError):
            continue
        r = out.setdefault(
            variant,
            {
                "variant": variant,
                "trials": 0,
                "passed": 0,
                "named": 0,
                "first_ok": 0,
                "searches": 0,
                "skills": 0,
                "tokens": 0,
                "cost": 0.0,
            },
        )
        r["trials"] += 1
        r["passed"] += bool(g.get("passed"))
        case = cases.get(g.get("case_id"))
        if case is not None and hasattr(case, "for_variant"):
            case = case.for_variant(variant)
        want = expected_first(case)
        if want:
            r["named"] += 1
            r["first_ok"] += first_call(tr) in want
        r["searches"] += searches(tr)
        r["skills"] += sum(1 for c in tr.get("tool_calls") or [] if c.get("name") == "load_skill")
        r["tokens"] += input_tokens(tr)
        r["cost"] += float(tr.get("cost_usd") or 0.0)
    from evals.variants import NAMES

    order = list(only) if only else [v for v in NAMES if v in out] + sorted(v for v in out if v not in NAMES)
    return [out[v] for v in order if v in out]


def _pct(x) -> str:
    return "-" if x is None else f"{x:.0%}"


def render(table: list) -> str:
    lines = [HEADER, RULE]
    for r in table:
        n = r["trials"]
        lo, hi = wilson(r["passed"], n)
        first = f"{r['first_ok']} of {r['named']}" if r["named"] else "-"
        lines.append(
            f"| {r['variant']} | {n} | {r['passed']} of {n}, {_pct(r['passed'] / n if n else None)} "
            f"({_pct(lo)}-{_pct(hi)}) | {first} | {r['searches'] / n:.2f} | {r['skills'] / n:.2f} "
            f"| {r['tokens'] / n:,.0f} | ${r['cost'] / n:.4f} | ${r['cost']:.2f} |"
        )
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.arms", description=__doc__.split("\n\n")[0])
    p.add_argument("run_dir")
    p.add_argument("--variants", default=None, help="comma separated (default: every variant in the run)")
    args = p.parse_args(argv)
    if not os.path.isfile(os.path.join(args.run_dir, "grades.jsonl")):
        print(f"arms: no grades.jsonl in {args.run_dir}; grade the run first")
        return 2
    from evals.cases import load_cases, run_cases_dir

    folder, _ = run_cases_dir(args.run_dir)
    cases = {c.id: c for c in load_cases(folder or "evals/cases")}
    only = [v.strip() for v in args.variants.split(",") if v.strip()] if args.variants else None
    table = rows(args.run_dir, cases, only)
    if not table:
        print("arms: no graded trial of those variants")
        return 1
    print(render(table))
    return 0


if __name__ == "__main__":
    sys.exit(main())
