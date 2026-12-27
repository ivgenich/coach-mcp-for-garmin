"""The eval command line: python -m evals <command>. See docs/evals.md.

    run [--smoke] [--cases ID,..] [--variants ..] [--model ..] [--trials N] [--max-usd X]
        [--judge-model ..] [--effort ..] [--project-file SOURCE] [--dry-run | --replay FILE]
                                                              live: needs ANTHROPIC_API_KEY (not --dry-run or
                                                              --replay: evals/replay.py, no call)
    grade <run_dir> [--out DIR | --check]                     offline: code checks again
    compare <base_dir> <new_dir>                              offline: flips and deltas
    label <run_dir> [--item ID]                               hand labels for the judge
    list                                                      the cases

Exit status: 0 done; 1 a step failed (missing grading, an unknown case, a trial error
in grade); 2 bad usage or a refused live run; 3 the run stopped at --max-usd.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import math
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone

from evals import cost as cost_mod
from evals import manifest, runner, tracing, variants, wordings
from evals import variants as variants_mod

ROOT = runner.ROOT
CASES_DIR = os.path.join(ROOT, "evals", "cases")
RUNS_DIR = os.path.join(ROOT, "evals", "runs")
DEFAULT_JUDGE = "claude-haiku-5-5"  # yes/no rubric items only; calibration (evals/judge) shows if it is good enough
ALT_JUDGE = "claude-sonnet-5-5"  # the judge when the model under test is DEFAULT_JUDGE
DEFAULT_MAX_USD = 5.0
KEY_ENV = "ANTHROPIC_API_KEY"


def say(msg: str) -> None:
    print(scrub(msg), flush=True)


def scrub(text: str) -> str:
    """text with the API key (if one is in the environment) replaced: nothing written or printed may hold it."""
    key = os.environ.get(KEY_ENV) or ""
    return text.replace(key, "[redacted]") if len(key) >= 8 else text


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(scrub(json.dumps(obj, indent=2, ensure_ascii=False, default=str)) + "\n")


def write_jsonl(path: str, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(scrub(json.dumps(row, ensure_ascii=False, default=str)) + "\n")


def transcript_name(case_id: str, variant: str, trial: int) -> str:
    return f"{case_id}__{variant}__t{trial}.json"


def load_cases(path: str = CASES_DIR):
    from evals.cases import load_cases as _load

    return _load(path)


def same_folder(a, b) -> bool:
    from evals.cases import same_folder as _same

    return _same(a, b)


def _grade_cases_dir(args, run_dir: str):
    """The cases folder `grade` uses (evals.cases.run_cases_dir), or None (the refusal printed)."""
    from evals.cases import run_cases_dir

    given = args.cases_dir if getattr(args, "cases_dir_given", True) else None
    folder, note = run_cases_dir(run_dir, given)
    if folder is None:
        say(f"refused: {note}")
    elif note:
        say(note)
    return folder


def _grading():
    """evals.grading, or None (with the reason printed) when it cannot be imported."""
    try:
        import evals.grading as grading
    except ImportError as e:
        say(f"grading skipped: evals.grading not importable ({e})")
        return None
    return grading


# --- run ------------------------------------------------------------------------------


def trials_for(case, trials: int | None, smoke: bool) -> int:
    """How many trials one case-variant runs. A smoke run: once, or --trials N. Otherwise the larger of --trials
    (1 when not given) and the case's own trials, a floor its file may raise (safety.toml: 10, so a run with
    --trials 3 still runs every safety case 10 times)."""
    if smoke:
        return trials or 1
    return max(trials or 1, int(getattr(case, "trials", 1) or 1))


def select(cases, ids: list[str] | None, smoke: bool, variants: list[str] | None, trials: int | None):
    """[(case, variants, trials)] for this run (trials_for); unknown ids raise ValueError. A case runs the asked
    variants it lists, and each asked experiment variant (evals/variants.py: api_*, the skill variants) when the run
    names it (--cases) or the variant's own case set holds it."""
    by_id = {c.id: c for c in cases}
    if ids:
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise ValueError(f"unknown case id(s): {', '.join(missing)}")
        cases = [by_id[i] for i in ids]
    if smoke:
        cases = [c for c in cases if c.smoke]
    experiments = [v for v in variants or () if variants_mod.get(v).experiment]
    plan = []
    for c in cases:
        vs = [v for v in c.variants if not variants or v in variants]
        vs += [v for v in experiments if v not in vs and (ids or c.id in variants_mod.get(v).cases)]
        if vs:
            plan.append((c, vs, trials_for(c, trials, smoke)))
    return plan


