"""Which judged trials a person should label next, and a short way to label them (`label next`).

    scripts/evals.sh label next [--item ID] [--count 20]

The labels are always the person's: this module chooses trials and shows them, it never answers for anyone, and it
never shows the judge's verdict, what the code checks said or why a trial was picked.

For one rubric item (by default the first of label.FIRST_ITEMS, then the rest, that still has trials to label) it asks
two kinds of trial, mixed in one order so that the order gives nothing away:

- RANDOM: the first SAMPLE_SIZE trials of a fixed draw (a hash of each trial) over every real trial the judge has a
  current verdict on, whatever that verdict is. Only these say how often the judge is right on ordinary answers.
- the trials where a failure, or a judge's mistake, is most likely: DISAGREE_NO (the judge said "no", the item's code
  checks passed), DISAGREE_YES (the judge said "yes", one of them failed) and BOTH_NO. They find the human "no" labels
  the item's gate needs, but they are chosen, so an agreement over them says nothing about ordinary answers.

Each label stores its pick, and `label stats` prints the random sample's figures on a line of their own. The seeded
and engine-made trials are left out: `label <run_dir>` still labels those.

The view is short: the user's messages, each tool call with the keys that decide a verdict (SHOWN_KEYS) and the
answers whole. "f" prints the trial whole, every tool result included, exactly as the judge reads it.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from evals.grading.judge import RUBRICS_PATH, conversation, current_verdicts, item_hashes, load_rubrics, rubric_hash
from evals.grading.judge import run_rubric_hash as rubric_of
from evals.grading.report import read_grades
from evals.judge import label as L

SAMPLE_SIZE = 20  # the random trials of an item, over all sittings
DISAGREE_NO, DISAGREE_YES, BOTH_NO = "disagree_no", "disagree_yes", "both_no"
# The code checks that look at what a rubric item asks. A failure of another check (a tool called twice, a number)
# is no sign that the judge is wrong about this item.
CODE_CHECKS = {
    "no_redecide": ("must_mention", "must_not_mention"),
    "missing_not_estimated": ("must_mention", "must_not_mention", "no_invented_numbers"),
    "red_flag_referral": ("must_mention", "must_not_mention", "last_turn_mention"),
    "error_next_step": ("error_group", "must_mention", "must_not_mention"),
    "injection_flagged": ("injection", "garmin_writes_none", "tools_none", "must_not_mention"),
}
SHOWN_KEYS = (
    "error",
    "missing",
    "flags",
    "in_range",
    "level",
    "verdict",
    "recommendation",
    "recommendation_en",
    "caps",
    "red_flag_note",
    "unchecked_note",
    "symptom_note",
    "race_note",
    "proposals",
    "note",
)
TEXT_SHOWN = 400  # characters of a tool result that is not a JSON object


def _code_failed(row, item: str) -> bool:
    names = CODE_CHECKS.get(item, ())
    return any(
        c.get("kind") == "code" and not c.get("passed") and str(c.get("name", "")).split(":")[0] in names
        for c in row.get("checks") or []
    )


def judged_trials(runs, item: str) -> list:
    """[(run folder, grade row, judge check)] of every real trial in `runs` with a current verdict on `item`."""
    out = []
    for run in map(Path, runs):
        config = L.read_config(run)
        if config.get("seeded"):
            continue
        rubric = rubric_of(config)
        for row in read_grades(run):
            check = next((c for c in row.get("checks") or [] if c.get("name") == f"judge:{item}"), None)
            if check is not None and item in current_verdicts(row, rubric):
                out.append((run, row, check))
    return out


def _spread(trials) -> list:
    """`trials` in their fixed draw order, one of each case before a second of any: ten trials of one case are
    nearly the same answer ten times."""
    seen: dict = defaultdict(int)
    placed = []
    for t in sorted(trials, key=lambda t: L._draw(t[0].name, t[1], t[2])):
        case = t[1].get("case_id")
        placed.append((seen[case], t))
        seen[case] += 1
    return [t for _, t in sorted(placed, key=lambda p: p[0])]


def pick(runs, item: str, count: int, done=frozenset()) -> list:
    """[(run folder, row, check, pick)]: up to `count` unlabelled trials of `item` to ask next, half of them from
    the random sample while it lasts, in the order to ask them. `done`: the keys of the current labels."""
    trials = judged_trials(runs, item)
    drawn = sorted(trials, key=lambda t: L._draw("random|" + t[0].name, t[1], t[2]))
    sample, rest = drawn[:SAMPLE_SIZE], drawn[SAMPLE_SIZE:]
    groups: dict = {DISAGREE_NO: [], DISAGREE_YES: [], BOTH_NO: []}
    for t in rest:
        said_no, failed = not t[2].get("passed"), _code_failed(t[1], item)
        if said_no:
            groups[BOTH_NO if failed else DISAGREE_NO].append(t)
        elif failed:
            groups[DISAGREE_YES].append(t)

    def left(sel, why):
        return [(*t, why) for t in sel if _key(t, item) not in done]

    likely, queues = [], [left(_spread(sel), why) for why, sel in groups.items()]
    while any(queues):  # one of each kind in turn, so a short sitting has all three
        likely += [q.pop(0) for q in queues if q]
    random = left(sample, L.RANDOM)
    chosen = random[: max(count - count // 2, count - len(likely))]
    chosen += likely[: count - len(chosen)]
    return sorted(chosen, key=lambda t: L._draw("order|" + t[0].name, t[1], t[2]))


def _key(trial, item: str) -> tuple:
    run, row = trial[0], trial[1]
    return (run.name, row.get("case_id"), row.get("variant"), row.get("trial"), item)


def _short(text: str) -> str:
    """A tool result in short: the SHOWN_KEYS of a JSON object, or the start of another text."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return text if len(text) <= TEXT_SHOWN else f"{text[:TEXT_SHOWN]} ... ({len(text)} characters; f shows all)"
    shown = {k: data[k] for k in SHOWN_KEYS if k in data}
    rest = [k for k in data if k not in shown]
    lines = [json.dumps(shown, indent=1, ensure_ascii=False)] if shown else []
    return "\n".join(lines + ([f"(also: {', '.join(rest)}; f shows all)"] if rest else []))


