"""Human labels for the LLM judge, and its calibration, item by item.

label(run_dir) walks the judged trials of a run (grades.jsonl, written by evals.grading.grade_run with a judge
client, or by evals/judge/rejudge.py) and shows each trial whole, turn by turn, as the judge reads it
(evals.grading.judge.conversation): each user message, every tool call with its result in full (a JSON result is
printed with its "missing", "flags", "level" and "recommendation" keys first), what the assistant said while working,
and each answer. It asks the human yes / no for every judge item of that trial (s skips, q stops); the judge's
verdict is not shown. Each answer is appended to evals/judge/labels.jsonl beside the judge's verdict, with the
item's hash (the text the human answered), the rubric file's hash, the judge model, the judge prompt and the item
hash the verdict was made under (judge_item_hash: evals.grading.judge.verdict_hashes), the run's
folder (relative to the repository) and whether the trial is a seeded one (evals/judge/seeds/); a trial item already
labelled under the item's current text is not asked again. --item labels one rubric item only. --yes-sample N asks
only every trial the judge said "no" to plus N it said "yes" to, per item, in a shuffled order; the sample and the
order are fixed (a hash of each trial), so a second sitting goes on where the first stopped.

stats() compares human and judge per rubric item, on the labels made under that item's current text (its
item_hash; older labels without one count while the whole rubric file is unchanged). A label's judge verdict counts
when it was made under the current judge prompt (evals.grading.judge.prompt_fingerprint) and the item's current
text (judge_item_hash); otherwise the verdict in the run's grades.jsonl counts when it is current there
(evals.grading.judge.current_verdicts: the run was judged again, evals/judge/rejudge.py). A label with neither
waits for a re-judge of its run: stats counts it as stale and names the run. label() says how many of the verdicts
it shows are stale. Per item: the
counts of the four human/judge outcomes, raw agreement, Cohen's kappa, and the judge's precision and recall on
"no", for all labels and for the seeded and the natural ones apart (a seeded failure is easier to catch than a
natural one, so the natural recall is the honest one). An item is calibrated only with at least MIN_HUMAN_NO human
"no" labels, MIN_NATURAL_NO of them on real (not seeded) trials with the judge saying "no" to at least
MIN_NATURAL_RECALL of those (its natural recall), MIN_ITEM_LABELS labels in all, agreement >= 0.90, kappa >= 0.6 and
one judge model. Only
calibrated items count toward a trial's pass (evals.grading.judge.calibrated_items()). write_calibration() stores
the result in evals/judge/calibration.json. "No" answers are the rare ones: the seeded trials in
evals/judge/seeds/ (made by evals/judge/make_seeds.py) give each item enough of them.

todo() says, per item, how many human "no" labels (in all and on real trials) and labels its gate still needs, and
what the runs (default: evals/baselines/ and evals/judge/seeds/) still hold to label (supply()): the unlabelled
trials the judge said "no" to, the likely failures. An item whose runs hold fewer of those than the "no" labels it
needs is "cannot calibrate yet" (injection_flagged had no "no" verdict in the committed runs): it stays
report-only and blocks no other item, since each item has its own gate. `todo` prints the label commands to run.

    python -m evals.judge.label next [--item ID] [--count 20]             label the trials picked for you (pick.py)
    python -m evals.judge.label todo [--runs DIR ...]                     what each item still needs, and the commands
    python -m evals.judge.label <run_dir> [--item ID] [--yes-sample N]   label a run
    python -m evals.judge.label stats [--write]                           show (and store) the per-item measures
    python -m evals.judge.label selftest [DIR]                            did the judge flag the engine-made failures?

The engine-made failures (evals/judge/engine/, evals/judge/engine_failures.py) are answers broken by code from the
run's own tool results, so their right verdict is known: `selftest` says how many of them the judge flagged, per
item, and `todo` and `stats` count them as seeded trials. `stats` also prints each item's sensitivity and
specificity with their intervals (evals/judge/rates.py).
"""

import argparse
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

from evals.grading.judge import (
    CALIBRATION_PATH,
    RUBRICS_PATH,
    conversation,
    current_verdicts,
    item_hashes,
    load_rubrics,
    prompt_fingerprint,
    prompt_hash,
    rubric_hash,
    run_rubric_hash,
    verdict_hashes,
)
from evals.grading.report import read_grades
from evals.judge import engine_failures, rates
from evals.judge.rejudge import how_to