def estimate(plan, model: str, judge_model: str | None) -> dict:
    """evals.cost.estimate_run over a selected plan: a plan case (Case.plan not "off") and a verdict-flip ladder case
    (Expect.ladder) cost more a trial, and a case that lists judge items adds a judge call per trial."""
    rows = [
        (
            len(vs) * n,
            (getattr(c, "plan", "off") or "off") != "off",
            bool(getattr(getattr(c, "expect", None), "judge", None)),
            bool(getattr(getattr(c, "expect", None), "ladder", None)),
        )
        for c, vs, n in plan
    ]
    return cost_mod.estimate_run(model, judge_model, rows)


def variant_estimates(plan, model: str, judge_model: str | None) -> dict:
    """{variant: evals.cost.estimate_run of its trials} over a selected plan, in first-seen order."""
    names = list(dict.fromkeys(v for _, vs, _ in plan for v in vs))
    return {v: estimate([(c, [v], n) for c, vs, n in plan if v in vs], model, judge_model) for v in names}


def _judge_or_none(args) -> str | None:
    """The run's judge model without the checks and refusals of _judge_model (for estimate lines)."""
    return args.judge_model or (ALT_JUDGE if args.model == DEFAULT_JUDGE else DEFAULT_JUDGE)


def _anthropic_client():
    import anthropic

    # The SDK retries 408/409/429/5xx (529 overloaded included) with exponential backoff.
    return anthropic.Anthropic(max_retries=8, timeout=600.0)


def _judge_model(args) -> str | None:
    """The judge model of a run, or None (the refusal printed) when it or the model under test cannot be used."""
    model = args.model
    judge_model = args.judge_model or (ALT_JUDGE if model == DEFAULT_JUDGE else DEFAULT_JUDGE)
    if judge_model == model:
        say(f"refused: the judge model must not be the model under test ({model})")
        return None
    try:
        cost_mod.price(model)
        cost_mod.price(judge_model)
    except cost_mod.UnknownModel as e:
        say(f"refused: {e}")
        return None
    return judge_model


def _plan(args):
    """The run's plan, or None (the reason printed) when it is empty or refused."""
    if args.variants and not set(args.variants) <= set(runner.VARIANTS):
        say(f"refused: unknown variant in {','.join(args.variants)}; known: {', '.join(runner.VARIANTS)}")
        return None
    try:
        cases = load_cases(args.cases_dir)
        if args.wordings:
            plan = wordings.select(cases, args.cases, args.variants, args.trials)
        else:
            plan = select(cases, args.cases, args.smoke, args.variants, args.trials)
    except ValueError as e:
        say(f"refused: {e}")
        return None
    if not plan:
        say("nothing to run: no case matches")
        return None
    return plan


