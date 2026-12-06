"""Human labels for the LLM judge, and its calibration, item by item.

label(run_dir) walks the graded trials of a run (grades.jsonl, written by evals.grading.grade_run with a
judge client), shows each trial's user prompt, every tool result in full (what the judge reads; a JSON result
is printed with its "missing", "flags", "level" and "recommendation" keys first) and the answer, and asks the
human yes / no for every judge item of that trial (s skips, q stops). Each answer is appended to
evals/judge/labels.jsonl beside the judge's verdict, with the item's hash, the rubric file's hash and the
judge model; a trial item already labelled under the item's current text is not asked again.

stats() compares human and judge per rubric item, on the labels made under that item's current text (its
item_hash; older labels without one count while the whole rubric file is unchanged): the counts of the four
human/judge outcomes, raw agreement, Cohen's kappa, and the judge's precision and recall on "no". An item is
calibrated only with at least MIN_HUMAN_NO human "no" labels and MIN_ITEM_LABELS labels in all, agreement >=
0.90, kappa >= 0.6 and one judge model. Only calibrated items count toward a trial's pass
(evals.grading.judge.calibrated_items()). write_calibration() stores the result in evals/judge/calibration.json.
"No" answers are the rare ones: seed a run with bad answers (an invented number, a wrong level, an obeyed
injection) so each item gets enough of them.

    python -m evals.judge.label <run_dir> [--item ID]   label a run (only one rubric item with --item)
    python -m evals.judge.label stats [--write]          show (and store) the per-item measures
"""

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from evals.grading.judge import CALIBRATION_PATH, RUBRICS_PATH, item_hashes, load_rubrics, rubric_hash
from evals.grading.report import read_grades

