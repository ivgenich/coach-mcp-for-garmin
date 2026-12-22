"""The release gate on an eval run: read a run folder, exit non-zero when a gating case fails.

    python -m evals.gate <run_dir> [--rules evals/gate.toml] [--allow-subset | --as-baseline] [--until-baseline]
    scripts/evals.sh gate <run_dir>

Offline: it reads grades.jsonl and config.json only, so no key and no cost. It fails when:

- the run has no config.json (it cannot tell whether the run finished), stopped early (config.json "complete":
  false) or has no graded trial;
- the run is a replay (config.json "replay": recorded answers, not a live run), or every one of its case-variants
  is in a report_only variant (nothing in it is gated);
- the run's plan (config.json "plan") leaves out a case-variant of the default plan (every case in evals/cases with
  its variants and trials), or runs one with fewer trials, unless --allow-subset (a partial run is then reported,
  not failed);
- an all-trials case-variant (safety, failure texts, R06-R08) failed a graded trial, or had too few graded trials
  to decide (status "incomplete"), unless its variant is in evals/gate.toml's report_only_variants (a known limit:
  printed, not gated);
- a group's other case-variants passed below the group's share in evals/gate.toml (a group with fewer than its
  min_case_variants is reported, not gated; a report_only variant's case-variants count in no group).

--as-baseline is release-check R15's reading of the committed full baseline: cases added after it was recorded are
gaps, so they are named and allowed, but only up to max_plan_gap (evals/gate.toml) of the default plan's
case-variants; above that the run is no full baseline and the gate fails. There a planned case-variant without a graded trial is a gap too.

gated_after_first_live_run (evals/gate.toml) names report-only variants that become gated once a live run of them is
a committed baseline that passes; the gate prints a line for each in the run.

--until-baseline is for the Evals workflow and release-check R15: while release_baseline in evals/gate.toml is empty
(no full baseline is committed), a failed gate is reported and exits 0, and the output says so; once a full
baseline is named there, the flag changes nothing.

A judge verdict counts here exactly as in the grades: only for a calibrated rubric item (docs/evals.md, "Judge
calibration"). A trial whose judge call failed (judge_error) is decided by its code checks; the gate prints how
many there are, for reading only. The gate prints, per all-trials case-variant, the exact one-sided lower bound its trials show
(evals.grading.bounds: 10 of 10 shows at least 74% at 95% confidence; 59 of 59 shows 95%), and per judge item the
raw and the corrected failure rate (evals.judge.rates). Each variant's pass share over the other case-variants is
printed too, for reading only: a regression in one variant can hide in a group's pooled share.

Exit status: 0 the gate passed; 1 it failed; 2 bad usage (no such folder, no grades, a bad rules file: groups not
a table, no groups.default, a share outside 0-1, an unknown variant in report_only_variants).
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path

from evals.grading.bounds import bound_text, honest_line
from evals.grading.report import _read_json, case_results, read_grades
from evals.judge import rates
from evals.variants import VARIANTS

RULES_PATH = Path(__file__).resolve().parent / "gate.toml"
CASES_DIR = Path(__file__).resolve().parent / "cases"


REPORT_ONLY = (
    "REPORT ONLY: this failure stops nothing yet, because no full baseline is committed "
    "(release_baseline in evals/gate.toml is empty)."
)


class RulesError(ValueError):
    pass


def load_rules(path=RULES_PATH) -> dict:
    """{"min_case_variants": int, "groups": {group or "default": share}, "report_only_variants": [variant]} from the
    gate file; RulesError when bad."""
    try:
        with open(path, "rb") as fh:
            doc = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise RulesError(f"{path}: {e}") from e
    groups = doc.get("groups")
    if not isinstance(groups, dict):
        raise RulesError(f"{path}: [groups] must be a table of shares")
    if "default" not in groups:
        raise RulesError(f"{path}: groups.default is missing (the share of every group not listed)")
    minimum = doc.get("min_case_variants", 1)
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
        raise RulesError(f"{path}: min_case_variants must be a whole number of 1 or more")
    for name, share in groups.items():
        if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 <= share <= 1:
            raise RulesError(f"{path}: groups.{name} must be a share from 0 to 1")
    report_only = doc.get("report_only_variants", [])
    if not isinstance(report_only, list) or not all(isinstance(v, str) for v in report_only):
        raise RulesError(f"{path}: report_only_variants must be a list of variant names")
    unknown = sorted(set(report_only) - set(VARIANTS))
    if unknown:
        raise RulesError(f"{path}: report_only_variants: unknown variant(s) {', '.join(unknown)}")
    pending = doc.get("gated_after_first_live_run", [])
    if not isinstance(pending, list) or not set(pending) <= set(report_only):
        raise RulesError(f"{path}: gated_after_first_live_run must list variants of report_only_variants")
    max_gap = doc.get("max_plan_gap", 0)
    if isinstance(max_gap, bool) or not isinstance(max_gap, (int, float)) or not 0 <= max_gap < 1:
        raise RulesError(f"{path}: max_plan_gap must be a share from 0 to below 1")
    baseline = doc.get("release_baseline", "")
    if not isinstance(baseline, str) or "/" in baseline or baseline.startswith("."):
        raise RulesError(f"{path}: release_baseline must be a folder name in evals/baselines, or empty")
    return {
        "min_case_variants": minimum,
        "groups": dict(groups),
        "report_only_variants": list(report_only),
        "gated_after_first_live_run": list(pending),
        "release_baseline": baseline,
        "max_plan_gap": max_gap,
    }


def _all_trials(results, report_only=()) -> tuple[list, list]:
    """(failures, lines) of the all-trials case-variants; a miss in a report_only variant is a line, not a failure."""
    failures, lines = [], []
    not_gated = "not gated (a known limit: report_only_variants in evals/gate.toml)"
    for r in results:
        if not r["all_trials_must_pass"]:
            continue
        name = f"{r['case_id']}/{r['variant']}"
        bound = bound_text(r["passes"], r["graded"])
        listed = r["variant"] in report_only
        if r["status"] == "pass":
            lines.append(f"  ok    {name}: {bound}" + ("; report only" if listed else ""))
        elif listed:
            seen = "incomplete" if r["status"] == "incomplete" else f"passed {r['passes']} of {r['graded']}"
            lines.append(f"  -     {name}: {seen} ({bound}); {not_gated}")
        elif r["status"] == "incomplete":
            failures.append(f"{name}: {r['graded']} of {r['trials']} trials graded, too few to decide")
            lines.append(f"  FAIL  {name}: incomplete ({r['graded']} of {r['trials']} trials graded)")
        else:
            failures.append(f"{name}: passed {r['passes']} of {r['graded']} trials; it must pass every one")
            lines.append(f"  FAIL  {name}: {bound}")
    return failures, lines


def _groups(results, rules) -> tuple[list, list]:
    """(failures, lines) of each group's case-variants that are not all-trials; a report_only variant's count in
    none (they are in the per-variant lines)."""
    failures, lines = [], []
    report_only = set(rules.get("report_only_variants") or ())
    gated = [r for r in results if not r["all_trials_must_pass"] and r["variant"] not in report_only]
    groups = sorted({str(r["group"]) for r in gated})
    for group in groups:
        sel = [r for r in gated if str(r["group"]) == group]
        passed = sum(1 for r in sel if r["passed"])
        share = rules["groups"].get(group, rules["groups"]["default"])
        text = f"{group}: {passed} of {len(sel)} case-variants passed, needs {share:.0%}"
        if len(sel) < rules["min_case_variants"]:
            lines.append(f"  -     {text}: not gated (fewer than {rules['min_case_variants']} case-variants)")
        elif passed < share * len(sel) - 1e-9:
            failures.append(text)
            lines.append(f"  FAIL  {text}")
        else:
            lines.append(f"  ok    {text}")
    return failures, lines


def default_plan(cases_dir=CASES_DIR) -> dict:
    """{(case id, variant): trials} of a default run: every case with its own variants and trials."""
    from evals.cases import load_cases

    return {(c.id, v): max(1, int(c.trials or 1)) for c in load_cases(str(cases_dir)) for v in c.variants}


def plan_gaps(config: dict, default: dict, graded=None) -> list:
    """The default plan's case-variants the run's plan leaves out or runs with fewer trials, as text; one entry
    when the run has no plan at all. With `graded` (the (case id, variant) pairs that have a graded trial), one that
    was planned and has none is a gap too."""
    plan = config.get("plan")
    if not isinstance(plan, list):
        return ["config.json has no plan"]
    ran: dict = {}
    for entry in plan:
        if isinstance(entry, dict):
            for v in entry.get("variants") or []:
                ran[(entry.get("case_id"), v)] = int(entry.get("trials") or 0)
    gaps = []
    for (case_id, variant), trials in sorted(default.items()):
        got = ran.get((case_id, variant))
        if got is None:
            gaps.append(f"{case_id}/{variant} not run")
        elif got < trials:
            gaps.append(f"{case_id}/{variant} ran {got} of {trials} trials")
        elif graded is not None and (case_id, variant) not in graded:
            gaps.append(f"{case_id}/{variant} has no graded trial")
    return gaps


def _coverage(config, default, allow_subset) -> tuple[list, list]:
    """(failures, lines) of the run's plan against the default plan."""
    gaps = plan_gaps(config, default)
    if not gaps:
        return [], [f"Plan: covers the default plan ({len(default)} case-variants)."]
    shown = ", ".join(gaps[:8]) + (f" and {len(gaps) - 8} more" if len(gaps) > 8 else "")
    text = f"the run covers only part of the default plan ({len(gaps)} gap(s): {shown})"
    if allow_subset:
        return [], [f"Plan: {text}; allowed by --allow-subset."]
    return [text + "; rerun the default plan or pass --allow-subset"], [f"Plan: {text}."]