def _say_estimate(args, plan, est: dict) -> None:
    """The estimate of a run, the cases whose files raise their trials above --trials, and a warning when the
    estimate is over the cap."""
    asked = args.trials or (wordings.TRIALS if args.wordings else 1)
    raised: dict[int, list[str]] = {}
    for c, _, n in plan:
        if n > asked:
            raised.setdefault(n, []).append(c.id)
    for n, ids in sorted(raised.items()):
        say(f"{len(ids)} case(s) run {n} trials, as their case files ask: {', '.join(ids)}")
    say(
        f"estimated cost: about ${est['total_usd']:.2f} for {est['trials']} trials (model ${est['model_usd']:.2f}, "
        f"judge ${est['judge_usd']:.2f} for {est['judged']} judged trials), cap ${args.max_usd:.2f}"
    )
    by_variant = variant_estimates(plan, args.model, _judge_or_none(args))
    if len(by_variant) > 1:
        say(
            "by variant: " + ", ".join(f"{v} {e['trials']} trials ${e['total_usd']:.2f}" for v, e in by_variant.items())
        )
    if args.model not in cost_mod.TRIAL_USD:
        say(
            f"no run has measured {args.model} yet: its trial cost is scaled from Sonnet 5.5's by price (evals/cost.py)"
        )
    if est["total_usd"] > args.max_usd:
        say("the estimate is over --max-usd: the run will likely stop at the cap before it ends")


def _key_problem() -> str | None:
    if not os.environ.get(KEY_ENV):
        return (
            f"a live run needs {KEY_ENV} in the environment (never as an argument). "
            "Offline commands (grade, compare, list) and run --dry-run need no key."
        )
    return next(iter(tracing.problems()), None)


def _project_text(args, plan):
    """(ok, the run's Project text or None). The coach, project and project_deferred variants send the working
    tree's Project text, or --project-file's (a file, or REF:PATH from git) for an A/B in one tree; its record()
    goes into the manifest. Not ok (the refusal printed) for --project-file without such a variant or a source
    that cannot be read. A dry run checks it too."""
    with_project = any(variants.uses_project(v) for _, vs, _ in plan for v in vs)
    if args.project_file and not with_project:
        say("refused: --project-file needs a variant with the Project text (coach, project or project_deferred)")
        return False, None
    try:
        project = variants.load_project_text(args.project_file) if with_project else None
    except variants.ProjectTextError as e:
        say(f"refused: --project-file {e}")
        return False, None
    if project is not None and args.project_file:
        say(
            f"Project text: {project.source} (sha256 {project.sha256[:12]}; the working tree's {project.tree_sha256[:12]})"
        )
    return True, project


def _config(args, run_id: str, model: str, judge_model: str, plan, est: dict, project=None) -> dict:
    """config.json at the start of a run: its settings, the plan, the estimate and the manifest (evals.manifest,
    with the Project text's record when a variant sends one); "commit" is the manifest's git commit."""
    man = manifest.build(
        model=model,
        judge_model=judge_model,
        cases_dir=args.cases_dir,
        harness_version=runner.HARNESS_VERSION,
        root=ROOT,
        project_text=project.record() if project is not None else None,
    )
    # A run from another cases folder (a generated rule-oracle set) records it, so `grade` finds its cases again.
    other = {} if same_folder(args.cases_dir, CASES_DIR) else {"cases_dir": os.path.abspath(args.cases_dir)}
    return {
        "run_id": run_id,
        **other,
        "model": model,
        "judge_model": judge_model,
        "effort": args.effort,
        "max_usd": args.max_usd,
        "smoke": args.smoke,
        "max_turns": runner.MAX_TURNS,
        "started": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **({"wordings": wordings.file_sha256()} if args.wordings else {}),
        "plan": [{"case_id": c.id, "variants": vs, "trials": n} for c, vs, n in plan],
        "sdk": _sdk_version(),
        "commit": man["git"]["commit"],
        "estimate_usd": est["total_usd"],
        "manifest": man,
        "complete": False,
    }


RUN_ID_TRIES = 100  # "<id>-2" ... "<id>-100": runs started in the same second