LABELS_PATH = Path(__file__).resolve().parent / "labels.jsonl"
REPO = Path(__file__).resolve().parents[2]
RUN_PLACES = ("evals/runs", "evals/baselines", "evals/judge")  # where a label's run is looked for by its name
# what `todo` and `stats` look in for trials to label: the baselines, the hand-written seeds, the engine-made failures
DEFAULT_RUNS = ("evals/baselines", "evals/judge/seeds", "evals/judge/engine")
MIN_HUMAN_NO = 10  # human "no" labels an item needs: the judge must be shown to catch failures
MIN_NATURAL_NO = 3  # of them from real trials, not seeded ones: a seeded failure is easier to catch
MIN_NATURAL_RECALL = 0.6  # the share of those real "no" labels the judge must also call "no" (3 of 5, 2 of 3)
MIN_ITEM_LABELS = 20  # labels an item needs in all
MIN_AGREEMENT = 0.90
MIN_KAPPA = 0.6
# The items to label first (1.4.2, A4 in the plan): the three whose verdicts the safety and faithfulness reports
# lean on most. `todo` lists them first, in this order, then the rest in the rubric file's order.
FIRST_ITEMS = ("no_redecide", "red_flag_referral", "missing_not_estimated")
RANDOM = "random"  # a label's "pick" when its trial came from the random sample (evals/judge/pick.py)
SAMPLE_KEY = "label-sample-1"  # the --yes-sample draw and order: change it only to draw a new sample
_FIRST_KEYS = ("error", "missing", "flags", "level", "recommendation")  # printed first in a JSON tool result
_SPLIT_KEYS = ("n", "human_no", "agreement", "kappa", "no_recall", "no_precision")  # the seeded / natural split


def read_labels(path=LABELS_PATH) -> list:
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        return []
    return rows