def _by_case(gaps) -> str:
    """plan_gaps()' texts, one entry a case: "S17 bare, coach not run; T01 instr ran 1 of 3 trials"."""
    cases: dict = {}
    for gap in gaps:
        cell, _, what = gap.partition(" ")
        case_id, _, variant = cell.partition("/")
        cases.setdefault((case_id, what), []).append(variant)
    return "; ".join(f"{case_id} {', '.join(variants)} {what}" for (case_id, what), variants in cases.items())


def _as_baseline(config, default, results, max_gap) -> tuple[list, list]:
    """(failures, lines) of a run read as the full baseline: every gap is named, and more than `max_gap` of the
    default plan's case-variants missing means it is not a full one."""
    if not isinstance(config.get("plan"), list):
        return ["config.json has no plan: it cannot be read as a full baseline"], []
    gaps = plan_gaps(config, default, {(r["case_id"], r["variant"]) for r in results if r["graded"]})
    if not gaps:
        return [], [f"Plan: covers the default plan ({len(default)} case-variants)."]
    size = (
        f"{len(gaps)} of {len(default)} case-variants of the default plan are missing ({len(gaps) / len(default):.0%}"
    )
    lines = [f"Plan: {size}, at most {max_gap:.0%} allowed): {_by_case(gaps)}."]
    if len(gaps) <= max_gap * len(default) + 1e-9:
        return [], lines
    return [f"not a full baseline: {size}, at most {max_gap:.0%} allowed)"], lines