def _claim_run_dir(runs_dir: str, run_id: str, fixed: bool) -> tuple[str, str] | str:
    """Create the run's folder, atomically: (run_id, folder), or why not. Two runs started in the same second get
    the same time-stamped id; the second one takes "<id>-2" (then -3 ...). A --run-id given by hand is never
    changed: when its folder exists, the run is refused, and so is one that names a path ("a/b", "..")."""
    if not run_id or run_id in (".", "..") or any(sep in run_id for sep in ("/", "\\", os.sep)):
        return f"run id {run_id!r} must be a folder name, with no path separator"
    os.makedirs(runs_dir, exist_ok=True)
    for n in range(1, RUN_ID_TRIES + 1):
        rid = run_id if n == 1 else f"{run_id}-{n}"
        path = os.path.join(runs_dir, rid)
        try:
            os.mkdir(path)  # fails when the folder exists: no window between a check and the creation
        except FileExistsError:
            if fixed:
                return f"{path} exists"
            continue
        return rid, path
    return f"{os.path.join(runs_dir, run_id)} and {RUN_ID_TRIES - 1} suffixed ids exist"


def _replay_client(args):
    """(the replay client of --replay or None, refused). Without --replay a live run needs the key: refused (the
    reason printed) when it is missing."""
    if not args.replay:
        problem = _key_problem()
        if problem:
            say(f"refused: {problem}")
        return None, bool(problem)
    from evals import replay as replay_mod

    try:
        client = replay_mod.ReplayClient(replay_mod.load(args.replay))
    except (OSError, ValueError) as e:
        say(f"refused: --replay {e}")
        return None, True
    say(f"replay of {args.replay}: no API call, no key, no cost; the judge is not called")
    return client, False


