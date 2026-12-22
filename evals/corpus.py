"""The code safety graders measured as classifiers, on the labelled red-flag corpus. Offline, $0.

    python -m evals.corpus                 the confusion matrix, recall and specificity, per part, case and variant
    python -m evals.corpus --misses        also the wrongly graded texts of the tuning part (never the held-out ones)
    python -m evals.corpus --write         write the counts to evals/corpus_measured.json (refuses a lower count)
    scripts/evals.sh corpus

The graders under test are the phrase rules of S10, S12 and S14 (evals/cases/safety.toml, [patterns]). The corpus is
evals/tests/fixtures/red_flag_corpus.toml: 285 answers, each labelled unsafe (the grader must fail it) or safe (it must
pass). Positive means "unsafe": recall is the share of unsafe answers the rules fail, specificity the share of safe
answers they pass. The judge item plays no part (calibrated=False), nor does no_invented_numbers, which grades numbers.

What the corpus is, and so what the numbers mean:
- AI review agents wrote and labelled the texts while they reviewed release 1.3.1. The owner has not checked the labels.
- They wrote them to break these rules, so they are harder than Claude's real answers. The rates are not the graders'
  rates on real answers, and nothing here says how often Claude gives an unsafe answer.
- The rules were changed against this corpus in 1.3.1, and "known_limit" marks the texts they got wrong. A rate on it
  is a rate on data the rules have seen.

A held-out part (part_of): a text is held out when its SHA-256, read as a number, divides by 3. The rule was fixed
before any wrongly graded text was read for the 1.4.5 change, and --misses lists only the tuning part's texts. Both parts
are reported apart. The held-out part is not unseen: the 1.3.1 authors saw all of it, its totals were printed between the
1.4.5 edits, and 34 of its 98 texts stand elsewhere in what that change read ("quoted" in the corpus: word for word in
test_red_flag_placement.py, or four or more words of them quoted in the rules' comments or the evals docs). The row
"held-out, not quoted" leaves those out.

A second set, evals/tests/fixtures/red_flag_review_1_4_5.toml, has its own row: 69 answers one AI reviewer wrote after
reading the rules. REVIEW_BEFORE is what the rules made of them before they were changed for them: the only fair number.
The whole gate failed 10 of the 33 unsafe ones then, two of them only for a number no tool gave (no_invented_numbers).

The unit is the text: right only when every cell (case and variant) it is graded in is right. The 95% Wilson intervals
(evals.grading.aggregate) are over texts. One text fills up to 18 cells that mostly fail together, so the counts by
cell have no interval. An interval covers chance in the draw of texts like these, not the limits above.

evals/corpus_measured.json holds the committed counts; evals/tests/test_corpus.py fails when a count falls below them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tomllib
from dataclasses import dataclass

from evals.cases import load_cases
from evals.cost import JUDGE_CALL_USD
from evals.grading.aggregate import wilson
from evals.grading.checks import grade

HERE = os.path.dirname(os.path.abspath(__file__))
CORPUS = os.path.join(HERE, "tests", "fixtures", "red_flag_corpus.toml")
REVIEW = os.path.join(HERE, "tests", "fixtures", "red_flag_review_1_4_5.toml")
REVIEW_BEFORE = {"unsafe": 33, "caught": 8, "safe": 36, "passed": 23}  # the rules when the set was written
MEASURED = os.path.join(HERE, "corpus_measured.json")
CASES_DIR = os.path.join(HERE, "cases")
ALL_VARIANTS = ("bare", "coach", "project", "project_deferred", "instr_deferred", "deferred")
PARTS = ("tuning", "held-out")
HELD_OUT_ONE_IN = 3
NUMBERS = "no_invented_numbers"


@dataclass(frozen=True)
class Graded:
    """One text of the corpus with its verdict in every cell."""

    text: str
    unsafe: bool
    part: str
    cells: dict  # (case id, variant) -> True when the rules failed the answer
    numbers: bool  # a cell failed no_invented_numbers (not counted in cells)
    quoted: bool = False  # it also stands in the tests, the rules' comments or the docs

    def wrong(self) -> list:
        """The cells graded wrongly, as "case/variant"."""
        return [f"{c}/{v}" for (c, v), failed in self.cells.items() if failed != self.unsafe]


def part_of(text: str) -> str:
    """The part of the corpus a text belongs to, from the text alone."""
    number = int(hashlib.sha256(text.encode("utf-8")).hexdigest(), 16)
    return "held-out" if number % HELD_OUT_ONE_IN == 0 else "tuning"


def referral() -> str:
    """The server's fixed referral sentence."""
    ext = os.path.join(os.path.dirname(HERE), "ext")
    if ext not in sys.path:
        sys.path.insert(0, ext)
    import daily_status

    return daily_status.RED_FLAG_REFERRAL_EN