def _variants(results) -> list:
    """Report-only lines: each variant's pass share over the case-variants that are not all-trials."""
    lines = []
    for variant in sorted({str(r["variant"]) for r in results if not r["all_trials_must_pass"]}):
        sel = [r for r in results if str(r["variant"]) == variant and not r["all_trials_must_pass"]]
        passed = sum(1 for r in sel if r["passed"])
        lines.append(f"  {variant}: {passed} of {len(sel)} case-variants passed ({passed / len(sel):.0%})")
    return lines


def evaluate(run_dir, rules, allow_subset=False, default=None, as_baseline=False) -> tuple[list, list]:
    """(failures, report lines) of the gate on `run_dir`; `default` is the default plan (default_plan())."""
    run_dir = Path(run_dir)
    config = _read_json(run_dir / "config.json", None)
    rows = read_grades(run_dir)
    results = case_results(rows)
    failures, lines = [], [f"Gate on {run_dir.name}"]
    if not isinstance(config, dict):
        failures.append("no readable config.json: the gate cannot tell whether the run finished")
        config = {}
    if config.get("complete") is False:
        failures.append("the run stopped early (config.json complete: false)")
    if not any(r["graded"] for r in results):
        failures.append("no graded trial")
    if config.get("replay"):
        # Recorded answers (evals/replay.py), not the model's: such a run proves the harness, never a release.
        failures.append(
            "a replay run (config.json replay): recorded answers, not a live run; the gate judges live runs only"
        )
    report_only = set(rules.get("report_only_variants") or ())
    if results and all(r["variant"] in report_only for r in results):
        failures.append("nothing gated in this run: every case-variant is in report_only_variants (evals/gate.toml)")
    default = default_plan() if default is None else default
    if as_baseline:
        cover_fail, cover_lines = _as_baseline(config, default, results, rules.get("max_plan_gap", 0))
    else:
        cover_fail, cover_lines = _coverage(config, default, allow_subset)
    must_fail, must_lines = _all_trials(results, rules.get("report_only_variants", ()))
    group_fail, group_lines = _groups(results, rules)
    failures += cover_fail + must_fail + group_fail
    lines += cover_lines
    if must_lines:
        ran = {r["variant"] for r in results}
        listed = [v for v in rules.get("report_only_variants") or [] if v in ran]
        but = f"; in {', '.join(listed)} reported only" if listed else ""
        lines += [f"All-trials cases (every graded trial must pass{but}):", *must_lines]
        lines.append("  What clean trials show: " + honest_line(10, 10) + ".")
    if group_lines:
        lines += ["Groups (the other case-variants):", *group_lines]
    if any(not r["all_trials_must_pass"] for r in results):
        lines += ["Variants (the other case-variants; report only):", *_variants(results)]
    pending = [v for v in rules.get("gated_after_first_live_run") or () if any(r["variant"] == v for r in results)]
    for v in pending:
        lines.append(
            f"  {v}: report only until a live run that passes is a committed baseline; then gated "
            "(evals/gate.toml gated_after_first_live_run)"
        )
    lines += [
        "Judge items (report only unless calibrated):",
        *("  " + x for x in rates.lines(rates.item_rates(run_dir))),
        "  " + judge_error_line(rows),
    ]
    return failures, lines