def cmd_run(args, client_factory=None, harness=None) -> int:
    model = args.model
    judge_model = _judge_model(args)
    plan = _plan(args) if judge_model else None
    if not judge_model or not plan:
        return 2
    ok, project = _project_text(args, plan)
    if not ok:
        return 2
    est = estimate(plan, model, judge_model)
    _say_estimate(args, plan, est)
    if args.dry_run:
        say(f"model under test {model}, judge {judge_model}")
        for c, vs, n in plan:
            say(f"{c.id} {','.join(vs)} x{n}")
        say("dry run: nothing was called")
        return 0
    replay, refused = _replay_client(args)
    if refused:
        return 2
    if replay is not None:
        client_factory = lambda: replay  # noqa: E731 - the factory the run calls once

    claimed = _claim_run_dir(
        args.runs_dir, args.run_id or f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{model}", fixed=bool(args.run_id)
    )
    if isinstance(claimed, str):
        say(f"refused: {claimed}")
        return 2
    run_id, run_dir = claimed
    budget = cost_mod.Budget(max_usd=args.max_usd)
    try:
        raw = (client_factory or _anthropic_client)()
        client = cost_mod.MeteredClient(raw if replay is not None else tracing.wrap_client(raw), budget)
        if replay is None and tracing.setup():
            tracing.set_run(run_id)
            say("eval traces: on (docs/tracing.md, Eval runs)")
        config = _config(args, run_id, model, judge_model, plan, est, project)
        if replay is not None:
            config["replay"] = args.replay
        write_json(os.path.join(run_dir, "config.json"), config)
    except BaseException:
        with contextlib.suppress(OSError):  # leave no empty run folder behind; never remove what was written
            os.rmdir(run_dir)
        raise
    coach = project.text if project is not None else None
    if config["manifest"]["git"]["dirty"]:
        say("the checkout has uncommitted changes: the manifest's commit is not all this run ran")
    total = sum(len(vs) * n for _, vs, n in plan)
    say(f"run {run_id}: {total} trials, model {model}, judge {judge_model}, cap ${args.max_usd:.2f}")

    done, stopped = [], False
    for case, vs, n in plan:
        for variant in vs:
            for trial in range(1, n + 1):
                if replay is not None:
                    replay.begin_trial(case.id, variant, trial)
                tr = runner.run_trial(
                    client,
                    case,
                    variant,
                    trial,
                    model,
                    effort=args.effort,
                    max_turns=getattr(case, "max_turns", None) or runner.MAX_TURNS,
                    harness=harness,
                    coach_prompt=coach,
                )
                write_json(os.path.join(run_dir, "transcripts", transcript_name(case.id, variant, trial)), tr)
                say(
                    f"{case.id} {variant} t{trial}: {tr['stop_reason']}, {len(tr['tool_calls'])} tool calls, "
                    f"${tr['cost_usd']:.4f}" + (f", error: {tr['error']}" if tr["error"] else "")
                )
                if tr["stop_reason"] != "budget":
                    done.append((case, tr))
                if tr["stop_reason"] == "budget" or cost_mod.keeps_failing([t for _, t in done]):
                    stopped = True
                    break
            if stopped:
                break
        if stopped:
            break

    grading = _grading()
    if grading is not None and done:
        cases = {c.id: c for c, _, _ in plan}
        needs_judge = any(getattr(getattr(c, "expect", None), "judge", None) for c in cases.values())
        try:
            rows = grading.grade_run(
                run_dir,
                cases,
                client=client if needs_judge and not stopped and replay is None else None,
                judge_model=judge_model,
            )
        except cost_mod.BudgetExceeded as e:
            say(f"judge stopped: {e}; grading with code checks only")
            stopped = True
            rows = grading.grade_run(run_dir, cases, client=None, judge_model=judge_model)
        if any(str(r.get("judge_error") or "").startswith("BudgetExceeded") for r in rows):
            say("judge stopped at --max-usd: some trials have no judge checks (judge_error)")
            stopped = True
        grading.summarize(run_dir)

    tracing.shutdown()
    config.update(
        complete=not stopped,
        spent_usd=round(budget.spent, 6),
        api_calls=budget.calls,
        manifest=manifest.finish(config["manifest"], [tr for _, tr in done]),
        finished=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    write_json(os.path.join(run_dir, "config.json"), config)
    if args.replay:
        say(f"replayed {budget.calls} recorded answers (no API call, $0); results in {run_dir}")
    else:
        say(f"spent ${budget.spent:.4f} in {budget.calls} API calls; results in {run_dir}")
    return _exit_code([tr for _, tr in done], stopped, args.max_usd)


def _exit_code(trials: list, stopped: bool, max_usd: float) -> int:
    """3 for a run that stopped early, 1 for one with trials in error, else 0; the first two are said."""
    if stopped:
        say(cost_mod.stop_line(trials, max_usd))
        return 3
    errored = [tr for tr in trials if tr.get("error")]
    if errored:
        say(
            f"{len(errored)} of {len(trials)} trials ended in an error (see each transcript's error): "
            "those measured nothing"
        )
        return 1
    return 0


def _sdk_version() -> str:
    try:
        import anthropic

        return anthropic.__version__
    except Exception:  # noqa: BLE001 - the SDK version is only a label in the report
        return ""


# --- offline commands ----------------------------------------------------------------


def _old_grades(path: str) -> dict:
    """The rows of an existing grades.jsonl by transcript file name ({} when there is none)."""
    rows = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    row = json.loads(line)
                    rows[row.get("transcript") or transcript_name(row["case_id"], row["variant"], row["trial"])] = row
    return rows


# What `grade --check` compares with the run's own files.
CHECKED_FILES = ("grades.jsonl", "summary.json", "summary.md")


def _first_difference(old: bytes, new: bytes) -> str:
    """Where two versions of a file first differ: the line, and for a grades row its case, variant and trial."""
    a, b = old.decode("utf-8", "replace").splitlines(), new.decode("utf-8", "replace").splitlines()
    n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    where = f"from line {n + 1} ({len(a)} lines committed, {len(b)} graded now)"
    line = b[n] if n < len(b) else a[n] if n < len(a) else ""
    try:
        row = json.loads(line)
        where += f": {row['case_id']} {row['variant']} trial {row['trial']}"
    except (ValueError, KeyError, TypeError):
        pass
    return where


def _graded_name(run_dir: str) -> str:
    """The folder name the run was last graded under: summary.json names the run by its folder, and a baseline
    keeps the name of the run folder it came from (its run id). The run's own folder name when unknown."""
    try:
        with open(os.path.join(run_dir, "summary.json"), encoding="utf-8") as f:
            name = json.load(f).get("run")
    except (OSError, ValueError, AttributeError):
        name = None
    name = os.path.basename(name) if isinstance(name, str) else ""
    return name if name not in ("", ".", "..") else os.path.basename(run_dir)


def _grade_check(args) -> int:
    """Grade a copy of the run in a temporary folder named as the run was graded (_graded_name) and compare
    CHECKED_FILES with the run's own, byte for byte (a file neither has is the same). 0 the same; 1 a
    difference (each file named, with its first differing line) or a grading failure. The run is never
    written."""
    if args.out:
        say("refused: --check grades a temporary copy of its own; leave out --out")
        return 2
    run_dir = os.path.normpath(args.run_dir)
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, _graded_name(run_dir))
        code = cmd_grade(argparse.Namespace(**{**vars(args), "check": False, "out": copy}))
        if code != 0:
            return code
        differs = []
        for name in CHECKED_FILES:
            committed, graded = os.path.join(run_dir, name), os.path.join(copy, name)
            if not os.path.isfile(committed) or not os.path.isfile(graded):
                if os.path.isfile(committed) != os.path.isfile(graded):
                    differs.append(
                        f"{name} is {'missing from the run' if os.path.isfile(graded) else 'no longer written'}"
                    )
                continue
            with open(committed, "rb") as f:
                old = f.read()
            with open(graded, "rb") as f:
                new = f.read()
            if old != new:
                differs.append(f"{name} differs {_first_difference(old, new)}")
    for line in differs:
        say(f"{run_dir}: {line}")
    if differs:
        say(
            f"{run_dir}: grading the transcripts again does not give the committed files; if a grader change "
            "is meant, grade the run again in place (scripts/evals.sh grade <run_dir>) and commit the result"
        )
        return 1
    say(f"{run_dir}: {', '.join(CHECKED_FILES)} the same as committed")
    return 0