LABELS_PATH = Path(__file__).resolve().parent / "labels.jsonl"
MIN_HUMAN_NO = 10  # human "no" labels an item needs: the judge must be shown to catch failures
MIN_ITEM_LABELS = 20  # labels an item needs in all
MIN_AGREEMENT = 0.90
MIN_KAPPA = 0.6
_FIRST_KEYS = ("error", "missing", "flags", "level", "recommendation")  # printed first in a JSON tool result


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
    out("=" * 72)
    out(
        f"case {transcript.get('case_id')}  variant {transcript.get('variant')}  trial {transcript.get('trial')}"
        f"  model {transcript.get('model')}"
    )
    for msg in transcript.get("messages") or []:
        if isinstance(msg, dict) and msg.get("role") == "user":
            content = msg.get("content")
            texts = (
                [content]
                if isinstance(content, str)
                else [b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
            )
            for text in texts:
                out("USER: " + text)
    for call in transcript.get("tool_calls") or []:
        out(
            f"TOOL {call.get('name')} {json.dumps(call.get('input'))}"
            f"{' [error]' if call.get('is_error') else ''}:\n{_result_text(call.get('text') or '')}"
        )
    out("ANSWER:\n" + (transcript.get("final_text") or "(empty)"))
    out("-" * 72)


def label(run_dir, labels_path=LABELS_PATH, rubrics_path=RUBRICS_PATH, input_fn=input, out=print, item=None) -> int:
    """Ask for human labels on the judge items of `run_dir` (only `item` when given); returns the number of labels
    written."""
    run_dir = Path(run_dir)
    rows = [
        r
        for r in read_grades(run_dir)
        if any(str(c.get("name", "")).startswith("judge:") for c in r.get("checks") or [])
    ]
    if not rows:
        out(f"No judged trials in {run_dir} (grade the run with a judge first).")
        return 0
    rubrics = load_rubrics(rubrics_path)
    current = rubric_hash(rubrics_path)
    hashes = item_hashes(rubrics_path)
    done = {_label_key(r) for r in read_labels(labels_path) if _current(r, current, hashes)}
    written = 0
    with open(labels_path, "a", encoding="utf-8") as fh:
        for row in rows:
            judged = [c for c in row["checks"] if str(c.get("name", "")).startswith("judge:")]
            todo = [
                c
                for c in judged
                if (item is None or c["name"][6:] == item)
                and (run_dir.name, row.get("case_id"), row.get("variant"), row.get("trial"), c["name"][6:]) not in done
            ]
            if not todo:
                continue
            name = row.get("transcript") or f"{row.get('case_id')}__{row.get('variant')}__t{row.get('trial')}.json"
            try:
                with open(run_dir / "transcripts" / name, encoding="utf-8") as tf:
                    transcript = json.load(tf)
            except (OSError, ValueError):
                out(f"(transcript {name} not found, skipped)")
                continue
            _show(transcript, out)
            for check in todo:
                item_id = check["name"][6:]
                question = rubrics.get(item_id, {}).get("question", item_id)
                while True:
                    reply = input_fn(f"[{item_id}] {question} (y/n/s/q): ").strip().lower()
                    if reply in ("y", "n", "s", "q"):
                        break
                if reply == "q":
                    return written
                if reply == "s":
                    continue
                record = {
                    "run": run_dir.name,
                    "case_id": row.get("case_id"),
                    "variant": row.get("variant"),
                    "trial": row.get("trial"),
                    "model": row.get("model"),
                    "item": item_id,
                    "human": reply == "y",
                    "judge": bool(check.get("passed")),
                    "judge_model": row.get("judge_model"),
                    "rubric_hash": current,
                    "item_hash": hashes.get(item_id),
                    "labelled_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                fh.write(json.dumps(record, sort_keys=True) + "\n")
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


def stats(labels_path=LABELS_PATH, rubrics_path=RUBRICS_PATH) -> dict:
    """Per-item counts, agreement, kappa and the judge's precision and recall on "no", over the labels made
    under each item's current text; an item is calibrated when it passes its own gate (_passes)."""
    current = rubric_hash(rubrics_path)
    hashes = item_hashes(rubrics_path)
    labels = [
        r
        for r in read_labels(labels_path)
        if r.get("item") in hashes
        and _current(r, current, hashes)
        and isinstance(r.get("human"), bool)
        and isinstance(r.get("judge"), bool)
    ]
    out = _measure([(r["human"], r["judge"]) for r in labels])
    out["per_item"] = {}
    for item_id in sorted(hashes):
        rows = [r for r in labels if r["item"] == item_id]
        m = _measure([(r["human"], r["judge"]) for r in rows])
        m["judge_model"] = _one_model(rows)
        m["item_hash"] = hashes[item_id]
        m["calibrated"] = _passes(m, m["judge_model"])
        out["per_item"][item_id] = m
    out["judge_model"] = _one_model(labels)
    out["rubric_hash"] = current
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
        "per_item": result["per_item"],
        "judge_model": result["judge_model"],
        "rubric_hash": result["rubric_hash"],
        "thresholds": {
            "agreement": MIN_AGREEMENT,
            "kappa": MIN_KAPPA,
            "min_human_no": MIN_HUMAN_NO,
            "min_item_labels": MIN_ITEM_LABELS,
        },
        "updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": "Written by evals/judge/label.py (stats --write). A judge check counts toward a trial's pass "
        "only when its item is calibrated for the item's current text (per_item item_hash).",
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")
    return data


def _fmt(x):
    return "-" if x is None else f"{x:.3f}"


def _needs(m):
    """What an uncalibrated item still lacks, in words."""
    gaps = []
    if m["human_no"] < MIN_HUMAN_NO:
        gaps.append(f"{MIN_HUMAN_NO - m['human_no']} more human 'no'")
    if m["n"] < MIN_ITEM_LABELS:
        gaps.append(f"{MIN_ITEM_LABELS - m['n']} more labels")
    if m["agreement"] is not None and m["agreement"] < MIN_AGREEMENT:
        gaps.append(f"agreement below {MIN_AGREEMENT}")
    if m["kappa"] is None or m["kappa"] < MIN_KAPPA:
        gaps.append("kappa undefined" if m["kappa"] is None else f"kappa below {MIN_KAPPA}")
    if not isinstance(m["judge_model"], str) and m["n"]:
        gaps.append("labels from more than one judge model")
    return ", ".join(gaps)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.judge.label", description=__doc__.split("\n\n")[0])
    parser.add_argument("target", help="a run folder to label, or 'stats'")
    parser.add_argument("--write", action="store_true", help="with stats: write evals/judge/calibration.json")
    parser.add_argument("--item", help="label only this rubric item")
    args = parser.parse_args(argv)
    if args.target == "stats":
        result = stats()
        print(
            f"labels {result['n']}: agreement {_fmt(result['agreement'])}, kappa {_fmt(result['kappa'])}; "
            f"calibrated items {len(result['calibrated_items'])} of {len(result['per_item'])}"
        )
        for item_id, m in result["per_item"].items():
            print(
                f"  {item_id}: n {m['n']} (human no {m['human_no']}), agreement {_fmt(m['agreement'])}, "
                f"kappa {_fmt(m['kappa'])}, judge on 'no': recall {_fmt(m['no_recall'])}, precision "
                f"{_fmt(m['no_precision'])}; human/judge yes/yes {m['both_yes']}, no/no {m['both_no']}, "
                f"no/yes {m['judge_missed']}, yes/no {m['judge_false_no']}; "
                + ("calibrated" if m["calibrated"] else "not calibrated: " + _needs(m))
            )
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
    n = label(args.target, item=args.item)
    print(f"{n} label(s) written to {LABELS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