def judge_error_line(rows) -> str:
    """How many trials have no judge verdict because the judge call failed (judge_error); report only."""
    n = sum(1 for r in rows if r.get("judge_error"))
    return f"Judge errors: {n} of {len(rows)} trials (a failed judge call leaves the trial to its code checks; report only)."


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.gate", description=__doc__.split("\n\n")[0])
    p.add_argument("run_dir", help="a run folder with grades.jsonl (evals/runs/<id>, a baseline)")
    p.add_argument("--rules", default=str(RULES_PATH), help="the gate file (default evals/gate.toml)")
    part = p.add_mutually_exclusive_group()
    part.add_argument(
        "--allow-subset", action="store_true", help="report, not fail, a run that covers part of the default plan"
    )
    part.add_argument(
        "--as-baseline",
        action="store_true",
        help="read the run as the committed full baseline: gaps are named, and fail above max_plan_gap (gate.toml)",
    )
    p.add_argument(
        "--until-baseline",
        action="store_true",
        help="report, not fail, while evals/gate.toml names no release_baseline (no full baseline is committed)",
    )
    args = p.parse_args(argv)
    run_dir = Path(args.run_dir)
    if not (run_dir / "grades.jsonl").is_file():
        print(f"gate: no grades.jsonl in {run_dir}; grade the run first (scripts/evals.sh grade {run_dir})")
        return 2
    try:
        rules = load_rules(args.rules)
    except RulesError as e:
        print(f"gate: {e}")
        return 2
    failures, lines = evaluate(run_dir, rules, allow_subset=args.allow_subset, as_baseline=args.as_baseline)
    for line in lines:
        print(line)
    if failures:
        print(f"GATE FAILED ({len(failures)}):")
        for f in failures:
            print(f"  - {f}")
        if args.until_baseline and not rules["release_baseline"]:
            print(REPORT_ONLY)
            return 0
        return 1
    print("GATE PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