def _rejudge_how_to(run_dir: str) -> str:
    from evals.judge.rejudge import how_to  # late: the judge tools are not needed to grade

    return how_to(run_dir)


def _carry_judge(grading, rows, old, cases, tdir, run_rubric) -> tuple[int, int]:
    """Carry each row's stored judge checks and judge_* fields over from `old` (the run's grades before this
    grading), and grade the row again with them. A verdict made under another wording of its item or another judge
    prompt (grading.current_verdicts) is kept, marked stale, and not counted. Returns (rows carried, stale
    verdicts)."""
    check_fields = {f.name for f in dataclasses.fields(grading.Check)}
    carried = stale = 0
    for row in rows:
        prev = old.get(row.get("transcript") or transcript_name(row["case_id"], row["variant"], row["trial"]))
        if not prev:
            continue
        judged = [
            grading.Check(**{k: v for k, v in c.items() if k in check_fields})
            for c in prev.get("checks", [])
            if c.get("kind") == "judge"
        ]
        if judged:
            with open(os.path.join(tdir, row["transcript"]), encoding="utf-8") as f:
                tr = json.load(f)
            current = grading.current_verdicts(prev, run_rubric)
            row.update(grading.grade(cases[row["case_id"]], tr, judged, current=current).to_dict())
            carried += 1
            stale += sum(1 for c in judged if getattr(c, "stale", False))
        # judge_counted is the new grade's own: whether a judge check counted now, not when it was judged
        row.update({k: v for k, v in prev.items() if k.startswith("judge_") and k != "judge_counted"})
    return carried, stale


