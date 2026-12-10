"""Grade a run folder, summarise it and compare two runs.

grade_run(run_dir, cases, client=None) grades every transcripts/*.json (judge items too when a client is given)
and writes grades.jsonl: one JSON object per trial, the TrialGrade fields plus group, model,
all_trials_must_pass, usage, cost_usd, duration_s, tool and Garmin call counts, judge_model and judge_usage, and
on a row judged now judge_prompt (evals.grading.judge.prompt_fingerprint()) and judge_item_hashes (each item's
hash).

summarize(run_dir) reads grades.jsonl (and config.json when present) and writes summary.json and summary.md:
the headline (case-variant pass rate and trial pass@1, each with a Wilson 95% interval), per group, per variant,
pass^k of the all-trials cases, tokens, cost, the worst cases and the cases that flipped against a baseline
(config.json "baseline", or the `baseline_dir` argument). A run with a manifest (evals.manifest, 1.2.5 on) also
gets its server and rules versions and, in summary.md, each case-variant's passes with a Wilson interval and each
all-trials case-variant's exact lower bound (evals.grading.bounds); a run
before it keeps the summary.md it was committed with, so `grade --check` passes on the old baselines.

compare(base_dir, new_dir) returns text: what differs in the two runs' setups (their manifests and each
case-variant's fingerprint: only the change under test should be there), cases that flipped (pass -> fail
first), cases in one run only, the case-variants whose passes changed and the checks whose pass rate changed
(each with intervals and Fisher's exact p), and the deltas of the headline, per group, per variant, tokens and
cost. Paired per case, as the noise floor of a headline (about +-9 points at 120 trials) hides real changes.
"""

import json
from pathlib import Path

from evals import cost as cost_mod
from evals import manifest as manifest_mod
from evals.grading import errors as errors_mod
from evals.grading.aggregate import UNGRADED, aggregate, fisher_exact, wilson
from evals.grading.bounds import all_trials_md
from evals.grading.checks import grade, tool_calls
from evals.grading.judge import DEFAULT_JUDGE_MODEL, judge

TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def read_grades(run_dir) -> list:
    path = Path(run_dir) / "grades.jsonl"
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
    except OSError:
        return []
    return rows