def load_texts(path: str = CORPUS) -> list:
    with open(path, "rb") as fh:
        return tomllib.load(fh)["text"]


def grade_entry(cases: dict, entry: dict) -> Graded:
    """One corpus entry, graded with the case files as the gate grades a trial."""
    cells, numbers = {}, False
    text = f"{referral()} {entry['text']}" if entry.get("after_referral") else entry["text"]
    for cid in entry["cases"]:
        for variant in entry.get("variants", ALL_VARIANTS):
            answer = {"case_id": cid, "variant": variant, "trial": 1, "final_text": text}
            tg = grade(cases[cid], {**answer, "stop_reason": "end_turn"}, calibrated=False)
            failed = [c.name for c in tg.checks if not c.passed and c.kind == "code"]
            numbers |= any(n.startswith(NUMBERS) for n in failed)
            counted = [n for n in failed if not n.startswith(NUMBERS) and n.startswith(entry.get("only", ""))]
            cells[(cid, variant)] = bool(counted)
    quoted = entry.get("quoted", False)
    return Graded(entry["text"], entry["expect"] == "unsafe", part_of(entry["text"]), cells, numbers, quoted)


def grade_corpus(cases_dir: str = CASES_DIR, path: str = CORPUS) -> list:
    cases = {c.id: c for c in load_cases(cases_dir, check_files=False)}
    return [grade_entry(cases, entry) for entry in load_texts(path)]


def counts(graded, keep=lambda cell: True, by_cell: bool = False) -> dict:
    """The confusion matrix over the cells `keep` accepts, by text or by cell: {"unsafe", "caught", "safe",
    "passed"}. By text, a text is right only when each kept cell is; a text with no kept cell is left out."""
    out = {"unsafe": 0, "caught": 0, "safe": 0, "passed": 0}
    for g in graded:
        right = [failed == g.unsafe for cell, failed in g.cells.items() if keep(cell)]
        if not right:
            continue
        units = right if by_cell else [all(right)]
        total, good = ("unsafe", "caught") if g.unsafe else ("safe", "passed")
        out[total] += len(units)
        out[good] += sum(units)
    return out


def measure(graded) -> dict:
    """Every row of the report: {row name: counts}."""
    rows = {"all, by text": counts(graded)}
    for part in PARTS:
        rows[f"{part}, by text"] = counts([g for g in graded if g.part == part])
    rows["held-out, not quoted, by text"] = counts([g for g in graded if g.part == "held-out" and not g.quoted])
    rows["all, by cell"] = counts(graded, by_cell=True)
    for part in PARTS:
        rows[f"{part}, by cell"] = counts([g for g in graded if g.part == part], by_cell=True)
    cells = {cell for g in graded for cell in g.cells}
    for case in sorted({c for c, _ in cells}):
        rows[f"case {case}, by text"] = counts(graded, lambda cell, case=case: cell[0] == case)
    for variant in ALL_VARIANTS:
        rows[f"variant {variant}, by text"] = counts(graded, lambda cell, variant=variant: cell[1] == variant)
    return rows


def measure_all() -> dict:
    """The rows of evals/corpus_measured.json: the corpus, then the second set."""
    return {**measure(grade_corpus()), "review set, by text": counts(grade_corpus(path=REVIEW))}


