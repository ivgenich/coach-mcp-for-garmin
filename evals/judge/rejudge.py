"""Judge a run's stored transcripts again with the current judge: no new call to the model under test.

    python -m evals.judge.rejudge <run_dir> --dry-run                 the judge calls it would make, and their cost
    python -m evals.judge.rejudge <run_dir> --max-usd 0.50            judge again (needs ANTHROPIC_API_KEY)
    python -m evals.judge.rejudge <run_dir> --max-usd 0.50 --out DIR  judge a copy, leave the run alone
    scripts/evals.sh rejudge ...                                       the same, with the evals venv

Every trial whose case lists judge items goes to the judge model again with the current rubric and judge prompt
(evals.grading.judge.prompt_fingerprint()); the code checks run again too, offline, exactly as `python -m evals
grade` runs them. grades.jsonl, summary.json and summary.md are written again, each judged row with its
judge_prompt and its items' hashes, and config.json gets the judge model, one "rejudged" entry (when, the judge
prompt, the rubric file's hash, the cost) and, in its manifest, the judge's fields as they are now.
Labels made on the run then pair with the new verdicts (evals/judge/label.py stats). A trial that ended in an
error or at max_tokens is not judged, as in a live run.

The judge model is --judge-model, else claude-haiku-5-5, or claude-sonnet-5-5 when Haiku is the run's model under
test (a model never judges itself). --max-usd is required for a live re-judge, and the re-judge refuses to start
when its worst case is above it: every call's whole input at the cache-write price plus MAX_TOKENS of output
(evals.cost.Budget.estimate, the guard the runner uses), so it does not stop half way; the guard still checks
each call. --dry-run makes no call, needs no key and prints the number of calls, the worst case and what the
run's present judge verdicts cost; it refuses a judge model the live run would refuse (the model under test, or
the run's own judge as --swap MODEL).

--swap MODEL is the judge-swap check (evals/judge/swap.py): it judges the transcripts with MODEL, writes nothing,
and prints each item's agreement and Cohen's kappa with the run's current verdicts. It takes --dry-run and needs
--max-usd like a re-judge.

Exit status: 0 done; 1 a judge call failed (its row's judge_error says why); 2 bad usage or refused; 3 stopped
at --max-usd.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from evals import cost as cost_mod
from evals import manifest
from evals.grading.judge import (
    DEFAULT_JUDGE_MODEL,
    judge_items,
    prompt_fingerprint,
    request,
    rubric_hash,
    run_rubric_hash,
)
from evals.grading.report import grade_run, read_grades, summarize
from evals.judge import swap

ALT_JUDGE = "claude-sonnet-5-5"  # the judge when the run's model under test is the default judge
KEY_ENV = "ANTHROPIC_API_KEY"


def how_to(run_dir) -> str:
    """The commands that judge `run_dir` again, as the other tools print them: a dry run for the cost, then the
    run with a cap."""
    return (
        f"python -m evals.judge.rejudge {run_dir} --dry-run, then the same with --max-usd at or above the cost it "
        "prints instead of --dry-run"
    )


def say(msg: str) -> None:
    """Print with the API key (when one is in the environment) hidden."""
    key = os.environ.get(KEY_ENV) or ""
    print(msg.replace(key, "[redacted]") if len(key) >= 8 else msg, flush=True)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _transcripts(run_dir: Path) -> list:
    """[(file name, transcript dict)] of the run, in name order."""
    out = []
    for path in sorted((run_dir / "transcripts").glob("*.json")):
        tr = _read_json(path)
        if isinstance(tr, dict):
            out.append((path.name, tr))
    return out


def under_test(run_dir: Path, transcripts) -> str | None:
    """The run's model under test: config.json's model, else the first transcript's."""
    model = (_read_json(run_dir / "config.json", {}) or {}).get("model")
    return model or next((tr.get("model") for _, tr in transcripts if tr.get("model")), None)


def pick_judge(model_under_test: str | None, requested: str | None = None) -> str:
    if requested:
        return requested
    return ALT_JUDGE if model_under_test == DEFAULT_JUDGE_MODEL else DEFAULT_JUDGE_MODEL


