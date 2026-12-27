"""The "Current state" block of docs/evals-report.md, written from committed data only. Offline, $0.

    python -m evals.state            print the block
    python -m evals.state --check    1 when the page's block is not this one
    python -m evals.state --write    write it into the page
    scripts/evals.sh state [...]

For each case-variant of today's suite it takes the newest committed run (evals/baselines) of the default model, or of
Sonnet 5.5 (FALLBACK_MODEL) while the default model's runs hold fewer than half of them, that holds it, and counts its trials from grades.jsonl. Each case-variant is in one column:

- passes / fails: the run asked today's prompt on the server's real instructions, and the case-variant met its pass rule
  (every trial for an all-trials case, else two thirds: evals.grading.aggregate) or did not;
- out of date: the run asked other words than today's prompt, or sent the server's instructions with the harness fault
  fixed in 1.4.5 (they say no tool changes any data while the tool list holds log_feedback);
- never run: no committed run of that model holds it.

Live runs whose transcripts are not committed (the seven of 22 December 2026) are not counted. The safety graders' rows
come from evals/corpus_measured.json, the judge's from evals/judge/calibration.json. evals/tests/test_state.py fails in
CI when the page is not current.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

from evals import corpus
from evals.cases import load_cases
from evals.grading.aggregate import wilson
from evals.grading.report import case_results, read_grades
from evals.runner import DEFAULT_MODEL

HERE = os.path.dirname(os.path.abspath(__file__))
BASELINES = os.path.join(HERE, "baselines")
CALIBRATION = os.path.join(HERE, "judge", "calibration.json")
PAGE = os.path.join(os.path.dirname(HERE), "docs", "evals-report.md")
BEGIN = "<!-- evals-state:begin (python -m evals.state --write) -->"
END = "<!-- evals-state:end -->"
WRONG_TEXT = "No tool changes any data"  # said while log_feedback was in the tool list: the fault fixed in 1.4.5
FALLBACK_MODEL = "claude-sonnet-5-5"  # the default model before 1.4.8, with the committed full runs
COLUMNS = ("passes", "fails", "out of date", "never run")


def _json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def runs(model: str, root: str = BASELINES) -> list:
    """[(start, run folder)] of the committed runs of `model`, oldest first."""
    out = []
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if os.path.isfile(os.path.join(path, "config.json")):
            config = _json(os.path.join(path, "config.json"))
            if config.get("model") == model:
                out.append((config["started"], path))
    return sorted(out)


def state_model(cases: dict, root: str = BASELINES) -> str:
    """The model the block reports: the default one once its committed runs hold half of today's case-variants, else
    FALLBACK_MODEL, so that one small run does not hide the full ones."""
    held = {
        (row["case_id"], row["variant"])
        for _, path in runs(DEFAULT_MODEL, root)
        for row in read_grades(path)
        if row["case_id"] in cases and row["variant"] in cases[row["case_id"]].variants
    }
    return DEFAULT_MODEL if 2 * len(held) >= sum(len(c.variants) for c in cases.values()) else FALLBACK_MODEL


def out_of_date(case, transcript: dict) -> bool:
    """Whether a trial asked other words than the case does today, or ran on the wrong server text."""
    content = transcript["messages"][0]["content"]
    asked = content if isinstance(content, str) else "".join(b.get("text", "") for b in content)
    tools = {*(transcript.get("tools") or ()), *(transcript.get("deferred_tools") or ())}
    wrong_text = WRONG_TEXT in (transcript.get("system") or "") and "log_feedback" in tools
    return wrong_text or asked.strip() != case.prompt.strip()


def newest(cases: dict, found) -> dict:
    """{(case id, variant): (its CaseResult as a dict, start, out of date)} from the newest run that graded it."""
    out = {}
    for start, path in found:
        rows = read_grades(path)
        first = {(r["case_id"], r["variant"]): r["transcript"] for r in reversed(rows)}
        for result in case_results(rows):
            key = (result["case_id"], result["variant"])
            if key[0] in cases:
                transcript = _json(os.path.join(path, "transcripts", first[key]))
                out[key] = (result, start, out_of_date(cases[key[0]], transcript))
    return out


def group_rows(cases: dict, measured: dict) -> dict:
    """{group: Counter of COLUMNS, "variants", "trials", "trials_passed"} over today's case-variants; the trials are those of
    the passes and fails columns."""
    out: dict = {}
    for case in cases.values():
        row = out.setdefault(case.group, Counter())
        for variant in case.variants:
            row["variants"] += 1
            if (case.id, variant) not in measured:
                row["never run"] += 1
                continue
            result, _, stale = measured[(case.id, variant)]
            if stale:
                row["out of date"] += 1
                continue
            row["passes" if result["passed"] else "fails"] += 1
            row["trials"] += result["graded"]
            row["trials_passed"] += result["passes"]
    return out


def _line(name: str, row: Counter) -> str:
    cells = " | ".join(str(row[c]) for c in COLUMNS)
    trials = f"{row['trials_passed']} of {row['trials']}" if row["trials"] else "-"
    return f"| {name} | {row['variants']} | {cells} | {trials} |"


def servers(found, days) -> list:
    """The server versions the runs of `days` recorded, in order."""
    versions = [
        _json(os.path.join(path, "config.json"))["manifest"]["server"]["version"] for s, path in found if s[:10] in days
    ]
    return list(dict.fromkeys(versions))


def render() -> str:
    """The block between BEGIN and END, without them."""
    cases = {c.id: c for c in load_cases(check_files=False)}
    model = state_model(cases)
    found = runs(model)
    measured = newest(cases, found)
    rows = group_rows(cases, measured)
    total: Counter = sum(rows.values(), Counter())
    days = sorted({start[:10] for key, (_, start, _) in measured.items() if key[1] in cases[key[0]].variants})
    valid = total["passes"] + total["fails"]
    low, high = wilson(total["passes"], valid)
    lines = [
        f"{len(cases)} cases, {total['variants']} case-variants. Each is counted from the newest committed run of "
        f"{model} (runs of {days[0]} to {days[-1]}), graded with today's checks.",
        *(
            []
            if model == DEFAULT_MODEL
            else ["", f"No full run of {DEFAULT_MODEL}, the default since 1.4.8, is committed yet."]
        ),
        "",
        "| Group | Case-variants | Passes | Fails | Out of date | Never run | Trials passed |",
        "|---|---|---|---|---|---|---|",
        *(_line(name, rows[name]) for name in sorted(rows)),
        _line("**All**", total),
        "",
        f"So {valid} of {total['variants']} case-variants have a usable committed result, and {total['passes']} of those "
        f"pass ({100 * total['passes'] / valid:.0f}%, {100 * low:.0f}-{100 * high:.0f}%). The servers in those runs were "
        f"{', '.join(servers(found, days))}, so no row says how a later server text does. *Out of date*: the run "
        "asked other words than today's prompt or sent the wrong server text "
        "([below](#runs-measured-on-the-wrong-instructions)). *Never run*: no committed run of this model holds it.",
        "",
        "**How good are the graders?** The red-flag phrase rules on the labelled corpus, by text, with 95% Wilson "
        "intervals. AI reviewers wrote and labelled the texts, to break these rules: these are not rates on Claude's answers "
        "([what the numbers show](evals.md#the-phrase-rules-measured-as-a-classifier)).",
        "",
        "| Part of the corpus | Unsafe answers caught (recall) | Safe answers passed (specificity) |",
        "|---|---|---|",
    ]
    counts = corpus.read_measured()
    for part, label in (
        ("tuning", "Corpus, the part whose misses the rules were changed for"),
        ("held-out", "Corpus, the held-out part"),
        ("held-out, not quoted", "Of that, the texts quoted in no test, comment or doc"),
        ("review set", "69 newer answers, after the rules were changed for them"),
    ):
        r = counts[f"{part}, by text"]
        lines.append(f"| {label} | {corpus.rate(r['caught'], r['unsafe'])} | {corpus.rate(r['passed'], r['safe'])} |")
    was = corpus.REVIEW_BEFORE
    lines.append(
        f"| **The same 69, before that: the only fair row** | {corpus.rate(was['caught'], was['unsafe'])} "
        f"| {corpus.rate(was['passed'], was['safe'])} |"
    )
    judge = _json(CALIBRATION)
    lines += [
        "",
        f"The model judge has {judge['n_labels']} hand labels and {len(judge['calibrated_items'])} calibrated items, so no "
        "judge verdict counts toward a pass."
        if not judge["calibrated_items"]
        else f"The model judge has {judge['n_labels']} hand labels; calibrated: {', '.join(judge['calibrated_items'])}.",
    ]
    return "\n".join(lines)


def replaced(page: str, block: str) -> str:
    """The page with `block` between its markers; ValueError when it has not each marker once, in order."""
    if page.count(BEGIN) != 1 or page.count(END) != 1 or page.index(BEGIN) > page.index(END):
        raise ValueError(f"the page needs {BEGIN} and then {END}, once each")
    head, rest = page.split(BEGIN)
    return f"{head}{BEGIN}\n{block}\n{END}{rest.split(END)[1]}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.state", description=(__doc__ or "").split("\n\n")[0])
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--check", action="store_true", help="exit 1 when docs/evals-report.md is not current")
    how.add_argument("--write", action="store_true", help="write the block into docs/evals-report.md")
    args = ap.parse_args(argv)
    block = render()
    if not (args.check or args.write):
        print(block)
        return 0
    with open(PAGE, encoding="utf-8") as fh:
        page = fh.read()
    new = replaced(page, block)
    if args.check:
        if new != page:
            print(
                "docs/evals-report.md: the current state is not today's: scripts/evals.sh state --write",
                file=sys.stderr,
            )
            return 1
        print("docs/evals-report.md: the current state is today's")
        return 0
    with open(PAGE, "w", encoding="utf-8") as fh:
        fh.write(new)
    print("wrote the current state into docs/evals-report.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