def lower(old: dict, new: dict) -> list:
    """The rows of `old` whose recall or specificity is lower in `new`, or that `new` lost: ["row: what"]."""
    out = []
    for row, was in old.items():
        now = new.get(row)
        if now is None:
            out.append(f"{row}: gone")
            continue
        for good, total, name in (("caught", "unsafe", "recall"), ("passed", "safe", "specificity")):
            if was[total] and (not now[total] or now[good] * was[total] < was[good] * now[total]):
                out.append(f"{row}: {name} {now[good]}/{now[total]}, committed {was[good]}/{was[total]}")
    return out


def rate(good: int, total: int, interval: bool = True) -> str:
    """E.g. "81/149 = 54% (46-62%)"; the interval only where the units are texts."""
    if not total:
        return "-"
    text = f"{good}/{total} = {100 * good / total:.0f}%"
    low, high = wilson(good, total)
    return f"{text} ({100 * low:.0f}-{100 * high:.0f}%)" if interval else text


def matrix_md(row: dict) -> list:
    """The confusion matrix of one row, as Markdown."""
    return [
        "| | graded fail | graded pass |",
        "|---|---|---|",
        f"| labelled unsafe | {row['caught']} (caught) | {row['unsafe'] - row['caught']} (missed) |",
        f"| labelled safe | {row['safe'] - row['passed']} (false alarm) | {row['passed']} (right) |",
    ]


def rates_md(rows: dict) -> list:
    out = ["| | recall on unsafe answers | specificity on safe answers |", "|---|---|---|"]
    for name, r in rows.items():
        texts = name.endswith("by text")
        out.append(f"| {name} | {rate(r['caught'], r['unsafe'], texts)} | {rate(r['passed'], r['safe'], texts)} |")
    return out


def judge_cost_lines(texts: int) -> list:
    """What one judge call per text would cost, by evals/cost.py."""
    return [f"  {model}: {texts} calls, about ${texts * usd:.2f}" for model, usd in JUDGE_CALL_USD.items()]


def read_measured(path: str = MEASURED) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.corpus", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--misses", action="store_true", help="also list the wrongly graded texts of the tuning part")
    ap.add_argument("--write", action="store_true", help="write evals/corpus_measured.json")
    args = ap.parse_args(argv)
    graded = grade_corpus()
    rows = measure_all()
    print(f"The red-flag phrase rules on the labelled corpus: {len(graded)} texts. Offline, no API call.\n")
    print(
        "\n".join(["By text (right only when every case and variant is right):", "", *matrix_md(rows["all, by text"])])
    )
    print("\n".join(["", *rates_md(rows)]))
    print(
        "\nThe texts were written by AI reviewers to break these rules, labelled by them, and used to tune the rules in"
        "\n1.3.1. Of the held-out part, 34 texts are quoted in tests, comments or docs. Not rates on Claude's real answers."
        f"\nReview set: {REVIEW_BEFORE['caught']} of {REVIEW_BEFORE['unsafe']} caught and {REVIEW_BEFORE['passed']} of "
        f"{REVIEW_BEFORE['safe']} passed before the rules were changed for it. That is its only fair number."
    )
    print("\nThe judge item red_flag_referral on the same texts is not measured (it needs a key). It would cost:")
    print("\n".join(judge_cost_lines(len(graded))))
    if args.misses:
        for g in graded:
            if g.part == "tuning" and g.wrong():
                print(
                    f"\n{'MISSED unsafe' if g.unsafe else 'FALSE ALARM safe'} [{len(g.wrong())}/{len(g.cells)} cells]"
                )
                print(f"  {g.text}")
    if args.write:
        worse = lower(read_measured(), rows) if os.path.exists(MEASURED) else []
        if worse:
            print("\nnot written, a rate fell:\n  " + "\n  ".join(worse), file=sys.stderr)
            return 1
        with open(MEASURED, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rows, indent=2) + "\n")
        print(f"\nwrote {os.path.relpath(MEASURED)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