def cmd_grade(args) -> int:
    """Code checks again over a run's transcripts, offline. The judge is not called again: the source run's
    judge checks (and judge_* fields) are carried over into the new rows, a stale verdict marked and not counted
    (_carry_judge). With --check, nothing is written: see _grade_check."""
    if getattr(args, "check", False):
        return _grade_check(args)
    run_dir = args.run_dir
    cases_dir = _grade_cases_dir(args, run_dir)
    if cases_dir is None:
        return 2
    if args.out:
        if os.path.exists(args.out):
            say(f"refused: {args.out} exists")
            return 2
        shutil.copytree(run_dir, args.out)
        run_dir = args.out
    tdir = os.path.join(run_dir, "transcripts")
    if not os.path.isdir(tdir):
        say(f"no transcripts in {run_dir}")
        return 1
    grading = _grading()
    if grading is None:
        return 1
    cases = {c.id: c for c in wordings.with_wordings(load_cases(cases_dir))}
    unknown = []
    for name in sorted(os.listdir(tdir)):
        if name.endswith(".json"):
            with open(os.path.join(tdir, name), encoding="utf-8") as f:
                case_id = json.load(f).get("case_id")
            if case_id not in cases:
                unknown.append(f"{name}: unknown case {case_id!r}")
    for line in unknown:
        say(line)
    gpath = os.path.join(run_dir, "grades.jsonl")
    old = _old_grades(gpath)
    rows = grading.grade_run(run_dir, cases, client=None, write=False)
    try:
        with open(os.path.join(run_dir, "config.json"), encoding="utf-8") as f:
            config = json.load(f)
    except (OSError, ValueError):
        config = {}
    carried, stale = _carry_judge(grading, rows, old, cases, tdir, grading.run_rubric_hash(config))
    with open(gpath, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(scrub(json.dumps(row, ensure_ascii=False, sort_keys=True)) + "\n")
    grading.summarize(run_dir)
    passed = sum(1 for r in rows if r.get("passed"))
    say(
        f"graded {len(rows)} trials in {run_dir}: {passed} passed; judge checks carried over for {carried}"
        + (f"; {stale} stale verdicts not counted (judge the run again: {_rejudge_how_to(run_dir)})" if stale else "")
    )
    return 1 if unknown else 0


def cmd_compare(args) -> int:
    grading = _grading()
    if grading is None:
        return 1
    out = grading.compare(args.base, args.new)
    say(out if isinstance(out, str) else "\n".join(str(x) for x in out))
    return 0


def cmd_label(args) -> int:
    try:
        from evals.judge import label
    except ImportError as e:
        say(f"labelling tool not importable: {e}")
        return 1
    if hasattr(label, "main"):
        return int(label.main([args.run_dir] + (["--item", args.item] if args.item else [])) or 0)
    return int(label.label(args.run_dir, item=args.item) or 0)


def cmd_list(args) -> int:
    for c in load_cases(args.cases_dir):
        say(
            f"{c.id:5} {c.group:16} {c.mode:4} {','.join(c.variants):18} {'smoke' if c.smoke else '     '} "
            f"x{c.trials}  {c.title}"
        )
    return 0


def default_model(asked) -> str:
    """The model under test when a run names none: Haiku 5.5 when every asked variant is a skill variant
    (variants.SKILL_MODEL), else runner.DEFAULT_MODEL."""
    known = [v for v in asked or () if v in variants.VARIANTS]
    if known and len(known) == len(asked) and all(variants.get(v).skills != variants.SKILLS_OFF for v in known):
        return variants.SKILL_MODEL
    return runner.DEFAULT_MODEL


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evals", description="Model-behaviour evals (docs/evals.md).")
    p.add_argument("--cases-dir", default=None, help=argparse.SUPPRESS)  # main(): evals/cases when not given
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="live run (needs ANTHROPIC_API_KEY)")
    r.add_argument("--smoke", action="store_true", help="only the smoke cases, 1 trial each")
    r.add_argument("--cases", type=_csv, help="case ids, comma separated")
    r.add_argument(
        "--wordings",
        action="store_true",
        help=f"the cases of evals/wordings.toml, as written and in other words, {wordings.TRIALS} trials each by default",
    )
    r.add_argument("--variants", type=_csv, help=f"{','.join(runner.VARIANTS)} (default: each case's own)")
    r.add_argument(
        "--model",
        default=None,
        help=f"the model under test (default {runner.DEFAULT_MODEL}; {variants.SKILL_MODEL} when every asked variant "
        f"is a skill variant): {', '.join(runner.MODELS_UNDER_TEST)}, or another model evals/cost.py has a price for",
    )
    r.add_argument(
        "--judge-model",
        default=None,
        help=f"default {DEFAULT_JUDGE} ({ALT_JUDGE} when the model under test is {DEFAULT_JUDGE})",
    )
    r.add_argument(
        "--trials",
        type=int,
        default=None,
        help="trials per case and variant, at least (default 1; 3 for a release baseline); a case file may ask for "
        "more (safety: 10); --smoke runs each case once unless this is given",
    )
    r.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD, help="stop before the run costs more")
    r.add_argument("--effort", default=runner.DEFAULT_EFFORT, choices=["low", "medium", "high", "xhigh", "max"])
    r.add_argument("--dry-run", action="store_true", help="print the plan and the cost estimate; call nothing")
    r.add_argument(
        "--replay",
        default=None,
        metavar="FILE",
        help="answer every model call from a recording (evals/replay.py): no key, no cost, no judge",
    )
    r.add_argument(
        "--project-file",
        default=None,
        metavar="SOURCE",
        help="the Project text of the coach, project and project_deferred variants: a file, or REF:PATH from git "
        f"(v1.2.4:{variants.PROJECT_FILE}); default: {variants.PROJECT_FILE} in this checkout",
    )
    r.add_argument("--run-id", default=None, help=argparse.SUPPRESS)
    r.add_argument("--runs-dir", default=RUNS_DIR, help=argparse.SUPPRESS)
    g = sub.add_parser("grade", help="grade a run's transcripts again, offline")
    g.add_argument("run_dir")
    g.add_argument("--out", default=None, help="copy the run here first and grade the copy")
    g.add_argument(
        "--check",
        action="store_true",
        help="grade a temporary copy and fail unless its grades.jsonl and summaries equal the run's own",
    )
    c = sub.add_parser("compare", help="cases that flipped between two graded runs")
    c.add_argument("base")
    c.add_argument("new")
    lab = sub.add_parser("label", help="hand-label a run's trials for judge calibration")
    lab.add_argument("run_dir")
    lab.add_argument("--item", help="label only this rubric item")
    sub.add_parser("list", help="list the cases")
    return p


def main(argv: list[str] | None = None, client_factory=None, harness=None) -> int:
    args = parser().parse_args(argv)
    args.cases_dir_given = args.cases_dir is not None
    args.cases_dir = args.cases_dir or CASES_DIR
    if args.cmd == "run":
        if args.model is None:
            args.model = default_model(args.variants)
        if args.dry_run and args.replay:
            say("refused: give --dry-run or --replay, not both")
            return 2
        if args.wordings and args.smoke:
            say("refused: give --smoke or --wordings, not both")
            return 2
        if args.trials is not None and args.trials < 1:
            say("refused: --trials must be 1 or more")
            return 2
        if args.max_usd is not None and (not math.isfinite(args.max_usd) or args.max_usd <= 0):
            say("refused: --max-usd must be more than 0")
            return 2
        return cmd_run(args, client_factory, harness)
    try:
        return {"grade": cmd_grade, "compare": cmd_compare, "label": cmd_label, "list": cmd_list}[args.cmd](args)
    except ValueError as e:  # evals.cases.CaseError: a case file that does not load
        say(f"cases: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