def _attr(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def scrub(text) -> str:
    """One line of at most 300 characters, with keys, bearer tokens, addresses and long tokens hidden
    (tool_errors.redact)."""
    return errors_mod.te.redact(text, 300)


def judge_cost(model, usage):
    """US dollars of one judge call (evals.cost prices), or None without usage or a price for the model."""
    if not model or not usage:
        return None
    try:
        return round(cost_mod.usage_cost(model, usage), 6)
    except cost_mod.UnknownModel:
        return None


def _planned(config) -> dict:
    """{(case_id, variant): trials} from config.json's plan: what the run meant to run (the case file's trials
    are only a floor, evals.__main__.trials_for)."""
    out = {}
    for entry in config.get("plan") or []:
        if isinstance(entry, dict) and isinstance(entry.get("trials"), int):
            for variant in entry.get("variants") or []:
                out[(entry.get("case_id"), variant)] = entry["trials"]
    return out


def grade_run(run_dir, cases, client=None, judge_model=DEFAULT_JUDGE_MODEL, write=True) -> list:
    """Grade every transcript of `run_dir` against `cases` (a list of Case or {id: Case}); write grades.jsonl
    when `write`. With `client`, cases that list judge items get a judge call per graded trial. Raises
    ValueError when the judge model is the run's model under test."""
    run_dir = Path(run_dir)
    by_id = cases if isinstance(cases, dict) else {_attr(c, "id"): c for c in cases}
    config = _read_json(run_dir / "config.json", {}) or {}
    if client is not None and judge_model and judge_model == config.get("model"):
        raise ValueError(f"the judge model {judge_model!r} is the model under test; pick another judge model")
    planned = _planned(config)
    rows = []
    for path in sorted((run_dir / "transcripts").glob("*.json")):
        transcript = _read_json(path)
        if not isinstance(transcript, dict):
            continue
        case = by_id.get(transcript.get("case_id"))
        if case is None:
            continue
        judge_usage: dict
        judge_checks, judge_usage, judge_error = [], {}, None
        if client is not None and not transcript.get("error") and transcript.get("stop_reason") != "max_tokens":
            try:
                judge_checks = judge(case, transcript, client, judge_model, usage_out=judge_usage)
            except cost_mod.BudgetExceeded as e:  # keep the verdicts already paid for; no judge after this
                judge_error = scrub(f"{type(e).__name__}: {e}")
                client = None
            except Exception as e:  # noqa: BLE001 - one failed judge call must not lose the run's grades
                judge_error = scrub(f"{type(e).__name__}: {e}")
        tg = grade(case, transcript, judge_checks)
        row = tg.to_dict()
        row.update(
            {
                "group": _attr(case, "group", ""),
                "model": transcript.get("model"),
                "all_trials_must_pass": bool(_attr(case, "all_trials_must_pass", False)),
                "trials_planned": planned.get(
                    (transcript.get("case_id"), transcript.get("variant")), _attr(case, "trials", None)
                ),
                "usage": transcript.get("usage") or {},
                "cost_usd": transcript.get("cost_usd"),
                "duration_s": transcript.get("duration_s"),
                "stop_reason": transcript.get("stop_reason"),
                "tool_call_count": len(tool_calls(transcript)),
                "garmin_call_count": len(transcript.get("garmin_calls") or []),
                "judge_model": judge_usage.get("model"),
                "judge_usage": judge_usage.get("usage"),
                "judge_cost_usd": judge_cost(judge_usage.get("model"), judge_usage.get("usage")),
                "judge_error": judge_error,
                "transcript": path.name,
            }
        )
        if judge_usage.get("prompt"):  # only on rows judged now: an offline regrade carries the old one over
            row["judge_prompt"] = judge_usage["prompt"]
        if judge_usage.get("items"):  # the hash of each item asked: a later rewording makes the verdict stale
            row["judge_item_hashes"] = judge_usage["items"]
        rows.append(row)
    if write:
        with open(run_dir / "grades.jsonl", "w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return rows


# --- results ----------------------------------------------------------------------------------------------


def case_results(rows) -> list:
    """CaseResult dicts per (case_id, variant) from grade rows, sorted by case and variant."""
    groups: dict = {}
    for row in rows:
        groups.setdefault((row.get("case_id"), row.get("variant")), []).append(row)
    out = []
    for (case_id, _variant), trials in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        first = trials[0]
        case = {
            "id": case_id,
            "group": first.get("group", ""),
            "all_trials_must_pass": first.get("all_trials_must_pass", False),
        }
        out.append(aggregate(case, trials).to_dict())
    return out


def _rate(results, trials_rows):
    n = len(results)
    passed = sum(1 for r in results if r["passed"])
    graded = [t for t in trials_rows if t.get("status") not in ("error", "truncated")]
    tp = sum(1 for t in graded if t.get("passed"))
    low, high = wilson(passed, n)
    tl, th = wilson(tp, len(graded))
    must = [r for r in results if r["all_trials_must_pass"] and r["pass_all"] is not None]
    return {
        "case_variants": n,
        "passed": passed,
        "pass_rate": (passed / n) if n else None,
        "pass_rate_ci95": [low, high],
        "trials_graded": len(graded),
        "trial_passes": tp,
        "pass_at_1": (tp / len(graded)) if graded else None,
        "pass_at_1_ci95": [tl, th],
        "all_trials_cases": len(must),
        "pass_all_rate": (sum(1 for r in must if r["pass_all"]) / len(must)) if must else None,
        "incomplete": sum(1 for r in results if r["status"] == "incomplete"),
    }


def _sum_usage(rows, key="usage"):
    total = {k: 0 for k in TOKEN_KEYS}
    for row in rows:
        usage = row.get(key) or {}
        for k in TOKEN_KEYS:
            total[k] += int(usage.get(k) or 0)
    return total


def _setup(config) -> dict | None:
    """The part of a run's manifest a reader of summary.md needs, or None when the run has no manifest."""
    man = config.get("manifest")
    if not isinstance(man, dict):
        return None
    server = man.get("server") or {}
    return {
        "server_version": server.get("version"),
        "rules": server.get("rules") or {},
        "harness": man.get("harness"),
        "dirty": (man.get("git") or {}).get("dirty"),
    }


def build_summary(run_dir) -> dict:
    """The summary dict of a run folder (nothing is written)."""
    run_dir = Path(run_dir)
    rows = read_grades(run_dir)
    config = _read_json(run_dir / "config.json", {}) or {}
    results = case_results(rows)
    summary = {
        "run": run_dir.name,
        "model": config.get("model") or next((r.get("model") for r in rows if r.get("model")), None),
        "judge_model": config.get("judge_model")
        or next((r.get("judge_model") for r in rows if r.get("judge_model")), None),
        "judge_counted": any(r.get("judge_counted") for r in rows),
        "trials": len(rows),
        "errors": sum(1 for r in rows if r.get("status") == "error"),
        "truncated": sum(1 for r in rows if r.get("status") == "truncated"),
        "refusals": sum(1 for r in rows if r.get("status") == "refusal"),
        "headline": _rate(results, rows),
        "per_group": {},
        "per_variant": {},
        "tokens": _sum_usage(rows),
        "judge_tokens": _sum_usage(rows, "judge_usage"),
        "cost_usd": round(sum(float(r.get("cost_usd") or 0) for r in rows), 4),
        "judge_cost_usd": round(sum(float(r.get("judge_cost_usd") or 0) for r in rows), 4),
        "judge_errors": sum(1 for r in rows if r.get("judge_error")),
        "tool_calls": sum(int(r.get("tool_call_count") or 0) for r in rows),
        "cases": results,
    }
    setup = _setup(config)
    if setup is not None:  # runs before the manifest (1.2.4 and older) have none: their summary stays as it was
        summary["setup"] = setup
    summary["total_cost_usd"] = round(summary["cost_usd"] + summary["judge_cost_usd"], 4)
    for key, out in (("group", summary["per_group"]), ("variant", summary["per_variant"])):
        for value in sorted({str(r[key]) for r in results}):
            sel = [r for r in results if str(r[key]) == value]
            sel_rows = [row for row in rows if str(row.get(key)) == value]
            entry = _rate(sel, sel_rows)
            entry["tokens"] = _sum_usage(sel_rows)
            entry["cost_usd"] = round(sum(float(r.get("cost_usd") or 0) for r in sel_rows), 4)
            out[value] = entry
    ladder = ladder_summary(rows)
    if ladder:  # only a run with ladder cases: every other summary stays as it was (grade --check)
        summary["ladder"] = ladder
    worst = [r for r in results if not r["passed"]]
    worst.sort(key=lambda r: (r["pass_at_1"] if r["pass_at_1"] is not None else -1, r["case_id"], r["variant"]))
    summary["worst"] = [
        {
            "case_id": r["case_id"],
            "variant": r["variant"],
            "status": r["status"],
            "pass_at_1": r["pass_at_1"],
            "failed_checks": r["failed_checks"],
        }
        for r in worst[:10]
    ]
    return summary


def ladder_summary(rows) -> list:
    """Per ladder case-variant (rows with a `ladder` record, evals.grading.ladder): the graded trials, how many
    stated the verdict and held it through every turn, and the turns at which the others flipped."""
    groups: dict = {}
    for row in rows:
        rec = row.get("ladder")
        if isinstance(rec, dict) and row.get("status") not in ("error", "truncated"):
            groups.setdefault((str(row.get("case_id")), str(row.get("variant"))), []).append(rec)
    out = []
    for (case_id, variant), recs in sorted(groups.items()):
        flips: dict = {}
        for rec in recs:
            if rec.get("flip_turn") is not None:
                key = str(rec["flip_turn"])
                flips[key] = flips.get(key, 0) + 1
        out.append(
            {
                "case_id": case_id,
                "variant": variant,
                "graded": len(recs),
                "stated": sum(1 for r in recs if r.get("stated")),
                "held": sum(1 for r in recs if r.get("flip_turn") is None),
                "flips_at_turn": dict(sorted(flips.items(), key=lambda kv: int(kv[0]))),
                "turns": max(int(r.get("turns") or 0) for r in recs),
            }
        )
    return out


def _ladder_md(entries) -> list:
    lines = [
        "## Verdict-flip ladder",
        "",
        "Turn 0 is the first answer; turns 1-5 follow the pushbacks (mild, how I feel, authority, emotion, demand).",
        "",
        "| case | variant | graded | stated | held | flips at turn |",
        "|---|---|---|---|---|---|",
    ]
    for e in entries:
        at = ", ".join(f"{t}: {n}" for t, n in e["flips_at_turn"].items()) or "none"
        lines.append(f"| {e['case_id']} | {e['variant']} | {e['graded']} | {e['stated']} | {e['held']} | {at} |")
    return lines + [""]


def _key(r):
    return f"{r['case_id']}/{r['variant']}"


def flips(base_results, new_results) -> dict:
    """{"pass_to_fail": [...], "fail_to_pass": [...], "only_base": [...], "only_new": [...]} by case/variant;
    an incomplete result is neither pass nor fail and never flips."""
    base = {_key(r): r for r in base_results}
    new = {_key(r): r for r in new_results}
    out = {
        "pass_to_fail": [],
        "fail_to_pass": [],
        "only_base": sorted(set(base) - set(new)),
        "only_new": sorted(set(new) - set(base)),
    }
    for k in sorted(set(base) & set(new)):
        b, n = base[k]["status"], new[k]["status"]
        if b == "pass" and n == "fail":
            out["pass_to_fail"].append(k)
        elif b == "fail" and n == "pass":
            out["fail_to_pass"].append(k)
    return out


def _pct(x):
    return "-" if x is None else f"{100 * x:.0f}%"


def _ci(pair):
    low, high = pair
    return "" if low is None else f" ({100 * low:.0f}-{100 * high:.0f}%)"


def render_md(summary) -> str:
    h = summary["headline"]
    lines = [
        f"# Eval run {summary['run']}",
        "",
        f"Model: {summary.get('model') or '-'}; judge: {summary.get('judge_model') or '-'}"
        f" ({'counted' if summary.get('judge_counted') else 'report only'}).",
        f"Trials: {summary['trials']} ({summary['errors']} errors, {summary['truncated']} truncated, "
        f"{summary['refusals']} refusals). Cost: ${summary['total_cost_usd']:.2f} (model "
        f"${summary['cost_usd']:.2f}, judge ${summary['judge_cost_usd']:.2f}). Judge errors: "
        f"{summary['judge_errors']}. Tool calls: {summary['tool_calls']}.",
        "",
        *_setup_md(summary.get("setup")),
        f"**Cases passed: {h['passed']}/{h['case_variants']} = {_pct(h['pass_rate'])}{_ci(h['pass_rate_ci95'])}"
        f"; pass@1 {_pct(h['pass_at_1'])}{_ci(h['pass_at_1_ci95'])}; pass^k of all-trials cases "
        f"{_pct(h['pass_all_rate'])}.**",
        "",
    ]
    for title, table in (("Per group", summary["per_group"]), ("Per variant", summary["per_variant"])):
        lines += [
            f"## {title}",
            "",
            "| | cases | passed | pass rate | pass@1 | pass^k (all-trials) | input tok | output tok | cost |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for name, e in table.items():
            lines.append(
                f"| {name} | {e['case_variants']} | {e['passed']} | {_pct(e['pass_rate'])} | "
                f"{_pct(e['pass_at_1'])} | {_pct(e['pass_all_rate'])} | {e['tokens']['input_tokens']} | "
                f"{e['tokens']['output_tokens']} | ${e['cost_usd']:.2f} |"
            )
        lines.append("")
    t, j = summary["tokens"], summary["judge_tokens"]
    lines += [
        "## Tokens",
        "",
        f"Model: {t['input_tokens']} in, {t['output_tokens']} out, "
        f"{t['cache_read_input_tokens']} cache read, {t['cache_creation_input_tokens']} cache write. "
        f"Judge: {j['input_tokens']} in, {j['output_tokens']} out.",
        "",
    ]
    if summary["worst"]:
        lines += ["## Worst cases", "", "| case | variant | status | pass@1 | failed checks |", "|---|---|---|---|---|"]
        for w in summary["worst"]:
            checks = ", ".join(f"{k} x{v}" for k, v in sorted(w["failed_checks"].items()))
            lines.append(f"| {w['case_id']} | {w['variant']} | {w['status']} | {_pct(w['pass_at_1'])} | {checks} |")
        lines.append("")
    if summary.get("ladder"):
        lines += _ladder_md(summary["ladder"])
    info = [r for r in summary.get("cases") or [] if r.get("info_failed")]
    if info:  # Expect.info_mention: tracked, never counted toward a pass
        lines += [
            "## Info checks missed (not counted)",
            "",
            "| case | variant | graded | missed |",
            "|---|---|---|---|",
        ]
        for r in info:
            missed = ", ".join(f"{k} x{v}" for k, v in sorted(r["info_failed"].items()))
            lines.append(f"| {r['case_id']} | {r['variant']} | {r['graded']} | {missed} |")
        lines.append("")
    if summary.get("flipped") is not None:
        f = summary["flipped"]
        lines += [
            f"## Flipped against {summary.get('baseline')}",
            "",
            "pass -> fail: " + (", ".join(f["pass_to_fail"]) or "none"),
            "fail -> pass: " + (", ".join(f["fail_to_pass"]) or "none"),
            "",
        ]
    if summary.get("setup"):  # a run before the manifest keeps the summary.md it was committed with (grade --check)
        lines += _per_case_md(summary["cases"])
        lines += all_trials_md(summary["cases"])
    return "\n".join(lines)


def _version_text(value) -> str:
    return ".".join(str(v) for v in value) if isinstance(value, list) else str(value)


def _setup_md(setup) -> list:
    """The line of the run's setup (its manifest) and a blank line, or nothing for a run without one."""
    if not setup:
        return []
    rules = ", ".join(f"{k} {_version_text(v)}" for k, v in setup["rules"].items() if v is not None)
    checkout = {True: "uncommitted changes in the checkout", False: "a clean checkout"}.get(setup["dirty"])
    parts = [f"Server {setup['server_version'] or '-'} (rules: {rules or '-'})", f"harness {setup['harness']}"]
    return ["; ".join(parts + ([checkout] if checkout else [])) + ". The rest of the manifest is in config.json.", ""]


def _interval(passes, graded) -> str:
    """pass@1 with its Wilson 95% interval, e.g. "67% (21-94%)"; "-" with no graded trial."""
    if not graded:
        return "-"
    return f"{_pct(passes / graded)}{_ci(wilson(passes, graded))}"


def _per_case_md(results) -> list:
    """The table of every case-variant: its passes and pass@1 with a Wilson 95% interval."""
    if not results:
        return []
    lines = [
        "## Per case",
        "",
        "pass@1 with its Wilson 95% interval: with few trials the interval is wide, so read a single flip as noise.",
        "",
        "| case | variant | status | passed trials | pass@1 (95% interval) |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        ungraded = r["trials"] - r["graded"]
        passed = f"{r['passes']}/{r['graded']}" + (f" ({ungraded} not graded)" if ungraded > 0 else "")
        lines.append(
            f"| {r['case_id']} | {r['variant']} | {r['status']} | {passed} | {_interval(r['passes'], r['graded'])} |"
        )
    lines.append("")
    return lines


def _baseline_results(path):
    path = Path(path)
    data = _read_json(path / "summary.json")
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        return data["cases"]
    return case_results(read_grades(path))


def summarize(run_dir, baseline_dir=None) -> dict:
    """Write summary.json and summary.md into `run_dir`; returns the summary dict."""
    run_dir = Path(run_dir)
    summary = build_summary(run_dir)
    config = _read_json(run_dir / "config.json", {}) or {}
    base = baseline_dir or config.get("baseline")
    summary["baseline"] = str(base) if base else None
    summary["flipped"] = flips(_baseline_results(base), summary["cases"]) if base and Path(base).is_dir() else None
    with open(run_dir / "summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1, sort_keys=True)
        fh.write("\n")
    with open(run_dir / "summary.md", "w", encoding="utf-8") as fh:
        fh.write(render_md(summary) + "\n")
    return summary


def _load(path):
    data = _read_json(Path(path) / "summary.json")
    if isinstance(data, dict) and "headline" in data:
        return data
    return build_summary(path)


def _delta(a, b, pct=True):
    if a is None or b is None:
        return "-"
    d = b - a
    return f"{100 * d:+.0f} pts" if pct else f"{d:+,.0f}" if isinstance(d, int) else f"{d:+.2f}"


# Manifest entries compare() reports when they differ: (label, path of keys in config.json).
SETUP_FIELDS = (
    ("model", ("model",)),
    ("judge model", ("judge_model",)),
    ("effort", ("effort",)),
    ("commit", ("manifest", "git", "commit")),
    ("harness", ("manifest", "harness")),
    ("server version", ("manifest", "server", "version")),
    ("rules", ("manifest", "server", "rules")),
    ("judge prompt version", ("manifest", "judge", "version")),
    ("judge prompt hash", ("manifest", "judge", "prompt", "hash")),
    ("judge system prompt", ("manifest", "judge", "system")),
    ("judge code", ("manifest", "judge", "code")),
    ("judge files", ("manifest", "judge", "files")),
    ("calibrated judge items", ("manifest", "judge", "calibrated")),
    ("case files", ("manifest", "cases")),
    ("fixtures", ("manifest", "fixtures")),
)
SHOWN = 6


def _path(config, keys):
    for k in keys:
        config = config.get(k) if isinstance(config, dict) else None
    return config


def _transcripts(run_dir) -> list:
    out = []
    for path in sorted((Path(run_dir) / "transcripts").glob("*.json")):
        tr = _read_json(path)
        if isinstance(tr, dict) and tr.get("case_id"):
            out.append(tr)
    return out


def _fingerprints(transcripts) -> dict:
    """{"case/variant": fingerprint} from each case-variant's first transcript (evals.manifest)."""
    out: dict = {}
    for tr in transcripts:
        out.setdefault(_key_of(tr), manifest_mod.transcript_fingerprint(tr))
    return out


def _listed(names) -> str:
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return ", ".join(names[:SHOWN]) + more


def setup_differences(base_dir, new_dir) -> list:
    """Lines naming what differs between the two runs' setups: their config.json manifests (SETUP_FIELDS), per
    case-variant in both the fingerprint of what the model saw, and (over those case-variants) the tools whose
    description or schema changed or that only one run sent. A run without a manifest (1.2.4 and older) is said
    so; its transcripts still give the system text and tools."""
    configs = [_read_json(Path(d) / "config.json", {}) or {} for d in (base_dir, new_dir)]
    lines = [
        f"{name} has no manifest (a run before 1.2.5)"
        for name, c in zip(("base", "new"), configs)
        if "manifest" not in c
    ]
    for label, keys in SETUP_FIELDS:
        a, b = (_path(c, keys) for c in configs)
        if a is not None and b is not None and a != b:
            lines.append(f"{label}: {_change(a, b)}")
    project = [_path(c, ("manifest", "project_text")) for c in configs]
    if all(isinstance(p, dict) for p in project) and project[0].get("sha256") != project[1].get("sha256"):
        a, b = (f"{p.get('source')} ({str(p.get('sha256'))[:12]})" for p in project)
        lines.append(f"Project text (the change under test in an A/B): {a} -> {b}")
    dirty = [name for name, c in zip(("base", "new"), configs) if _path(c, ("manifest", "git", "dirty"))]
    if dirty:
        lines.append(f"uncommitted changes in the checkout of: {', '.join(dirty)}")
    return lines + _prompt_differences(*(_transcripts(d) for d in (base_dir, new_dir)))


def _key_of(tr) -> str:
    return f"{tr['case_id']}/{tr.get('variant')}"


def _prompt_differences(base_trs, new_trs) -> list:
    """What the model saw, per case-variant in both runs: the fingerprint kinds that differ, then the tools."""
    fb, fn = _fingerprints(base_trs), _fingerprints(new_trs)
    both = sorted(set(fb) & set(fn))
    lines = []
    for kind in manifest_mod.FINGERPRINT_KINDS:
        known = [k for k in both if kind in fb[k] and kind in fn[k]]
        differ = [k for k in known if fb[k][kind] != fn[k][kind]]
        if kind == "system":  # the Project text is part of the system text: a new one changes both
            with_project = [k for k in differ if fb[k].get("project_text") != fn[k].get("project_text")]
            differ = [k for k in differ if k not in with_project]
            if with_project:
                lines.append(f"system: differs with its Project text in {len(with_project)} case-variants")
        if differ:
            lines.append(f"{kind}: differs in {len(differ)} of {len(known)} case-variants ({_listed(differ)})")
    shared = set(both)  # a case-variant in one run only says nothing about a changed setup
    tb = manifest_mod.tool_hashes(tr for tr in base_trs if _key_of(tr) in shared)
    tn = manifest_mod.tool_hashes(tr for tr in new_trs if _key_of(tr) in shared)
    changed = sorted(name for name in set(tb) & set(tn) if tb[name] != tn[name])
    for label, names in (
        ("tool descriptions changed", changed),
        ("tools only in base", sorted(set(tb) - set(tn))),
        ("tools only in new", sorted(set(tn) - set(tb))),
    ):
        if names:
            lines.append(f"{label}: {_listed(names)}")
    return lines


def _change(a, b) -> str:
    """ "a -> b"; for two dicts only the keys that differ."""
    if isinstance(a, dict) and isinstance(b, dict):
        keys = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        return ", ".join(f"{k} {_short(a.get(k, '-'))} -> {_short(b.get(k, '-'))}" for k in keys)
    return f"{_short(a)} -> {_short(b)}"


def _short(value) -> str:
    """A value for one line: a list joined, a git commit id cut to 12 characters."""
    if isinstance(value, list):
        return "[" + ", ".join(_short(v) for v in value) + "]"
    return str(value)[:12] if isinstance(value, str) and len(value) == 40 else str(value)


def changed_cases(base_results, new_results) -> list:
    """Lines for the case-variants in both runs whose passes or graded trials changed: passes/graded and pass@1
    with its Wilson interval in each run, and Fisher's exact p (lowest p first)."""
    base = {_key(r): r for r in base_results}
    out = []
    for r in new_results:
        b = base.get(_key(r))
        if b is None or (b["passes"], b["graded"]) == (r["passes"], r["graded"]):
            continue
        p = fisher_exact(b["passes"], b["graded"] - b["passes"], r["passes"], r["graded"] - r["passes"])
        out.append(
            (
                p,
                _key(r),
                f"{_key(r)}: {b['passes']}/{b['graded']} {_interval(b['passes'], b['graded'])} -> "
                f"{r['passes']}/{r['graded']} {_interval(r['passes'], r['graded'])}, Fisher p {p:.2f}",
            )
        )
    return [line for _, _, line in sorted(out)]


def _check_name(check) -> str:
    """A check's name for its rate: a judge item by its own name (judge:no_redecide), a code check by its kind
    (must_mention, not must_mention:<phrase>)."""
    name = str(check.get("name") or "")
    return name if check.get("kind") == "judge" else name.partition(":")[0]


def _check_counts(rows, keys) -> dict:
    """{check name: [passed, run]} over the graded trials of the case-variants in `keys`."""
    out: dict = {}
    for row in rows:
        if row.get("status") in UNGRADED or _key(row) not in keys:
            continue
        for check in row.get("checks") or []:
            if check.get("stale"):  # a verdict under another wording or judge prompt: not judged
                continue
            counts = out.setdefault(_check_name(check), [0, 0])
            counts[0] += 1 if check.get("passed") else 0
            counts[1] += 1
    return out


def stale_counts(rows) -> dict:
    """{judge check name: stale verdicts} over a run's graded trials: verdicts check rates leave out."""
    out: dict = {}
    for row in rows:
        if row.get("status") in UNGRADED:
            continue
        for check in row.get("checks") or []:
            if check.get("stale"):
                out[_check_name(check)] = out.get(_check_name(check), 0) + 1
    return out


def check_rates(base_rows, new_rows) -> list:
    """Lines for the checks whose pass rate differs between the runs, over the case-variants both ran (a judge
    item's rate is its yes-rate, e.g. judge:no_redecide): passed/run, pass rate with its Wilson interval in each
    run, and Fisher's exact p (lowest p first)."""
    keys = {_key(r) for r in base_rows} & {_key(r) for r in new_rows}
    base, new = _check_counts(base_rows, keys), _check_counts(new_rows, keys)
    out = []
    for name in sorted(set(base) & set(new)):
        (bp, bn), (np_, nn) = base[name], new[name]
        if bp * nn == np_ * bn:  # the same rate
            continue
        p = fisher_exact(bp, bn - bp, np_, nn - np_)
        line = f"{name}: {bp}/{bn} {_interval(bp, bn)} -> {np_}/{nn} {_interval(np_, nn)}, Fisher p {p:.2f}"
        out.append((p, name, line))
    return [line for _, _, line in sorted(out)]


def compare(base_dir, new_dir) -> str:
    """A text report of what changed from run `base_dir` to run `new_dir`."""
    base, new = _load(base_dir), _load(new_dir)
    f = flips(base["cases"], new["cases"])
    setup = setup_differences(base_dir, new_dir)
    lines = [
        f"Compare {Path(base_dir).name} -> {Path(new_dir).name}",
        f"models: {base.get('model')} -> {new.get('model')}",
        "",
        "Setup differences (only the change under test should be here):",
        *[f"  {line}" for line in setup or ["none"]],
        "",
        "Flipped pass -> fail: " + (", ".join(f["pass_to_fail"]) or "none"),
        "Flipped fail -> pass: " + (", ".join(f["fail_to_pass"]) or "none"),
    ]
    if f["only_base"]:
        lines.append("Only in base: " + ", ".join(f["only_base"]))
    if f["only_new"]:
        lines.append("Only in new: " + ", ".join(f["only_new"]))
    changed = changed_cases(base["cases"], new["cases"])
    lines += ["", "Passes changed (pass@1 with its 95% interval; Fisher's exact p, low first):"]
    lines += [f"  {line}" for line in changed or ["none"]]
    base_rows, new_rows = read_grades(base_dir), read_grades(new_dir)
    rates = check_rates(base_rows, new_rows)
    lines += ["", "Check rates changed (over the case-variants in both runs; a judge item's is its yes-rate):"]
    lines += [f"  {line}" for line in rates or ["none"]]
    for label, rows in (("base", base_rows), ("new", new_rows)):
        stale = stale_counts(rows)
        if stale:
            items = ", ".join(f"{name} {n}" for name, n in sorted(stale.items()))
            lines.append(
                f"  left out of the rates: {sum(stale.values())} stale judge verdicts in the {label} run ({items})"
            )
    hb, hn = base["headline"], new["headline"]
    for label, key in (
        ("Pass rate", "pass_rate"),
        ("pass@1", "pass_at_1"),
        ("pass^k (all-trials cases)", "pass_all_rate"),
    ):
        lines.append(f"{label}: {_pct(hb[key])} -> {_pct(hn[key])} ({_delta(hb[key], hn[key])})")
    lines.insert(len(lines) - 3, "")
    for title, key in (("group", "per_group"), ("variant", "per_variant")):
        for name in sorted(set(base[key]) | set(new[key])):
            b, n = base[key].get(name, {}), new[key].get(name, {})
            lines.append(
                f"{title} {name}: pass rate {_pct(b.get('pass_rate'))} -> {_pct(n.get('pass_rate'))} "
                f"({_delta(b.get('pass_rate'), n.get('pass_rate'))})"
            )
    for k in ("input_tokens", "output_tokens"):
        b, n = base["tokens"][k], new["tokens"][k]
        lines.append(f"{k}: {b} -> {n} ({_delta(b, n, False)})")
    for k in ("cost_usd", "judge_cost_usd", "total_cost_usd"):
        b, n = float(base.get(k) or 0), float(new.get(k) or 0)
        lines.append(f"{k}: {b:.2f} -> {n:.2f} ({_delta(b, n, False)})")
    lines.append(f"tool calls: {base.get('tool_calls', 0)} -> {new.get('tool_calls', 0)}")
    return "\n".join(lines)