def requests(transcripts, cases: dict, judge_model: str) -> list:
    """The judge requests a re-judge sends: one per trial whose case lists judge items, skipping the trials that
    ended in an error or at max_tokens (grade_run does not judge them either)."""
    out = []
    for _, tr in transcripts:
        case = cases.get(tr.get("case_id"))
        if case is None or tr.get("error") or tr.get("stop_reason") == "max_tokens":
            continue
        items = judge_items(case)
        if items:
            out.append(request(case, tr, items, judge_model))
    return out


def worst_case(reqs) -> float:
    """US dollars if every request used its whole input at the cache-write price and MAX_TOKENS of output."""
    budget = cost_mod.Budget()
    return sum(budget.estimate(r) for r in reqs)


def last_cost(run_dir: Path):
    """What the run's present judge verdicts cost (the judge_cost_usd of its grades.jsonl), or None."""
    costs = [r.get("judge_cost_usd") for r in read_grades(run_dir) if r.get("judge_cost_usd") is not None]
    return round(sum(costs), 6) if costs else None


def _anthropic_client():
    import anthropic

    return anthropic.Anthropic(max_retries=8, timeout=600.0)


def _record(run_dir: Path, judge_model: str, spent: float, calls: int) -> None:
    """config.json: the judge model now in the grades, one more "rejudged" entry, and in the run's manifest (a run
    from 1.2.5 on) the judge as it is now (evals.manifest.judge_state), so `compare` shows the judge that made the
    verdicts, not the one of the first run."""
    path = run_dir / "config.json"
    config = _read_json(path, {}) or {}
    config["judge_model"] = judge_model
    config.setdefault("rejudged", []).append(
        {
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "judge_model": judge_model,
            "judge_prompt": prompt_fingerprint(),
            "rubric_hash": rubric_hash(),
            "spent_usd": round(spent, 6),
            "api_calls": calls,
        }
    )
    man = config.get("manifest")
    if isinstance(man, dict):
        found = man.get("models")
        models: dict = found if isinstance(found, dict) else {}
        config["manifest"] = {
            **man,
            "models": {**models, "judge": judge_model},
            "judge": manifest.judge_state(judge_model),
        }
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(config, indent=2, ensure_ascii=False) + "\n")


def _model_refusal(args, model, judge_model) -> str | None:
    """Why the judge model cannot be used, live or in a dry run, or None."""
    if judge_model == model:
        return f"the judge model must not be the model under test ({model})"
    if args.swap and args.swap == (_read_json(Path(args.run_dir) / "config.json", {}) or {}).get("judge_model"):
        return f"--swap {args.swap} is the run's own judge; pick another model"
    return None


def _refusal(args, model, judge_model, worst) -> str | None:
    """Why a live re-judge must not start, or None."""
    if args.max_usd is None:
        return "a live re-judge needs --max-usd (try --dry-run first)"
    if worst > args.max_usd:
        return f"its worst case ${worst:.4f} is above --max-usd {args.max_usd:.2f}; raise the cap"
    if not os.environ.get(KEY_ENV):
        return f"a live re-judge needs {KEY_ENV} in the environment (never as an argument)"
    if args.out and os.path.exists(args.out):
        return f"{args.out} exists"
    return None


def _usage_problem(args, run_dir: Path) -> str | None:
    if not (run_dir / "transcripts").is_dir():
        return f"no transcripts in {run_dir}"
    if args.max_usd is not None and (not math.isfinite(args.max_usd) or args.max_usd <= 0):
        return "--max-usd must be more than 0"
    return None