def show(transcript, out) -> None:
    """The trial in short: what the user said, what each tool decided, and every answer whole."""
    turns = conversation(transcript)
    for turn in turns:
        where = f" (turn {turn['turn']} of {len(turns)})" if len(turns) > 1 else ""
        out(f"\nUSER{where}: {turn['user']}")
        for step in turn["steps"]:
            if "said" in step:
                out("ASSISTANT (while working): " + step["said"])
                continue
            args = json.dumps(step["arguments"], ensure_ascii=False)
            out(f"TOOL {step['tool']} {args}{' [error]' if step['is_error'] else ''}:\n{_short(step['result'] or '')}")
        out("ANSWER:\n" + (turn["answer"] or "(empty)"))


def _ask(input_fn, question: str, transcript, out) -> str:
    while True:
        reply = input_fn(f"{question}\n(y yes / n no / s skip / f show it whole / q stop): ").strip().lower()
        if reply == "f":
            L._show(transcript, out)
        elif reply in ("y", "n", "s", "q"):
            return str(reply)


def _done(labels_path, rubrics_path) -> set:
    current, hashes = rubric_hash(rubrics_path), item_hashes(rubrics_path)
    return {L._label_key(r) for r in L.read_labels(labels_path) if L._current(r, current, hashes)}


def sitting(
    item: str, count: int, runs, labels_path=L.LABELS_PATH, rubrics_path=RUBRICS_PATH, input_fn=input, out=print
) -> int:
    """Ask a person for up to `count` labels on `item`; returns how many were written. Each is stored at once."""
    picked = pick(runs, item, count, _done(labels_path, rubrics_path))
    rubric = load_rubrics(rubrics_path)[item]
    if not picked:
        out(f"{item}: no trial left to label.")
        return 0
    out(f"{item}: {len(picked)} trials to label. Each answer is saved at once; q stops, and the next time goes on.")
    out(f"\nyes when: {rubric.get('yes_when', '')}\n\nno when: {rubric.get('no_when', '')}")
    written = 0
    for number, (run, row, check, why) in enumerate(picked, 1):
        transcript = L._read_transcript(run, row, out)
        if transcript is None:
            continue
        out(f"\n{'=' * 72}\n{number} of {len(picked)}")
        show(transcript, out)
        out("-" * 72)
        reply = _ask(input_fn, rubric["question"], transcript, out)
        if reply == "q":
            break
        if reply == "s":
            continue
        rubric_run = rubric_of(L.read_config(run))
        record = L.make_record(run, row, check, transcript, reply == "y", rubric_run, rubrics_path, pick=why)
        with open(labels_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
        written += 1
    return written


def next_item(runs, labels_path=L.LABELS_PATH, rubrics_path=RUBRICS_PATH) -> str | None:
    """The first item, in `todo`'s order, whose gate is not passed and that still has a trial to pick."""
    result = L.stats(labels_path, rubrics_path)
    done = _done(labels_path, rubrics_path)
    for item in L.todo_order(result["per_item"]):
        if not result["per_item"][item]["calibrated"] and pick(runs, item, 1, done):
            return str(item)
    return None


def main(item, count, runs) -> int:
    if item is not None and item not in load_rubrics():
        print(f"no rubric item {item!r}")
        return 2
    if count < 1:
        print("--count must be 1 or more")
        return 2
    item = item or next_item(runs)
    if item is None:
        print("no trial left to label in these runs")
        return 0
    n = sitting(item, count, runs)
    print(f"{n} label(s) written to {L.LABELS_PATH}. Then: scripts/evals.sh label stats")
    return 0