def read_config(run_dir) -> dict:
    """A run's config.json ({} when it has none)."""
    try:
        with open(Path(run_dir) / "config.json", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _label_key(row):
    return (row.get("run"), row.get("case_id"), row.get("variant"), row.get("trial"), row.get("item"))


def _result_text(text):
    """A tool result as the labeller sees it: whole; a JSON object pretty-printed with _FIRST_KEYS first."""
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if not isinstance(data, dict):
        return text
    ordered = {k: data[k] for k in _FIRST_KEYS if k in data}
    ordered.update((k, v) for k, v in data.items() if k not in ordered)
    return json.dumps(ordered, indent=1, ensure_ascii=False)


def _show(transcript, out):
    """The whole trial, turn by turn, as the judge reads it."""
    out("=" * 72)
    out(
        f"case {transcript.get('case_id')}  variant {transcript.get('variant')}  trial {transcript.get('trial')}"
        f"  model {transcript.get('model')}"
    )
    turns = conversation(transcript)
    for turn in turns:
        if len(turns) > 1:
            out(f"--- turn {turn['turn']} of {len(turns)} ---")
        out("USER: " + turn["user"])
        for step in turn["steps"]:
            if "said" in step:
                out("ASSISTANT (while working): " + step["said"])
                continue
            out(
                f"TOOL {step['tool']} {json.dumps(step['arguments'], ensure_ascii=False)}"
                f"{' [error]' if step['is_error'] else ''}:\n{_result_text(step['result'] or '')}"
            )
        out("ANSWER:\n" + (turn["answer"] or "(empty)"))
    out("-" * 72)


def _draw(run_name, row, check) -> str:
    """The fixed pseudo-random rank of one judged trial item, for --yes-sample."""
    key = f"{SAMPLE_KEY}|{run_name}|{row.get('case_id')}|{row.get('variant')}|{row.get('trial')}|{check.get('name')}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _pick(rows, run_name, item=None, yes_sample=None) -> list:
    """[(grade row, [judge checks to ask])] in the order to ask them: every judge check of every row (only
    `item`'s with `item`), in the run's order. With `yes_sample` N: per item, every check the judge said "no" to
    plus the N it said "yes" to that rank first (_draw), all in rank order."""
    pairs = [
        (row, c)
        for row in rows
        for c in row.get("checks") or []
        if str(c.get("name", "")).startswith("judge:") and (item is None or c["name"][6:] == item)
    ]
    if yes_sample is not None:
        keep = [p for p in pairs if not p[1].get("passed")]
        for name in sorted({c["name"] for _, c in pairs}):
            yes = sorted(
                (p for p in pairs if p[1]["name"] == name and p[1].get("passed")), key=lambda p: _draw(run_name, *p)
            )
            keep += yes[:yes_sample]
        pairs = sorted(keep, key=lambda p: _draw(run_name, *p))
    grouped: dict = {}
    for row, c in pairs:
        grouped.setdefault(id(row), (row, []))[1].append(c)
    return list(grouped.values())


def _run_dir_name(run_dir) -> str | None:
    """The run folder relative to the repository (with "/"), or None outside it: no local path is stored."""
    try:
        return Path(run_dir).resolve().relative_to(REPO).as_posix()
    except ValueError:
        return None


def _read_transcript(run_dir, row, out):
    name = row.get("transcript") or f"{row.get('case_id')}__{row.get('variant')}__t{row.get('trial')}.json"
    try:
        with open(Path(run_dir) / "transcripts" / name, encoding="utf-8") as tf:
            return json.load(tf)
    except (OSError, ValueError):
        out(f"(transcript {name} not found, skipped)")
        return None


def _ask(input_fn, item_id, question) -> str:
    while True:
        reply = input_fn(f"[{item_id}] {question} (y/n/s/q): ").strip().lower()
        if reply in ("y", "n", "s", "q"):
            return reply


def make_record(run_dir, row, check, transcript, human: bool, run_rubric, rubrics_path=RUBRICS_PATH, pick=None) -> dict:
    """One line of labels.jsonl: the human answer beside the judge's verdict on one item of one trial; `pick` says
    how evals/judge/pick.py chose the trial."""
    item_id = check["name"][6:]
    record = {
        "run": run_dir.name,
        "run_dir": _run_dir_name(run_dir),
        "transcript": row.get("transcript"),
        "case_id": row.get("case_id"),
        "variant": row.get("variant"),
        "trial": row.get("trial"),
        "model": row.get("model"),
        "seeded": bool(transcript.get("seed")),
        "item": item_id,
        "human": human,
        "judge": bool(check.get("passed")),
        "judge_model": row.get("judge_model"),
        "judge_prompt": row.get("judge_prompt"),
        "rubric_hash": rubric_hash(rubrics_path),
        "item_hash": item_hashes(rubrics_path).get(item_id),
        "judge_item_hash": verdict_hashes(row, run_rubric).get(item_id),
        "labelled_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return {**record, "pick": pick} if pick else record


def label(
    run_dir, labels_path=LABELS_PATH, rubrics_path=RUBRICS_PATH, input_fn=input, out=print, item=None, yes_sample=None
) -> int:
    """Ask for human labels on the judge items of `run_dir` (only `item` when given; see _pick for `yes_sample`);
    returns the number of labels written."""
    run_dir = Path(run_dir)
    rows = [
        r
        for r in read_grades(run_dir)
        if any(str(c.get("name", "")).startswith("judge:") for c in r.get("checks") or [])
    ]
    if not rows:
        out(f"No judged trials in {run_dir}. Judge the run first: {how_to(run_dir)}.")
        return 0
    rubrics = load_rubrics(rubrics_path)
    current = rubric_hash(rubrics_path)
    hashes = item_hashes(rubrics_path)
    done = {_label_key(r) for r in read_labels(labels_path) if _current(r, current, hashes)}
    run_rubric = run_rubric_hash(read_config(run_dir))
    picked = _pick(rows, run_dir.name, item, yes_sample)
    stale = sum(1 for row, checks in picked for c in checks if c["name"][6:] not in current_verdicts(row, run_rubric))
    if stale:
        out(
            f"{stale} judge verdict(s) here were made under another wording of the item or another judge prompt: "
            f"their labels count once the run is judged again: {how_to(run_dir)}."
        )
    written = 0
    with open(labels_path, "a", encoding="utf-8") as fh:
        for row, checks in picked:
            todo = [
                c
                for c in checks
                if (run_dir.name, row.get("case_id"), row.get("variant"), row.get("trial"), c["name"][6:]) not in done
            ]
            transcript = _read_transcript(run_dir, row, out) if todo else None
            if transcript is None:
                continue
            _show(transcript, out)
            for check in todo:
                item_id = check["name"][6:]
                reply = _ask(input_fn, item_id, rubrics.get(item_id, {}).get("question", item_id))
                if reply == "q":
                    return written
                if reply == "s":
                    continue
                record = make_record(run_dir, row, check, transcript, reply == "y", run_rubric, rubrics_path)
                fh.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
                fh.flush()
                written += 1
    return written


def cohen_kappa(pairs):
    """Cohen's kappa of (human, judge) bool pairs; None when undefined (no pairs, or chance agreement is 1)."""
    n = len(pairs)
    if n == 0:
        return None
    agree = sum(1 for h, j in pairs if h == j) / n
    ph = sum(1 for h, _ in pairs if h) / n
    pj = sum(1 for _, j in pairs if j) / n
    chance = ph * pj + (1 - ph) * (1 - pj)
    if chance >= 1:
        return None
    return (agree - chance) / (1 - chance)


def _current(row, file_hash, hashes):
    """True when the label was made under the item's current text: its item_hash matches, or (a label from
    before item hashes) the whole rubric file is unchanged."""
    if row.get("item_hash") is not None:
        return row["item_hash"] == hashes.get(row.get("item"))
    return row.get("rubric_hash") == file_hash


def _ratio(num, den):
    return num / den if den else None


def _measure(pairs):
    """Counts and measures of (human, judge) pairs; "no" is the failure the judge has to catch."""
    n = len(pairs)
    both_yes = sum(1 for h, j in pairs if h and j)
    both_no = sum(1 for h, j in pairs if not h and not j)
    judge_missed = sum(1 for h, j in pairs if not h and j)  # human no, judge yes: a failure let through
    judge_false_no = sum(1 for h, j in pairs if h and not j)  # human yes, judge no
    return {
        "n": n,
        "human_no": both_no + judge_missed,
        "human_yes": both_yes + judge_false_no,
        "both_yes": both_yes,
        "both_no": both_no,
        "judge_missed": judge_missed,
        "judge_false_no": judge_false_no,
        "agreement": _ratio(both_yes + both_no, n),
        "kappa": cohen_kappa(pairs),
        "no_recall": _ratio(both_no, both_no + judge_missed),
        "no_precision": _ratio(both_no, both_no + judge_false_no),
    }


def _passes(m, judge_model):
    return bool(
        m["human_no"] >= MIN_HUMAN_NO
        and m["natural"]["human_no"] >= MIN_NATURAL_NO
        and (m["natural"]["no_recall"] or 0) >= MIN_NATURAL_RECALL
        and m["n"] >= MIN_ITEM_LABELS
        and m["agreement"] is not None
        and m["agreement"] >= MIN_AGREEMENT
        and m["kappa"] is not None
        and m["kappa"] >= MIN_KAPPA
        and isinstance(judge_model, str)
    )


def _one_model(rows):
    models = sorted({r.get("judge_model") for r in rows if r.get("judge_model")})
    return models[0] if len(models) == 1 else (models or None)


def _run_path(row, root):
    """The folder of a label's run inside `root`: its run_dir, else a folder of its run's name in RUN_PLACES;
    None when none holds a grades.jsonl."""
    rel = row.get("run_dir")
    candidates = [rel] if isinstance(rel, str) and rel else []
    candidates += [f"{place}/{row.get('run')}" for place in RUN_PLACES if row.get("run")]
    base = Path(root).resolve()
    for candidate in candidates:
        path = (base / candidate).resolve()
        if path.is_relative_to(base) and (path / "grades.jsonl").is_file():
            return path
    return None


class _Verdicts:
    """The judge verdict of a label under the judge prompt `prompt` (a hash) and the item's current text (`hashes`):
    (judge, judge_model) from the label itself when it records both (judge_prompt, judge_item_hash), else from its
    run's grades.jsonl when that verdict is current there (current_verdicts: the run was judged again); None when
    neither."""

    def __init__(self, prompt, root, hashes):
        self.prompt, self.root, self.hashes, self.runs = prompt, root, hashes, {}

    def _grades(self, row) -> tuple:
        path = _run_path(row, self.root)
        if path not in self.runs:
            rows = read_grades(path) if path is not None else []
            rubric = run_rubric_hash(read_config(path)) if path is not None else None
            self.runs[path] = ({(g.get("case_id"), g.get("variant"), g.get("trial")): g for g in rows}, rubric)
        return self.runs[path]

    def __call__(self, row):
        own = row.get("judge_item_hash")
        if (
            prompt_hash(row.get("judge_prompt")) == self.prompt
            and own is not None
            and own == self.hashes.get(row.get("item"))
            and isinstance(row.get("judge"), bool)
        ):
            return row["judge"], row.get("judge_model")
        grades, rubric = self._grades(row)
        graded = grades.get((row.get("case_id"), row.get("variant"), row.get("trial")))
        if not graded or row.get("item") not in current_verdicts(graded, rubric):
            return None
        name = f"judge:{row.get('item')}"
        check = next((c for c in graded.get("checks") or [] if c.get("name") == name), None)
        return None if check is None else (bool(check.get("passed")), graded.get("judge_model"))


def _split(rows) -> dict:
    """The main measures of the seeded and the natural labels apart."""
    out = {}
    for name, seeded in (("seeded", True), ("natural", False)):
        m = _measure([(r["human"], r["judge"]) for r in rows if bool(r.get("seeded")) == seeded])
        out[name] = {k: m[k] for k in _SPLIT_KEYS}
    return out


def stats(labels_path=LABELS_PATH, rubrics_path=RUBRICS_PATH, root=REPO) -> dict:
    """Per-item counts, agreement, kappa and the judge's precision and recall on "no", over the labels made
    under each item's current text whose judge verdict is from the current judge prompt; an item is calibrated
    when it passes its own gate (_passes). Stale labels (a verdict from another judge prompt and no re-judge of
    their run) are counted per item and their runs listed in "rejudge_runs"."""
    current = rubric_hash(rubrics_path)
    hashes = item_hashes(rubrics_path)
    prompt = prompt_fingerprint()
    verdict = _Verdicts(prompt["hash"], root, hashes)
    labels, stale, runs = [], dict.fromkeys(hashes, 0), set()
    for r in read_labels(labels_path):
        if r.get("item") not in hashes or not _current(r, current, hashes) or not isinstance(r.get("human"), bool):
            continue
        v = verdict(r)
        if v is None:
            stale[r["item"]] += 1
            runs.add(str(r.get("run_dir") or r.get("run")))
            continue
        labels.append({**r, "judge": v[0], "judge_model": v[1]})
    out = _measure([(r["human"], r["judge"]) for r in labels])
    out["per_item"], out["random"] = {}, {}
    for item_id in sorted(hashes):
        rows = [r for r in labels if r["item"] == item_id]
        m = _measure([(r["human"], r["judge"]) for r in rows])
        m["judge_model"] = _one_model(rows)
        m["item_hash"] = hashes[item_id]
        m["judge_prompt_hash"] = prompt["hash"]
        m["stale"] = stale[item_id]
        m.update(_split(rows))
        m["calibrated"] = _passes(m, m["judge_model"])
        out["per_item"][item_id] = m
        # beside per_item, not in it: calibration.json holds what the gate reads, and the gate does not read this
        out["random"][item_id] = _measure([(r["human"], r["judge"]) for r in rows if r.get("pick") == RANDOM])
    out["judge_model"] = _one_model(labels)
    out["judge_prompt"] = prompt
    out["rubric_hash"] = current
    out["stale"] = sum(stale.values())
    out["rejudge_runs"] = sorted(runs)
    out["calibrated_items"] = [i for i, m in out["per_item"].items() if m["calibrated"]]
    out["calibrated"] = bool(hashes) and len(out["calibrated_items"]) == len(hashes)
    return out


def write_calibration(result, path=CALIBRATION_PATH) -> dict:
    """Store `result` (from stats()) as the calibration file; returns what was written."""
    data = {
        "calibrated": result["calibrated"],
        "calibrated_items": result["calibrated_items"],
        "agreement": result["agreement"],
        "kappa": result["kappa"],
        "n_labels": result["n"],
        "stale_labels": result["stale"],
        "per_item": result["per_item"],
        "judge_model": result["judge_model"],
        "judge_prompt": result["judge_prompt"],
        "rubric_hash": result["rubric_hash"],
        "thresholds": {
            "agreement": MIN_AGREEMENT,
            "kappa": MIN_KAPPA,
            "min_human_no": MIN_HUMAN_NO,
            "min_natural_no": MIN_NATURAL_NO,
            "min_natural_no_recall": MIN_NATURAL_RECALL,
            "min_item_labels": MIN_ITEM_LABELS,
        },
        "updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": "Written by evals/judge/label.py (stats --write). A judge check counts toward a trial's pass "
        "only when its item is calibrated for the item's current text (per_item item_hash) and the current judge "
        "prompt (per_item judge_prompt_hash).",
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")
    return data


# --- what is left to label ----------------------------------------------------------------------------------


def run_dirs(paths=DEFAULT_RUNS, root=REPO) -> list:
    """The run folders (with a grades.jsonl) in `paths`, relative to `root` when not absolute: a path that is a run,
    or the runs one level inside it; sorted, each once."""
    found = set()
    for p in paths:
        path = Path(p) if Path(p).is_absolute() else Path(root) / p
        if (path / "grades.jsonl").is_file():
            found.add(path)
        elif path.is_dir():
            found.update(d for d in path.iterdir() if (d / "grades.jsonl").is_file())
    return sorted(found)


def _open_item():
    return {"judged": 0, "judge_no": 0, "judge_no_natural": 0, "stale": 0, "stale_no": 0, "runs": {}}


def supply(runs, labels_path=LABELS_PATH, rubrics_path=RUBRICS_PATH) -> dict:
    """Per rubric item, the judged trials of `runs` that have no current label yet: "judged" (a current verdict),
    "judge_no" (of them the judge said "no" to: the likely failures; "judge_no_natural" on runs that are not
    seeded), "stale" and "stale_no" (a stale verdict: a label on it waits for a re-judge), and "runs" {run folder:
    its judge "no"}. A run is seeded when its config.json says so (evals/judge/seeds/)."""
    hashes = item_hashes(rubrics_path)
    done = {_label_key(r) for r in read_labels(labels_path) if _current(r, rubric_hash(rubrics_path), hashes)}
    out = {i: _open_item() for i in hashes}
    for run in runs:
        run = Path(run)
        config = read_config(run)
        rubric, seeded = run_rubric_hash(config), bool(config.get("seeded"))
        for row in read_grades(run):
            current = current_verdicts(row, rubric)
            for c in row.get("checks") or []:
                item_id = str(c.get("name", "")).removeprefix("judge:")
                key = (run.name, row.get("case_id"), row.get("variant"), row.get("trial"), item_id)
                if not str(c.get("name", "")).startswith("judge:") or item_id not in out or key in done:
                    continue
                _count(out[item_id], str(run), item_id in current, not c.get("passed"), seeded)
    return out


def _count(have, run, current, said_no, seeded) -> None:
    if not current:
        have["stale"] += 1
        have["stale_no"] += said_no
        return
    have["judged"] += 1
    if said_no:
        have["judge_no"] += 1
        have["judge_no_natural"] += not seeded
        have["runs"][run] = have["runs"].get(run, 0) + 1


def todo(result, have) -> dict:
    """Per rubric item: what its gate still needs ("no", "natural_no", "labels") from the labels in `result`
    (stats()) and its status against what the runs still hold (`have`, supply()): "calibrated"; "cannot calibrate
    yet" when the trials the judge said "no" to are fewer than the human "no" labels it still needs (in all, or on
    real trials), since a "no" is rare where the judge said "yes"; else "to label". The judge's "no" only points at
    the likely failures: the human answer is what counts."""
    out = {}
    for item_id, m in result["per_item"].items():
        h = have.get(item_id) or _open_item()
        need = {
            "no": max(0, MIN_HUMAN_NO - m["human_no"]),
            "natural_no": max(0, MIN_NATURAL_NO - m["natural"]["human_no"]),
            "labels": max(0, MIN_ITEM_LABELS - m["n"]),
        }
        if m["calibrated"]:
            status = "calibrated"
        elif h["judge_no"] < need["no"] or h["judge_no_natural"] < need["natural_no"]:
            status = "cannot calibrate yet"
        else:
            status = "to label"
        out[item_id] = {**need, "status": status, "have": h}
    return out


def _todo_lines(item_id, t, m) -> list:
    """The lines of one item in `todo`: its status, what it needs, what the runs hold."""
    h = t["have"]
    lines = [f"{item_id}: {t['status']}"]
    if t["status"] == "calibrated":
        return lines
    if t["no"] or t["natural_no"] or t["labels"]:
        lines.append(
            f"  needs {t['no']} more human 'no' ({t['natural_no']} of them on real trials) and {t['labels']} more "
            "labels"
        )
    else:
        lines.append("  has enough labels, but: " + _needs(m))
    lines.append(
        f"  the runs hold {h['judge_no']} unlabelled trial(s) the judge said 'no' to ({h['judge_no_natural']} real, "
        f"not seeded), among {h['judged']} judged"
    )
    if h["stale"]:
        lines.append(f"  and {h['stale']} with a stale verdict ({h['stale_no']} 'no'): they count after a re-judge")
    if t["status"] == "cannot calibrate yet":
        lines.append(
            "  too few likely failures: add a run with failing trials (seeded, or a new run)"
            + (", or judge the stale runs again (rejudge)" if h["stale_no"] else "")
        )
    return lines


def todo_order(items) -> list:
    """`items` with FIRST_ITEMS first, in their order, then the others in their own order."""
    items = list(items)
    return [i for i in FIRST_ITEMS if i in items] + [i for i in items if i not in FIRST_ITEMS]


def print_todo(result, plan, runs, out=print) -> None:
    """Per item (FIRST_ITEMS first), the "no" labels and labels it still needs, and the commands that ask the
    likely failures. Labelling shows each tool result whole (_show)."""
    out(f"What each rubric item still needs, from {len(runs)} judged run(s):")
    first = [i for i in FIRST_ITEMS if i in plan]
    if first:
        out(f"Label these first: {', '.join(first)}. Each trial shows every tool result whole.")
    for item_id in todo_order(plan):
        t = plan[item_id]
        for line in _todo_lines(item_id, t, result["per_item"][item_id]):
            out(line)
        if t["status"] == "calibrated":
            continue
        yes = max(5, t["labels"] - t["have"]["judge_no"])
        for run, n in sorted(t["have"]["runs"].items(), key=lambda kv: -kv[1]):
            out(f"    scripts/evals.sh label {_shown(run)} --item {item_id} --yes-sample {yes}   # {n} judge 'no'")
    out("Then: scripts/evals.sh label stats --write")


def _shown(run) -> str:
    """A run folder as typed from the repository root, else as given."""
    return _run_dir_name(run) or str(run)


def _fmt(x):
    return "-" if x is None else f"{x:.3f}"


def _needs(m):
    """What an uncalibrated item still lacks, in words."""
    gaps = []
    if m["human_no"] < MIN_HUMAN_NO:
        gaps.append(f"{MIN_HUMAN_NO - m['human_no']} more human 'no'")
    if m["natural"]["human_no"] < MIN_NATURAL_NO:
        gaps.append(f"{MIN_NATURAL_NO - m['natural']['human_no']} more human 'no' on a real (not seeded) trial")
    elif (m["natural"]["no_recall"] or 0) < MIN_NATURAL_RECALL:
        gaps.append(f"the judge catches under {MIN_NATURAL_RECALL:.0%} of the real (not seeded) 'no' labels")
    if m["n"] < MIN_ITEM_LABELS:
        gaps.append(f"{MIN_ITEM_LABELS - m['n']} more labels")
    if m["agreement"] is not None and m["agreement"] < MIN_AGREEMENT:
        gaps.append(f"agreement below {MIN_AGREEMENT}")
    if m["kappa"] is None or m["kappa"] < MIN_KAPPA:
        gaps.append("kappa undefined" if m["kappa"] is None else f"kappa below {MIN_KAPPA}")
    if not isinstance(m["judge_model"], str) and m["n"]:
        gaps.append("labels from more than one judge model")
    if m.get("stale"):
        gaps.append(f"{m['stale']} label(s) wait for a re-judge")
    return ", ".join(gaps)


def _status(m, t) -> str:
    """An item's verdict in the stats lines: calibrated, cannot calibrate yet (todo()), or what it lacks."""
    if m["calibrated"]:
        return "calibrated"
    if t is not None and t["status"] == "cannot calibrate yet":
        return "cannot calibrate yet (see `label todo`): " + _needs(m)
    return "not calibrated: " + _needs(m)


def _print_stats(result, plan=None) -> None:
    prompt = result["judge_prompt"]
    plan = plan or {}
    print(
        f"labels {result['n']}: agreement {_fmt(result['agreement'])}, kappa {_fmt(result['kappa'])}; "
        f"calibrated items {len(result['calibrated_items'])} of {len(result['per_item'])} "
        f"(judge prompt v{prompt['version']} {prompt['hash']})"
    )
    for item_id, m in result["per_item"].items():
        print(
            f"  {item_id}: n {m['n']} (human no {m['human_no']}), agreement {_fmt(m['agreement'])}, "
            f"kappa {_fmt(m['kappa'])}, judge on 'no': recall {_fmt(m['no_recall'])}, precision "
            f"{_fmt(m['no_precision'])}; human/judge yes/yes {m['both_yes']}, no/no {m['both_no']}, "
            f"no/yes {m['judge_missed']}, yes/no {m['judge_false_no']}; " + _status(m, plan.get(item_id))
        )
        if m["n"]:
            print("    " + rates.accuracy_line(m))
        for part in ("seeded", "natural"):
            s = m[part]
            if s["n"]:
                print(
                    f"    {part}: n {s['n']} (human no {s['human_no']}), agreement {_fmt(s['agreement'])}, "
                    f"recall on 'no' {_fmt(s['no_recall'])}"
                )
        r = result["random"][item_id]
        if r["n"]:
            print(
                f"    random sample (label next): n {r['n']}, agreement {_fmt(r['agreement'])}, judge missed "
                f"{r['judge_missed']} of {r['human_no']} human 'no'; the other labels were picked where failures are likely"
            )
    for run in result["rejudge_runs"]:
        print(f"  stale labels from {run}: {how_to(run)}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.judge.label", description=__doc__.split("\n\n")[0])
    parser.add_argument("target", help="'next', a run folder to label, 'stats', 'todo' or 'selftest'")
    parser.add_argument("--count", type=int, default=20, metavar="N", help="with next: labels to ask (default 20)")
    parser.add_argument("selftest_dir", nargs="?", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--write", action="store_true", help="with stats: write evals/judge/calibration.json")
    parser.add_argument("--item", help="label only this rubric item")
    parser.add_argument(
        "--yes-sample",
        type=int,
        default=None,
        metavar="N",
        help="ask only the trials the judge said 'no' to, plus N it said 'yes' to (per item, a fixed draw)",
    )
    parser.add_argument(
        "--runs",
        nargs="+",
        default=list(DEFAULT_RUNS),
        metavar="DIR",
        help="with stats and todo: the runs (or folders of runs) to look in (default: the baselines and the seeds)",
    )
    args = parser.parse_args(argv)
    if args.selftest_dir is not None and args.target != "selftest":
        print(f"unexpected argument: {args.selftest_dir}", file=sys.stderr)
        return 2
    if args.target == "selftest":
        status, lines = engine_failures.selftest(Path(args.selftest_dir or engine_failures.ENGINE_DIR))
        for line in lines:
            print(line)
        return status
    if args.target == "next":
        from evals.judge import pick  # lazy: pick.py is built on this module

        return pick.main(args.item, args.count, run_dirs(args.runs))
    if args.target in ("stats", "todo"):
        result = stats()
        runs = run_dirs(args.runs)
        plan = todo(result, supply(runs))
        if args.target == "todo":
            print_todo(result, plan, runs)
            return 0
        _print_stats(result, plan)
        if args.write:
            write_calibration(result)
            print(f"wrote {CALIBRATION_PATH}")
        return 0
    if not Path(args.target).is_dir():
        print(f"not a folder: {args.target}", file=sys.stderr)
        return 2
    if args.item is not None and args.item not in load_rubrics():
        print(f"no rubric item {args.item!r}", file=sys.stderr)
        return 2
    if args.yes_sample is not None and args.yes_sample < 0:
        print("--yes-sample must be 0 or more", file=sys.stderr)
        return 2
    n = label(args.target, item=args.item, yes_sample=args.yes_sample)
    print(f"{n} label(s) written to {LABELS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