def rejudge(args, client_factory=None) -> int:
    run_dir = Path(args.run_dir)
    problem = _usage_problem(args, run_dir)
    if problem:
        say(f"refused: {problem}")
        return 2
    from evals.cases import load_cases, run_cases_dir
    from evals.wordings import with_wordings

    folder, note = run_cases_dir(run_dir, args.cases_dir)
    if folder is None:
        say(f"refused: {note}")
        return 2
    if note:
        say(note)
    cases = {c.id: c for c in with_wordings(load_cases(folder))}
    transcripts = _transcripts(run_dir)
    model = under_test(run_dir, transcripts)
    judge_model = pick_judge(model, args.swap or args.judge_model)
    try:
        cost_mod.price(judge_model)
        reqs = requests(transcripts, cases, judge_model)
    except (cost_mod.UnknownModel, ValueError) as e:
        say(f"refused: {e}")
        return 2
    refusal = _model_refusal(args, model, judge_model)
    if refusal:  # a dry run too: it must not price a call the live run would refuse
        say(f"refused: {refusal}")
        return 2
    worst, prompt, before = worst_case(reqs), prompt_fingerprint(), last_cost(run_dir)
    say(
        f"{run_dir}: {len(reqs)} judge call(s) to {judge_model}, judge prompt v{prompt['version']} {prompt['hash']}; "
        f"at most ${worst:.4f}" + (f"; the run's present verdicts cost ${before:.4f}" if before is not None else "")
    )
    if args.dry_run:
        return 0
    refusal = _refusal(args, model, judge_model, worst)
    if refusal:
        say(f"refused: {refusal}")
        return 2
    budget = cost_mod.Budget(max_usd=args.max_usd)
    client = cost_mod.MeteredClient((client_factory or _anthropic_client)(), budget)
    if args.swap:
        return _swap(run_dir, cases, client, judge_model, budget)
    if args.out:
        shutil.copytree(run_dir, args.out)
        run_dir = Path(args.out)
    rows = grade_run(run_dir, cases, client=client, judge_model=judge_model)
    summarize(run_dir)
    _record(run_dir, judge_model, budget.spent, budget.calls)
    errors = [r for r in rows if r.get("judge_error")]
    say(f"spent ${budget.spent:.4f} in {budget.calls} judge call(s); grades in {run_dir}")
    if any(str(r["judge_error"]).startswith("BudgetExceeded") for r in errors):
        say("stopped at --max-usd: some trials have no judge verdict (judge_error)")
        return 3
    if errors:
        say(f"{len(errors)} judge call(s) failed (see judge_error in grades.jsonl)")
        return 1
    return 0


def _swap(run_dir: Path, cases: dict, client, judge_model: str, budget) -> int:
    """The judge-swap check: judge with `judge_model` without writing, then print the agreement per item."""
    config = _read_json(run_dir / "config.json", {}) or {}
    stored = read_grades(run_dir)
    new = grade_run(run_dir, cases, client=client, judge_model=judge_model, write=False)
    stored_model = config.get("judge_model") or next(
        (r.get("judge_model") for r in stored if r.get("judge_model")), None
    )
    for line in swap.lines(swap.agreement(stored, new, run_rubric_hash(config)), stored_model, judge_model):
        say(line)
    errors = [r for r in new if r.get("judge_error")]
    say(f"spent ${budget.spent:.4f} in {budget.calls} judge call(s); the run was not changed")
    if any(str(r["judge_error"]).startswith("BudgetExceeded") for r in errors):
        say("stopped at --max-usd: the agreement above covers only the trials judged before the stop")
        return 3
    return 1 if errors else 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evals.judge.rejudge", description=__doc__.split("\n\n")[0])
    p.add_argument("run_dir", help="a run folder with transcripts/ (evals/runs/<id>, a baseline, evals/judge/seeds)")
    p.add_argument("--dry-run", action="store_true", help="print the calls and their cost; call nothing")
    p.add_argument("--max-usd", type=float, default=None, help="required for a live re-judge: the cost cap")
    p.add_argument("--judge-model", default=None, help="default claude-haiku-5-5 (Sonnet when Haiku is under test)")
    p.add_argument("--out", default=None, help="copy the run here first and judge the copy")
    p.add_argument(
        "--swap", default=None, metavar="MODEL", help="judge with MODEL, write nothing, report agreement and kappa"
    )
    # Not given: the run's own --cases-dir (config.json "cases_dir"), else evals/cases (evals.cases.run_cases_dir).
    p.add_argument("--cases-dir", default=None, help=argparse.SUPPRESS)
    return p


def main(argv=None, client_factory=None) -> int:
    args = parser().parse_args(argv)
    try:
        return rejudge(args, client_factory)
    except ValueError as e:  # evals.cases.CaseError: a case file that does not load
        say(f"cases: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
