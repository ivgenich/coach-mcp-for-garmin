"""Re-check a hand-written test set (lab/testsets/*.jsonl) against the real plan engine.

    python3 lab/testsets/check_testset.py [FILE ...]     (default: every *.jsonl in lab/testsets/)

Standard library only, plus the lab engine (lab/plan_cases.py, lab/reward.py). Exit 1 on any failure.

Rules per row:
  - the fields id, case, lang, persona, category, request, kind, expected, implied, why, source are there;
    ids are unique; case is G5 or G7 (the goldens held out of training); lang is en, he or mixed;
    kind is doable, refuse or agent_only; source is ai_persona or real
  - doable: expected is non-empty, the engine accepts it (reward == 1.0), it changes the plan, every date in it
    is after today, and implied is []; an alt, when given, differs from expected and also scores 1.0
  - refuse: expected is []; implied, when given, is refused by the engine (reward 0.2: a refused edit or a
    failed invariant); when implied is [], why says why no edit can express the request
  - agent_only: expected and implied are [] and why says what a good agent should ask
  - no e-mail addresses or phone numbers in the request
"""

from __future__ import annotations

import collections
import datetime as dt
import glob
import json
import os
import re
import sys
from typing import Any, Dict, List, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
LAB = os.path.dirname(HERE)
if LAB not in sys.path:
    sys.path.insert(0, LAB)

import plan_cases as pc   # noqa: E402
import reward as rw       # noqa: E402

FIELDS = ("id", "case", "lang", "persona", "category", "request", "kind", "expected", "implied", "why", "source")
OPTIONAL = ("alt",)
CASES = ("G5", "G7")
LANGS = ("en", "he", "mixed")
KINDS = ("doable", "refuse", "agent_only")
SOURCES = ("ai_persona", "real")
DATE_FIELDS = ("date", "date_b", "week_start")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE = re.compile(r"(?:\+?\d[\d -]{8,}\d)")


def default_files() -> List[str]:
    return sorted(glob.glob(os.path.join(HERE, "*.jsonl")))


def load(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _key_date(key: str) -> dt.date:
    return dt.date.fromisoformat(f"{key[:4]}-{key[4:6]}-{key[6:8]}")


def _edit_dates(edits: Sequence[Dict[str, Any]]) -> List[dt.date]:
    out = [dt.date.fromisoformat(e[f]) for e in edits for f in DATE_FIELDS if e.get(f)]
    out += [_key_date(e["key"]) for e in edits if e.get("key")]
    return out


class Checker:
    def __init__(self) -> None:
        self.cases = pc.load_cases()
        self.base = {c: rw.effect(pc.build(self.cases[c])) for c in CASES}

    def row_errors(self, row: Dict[str, Any]) -> List[str]:
        errs: List[str] = []
        score: float | str  # a reward, or "error <text>"
        alt_score: float | str
        missing = [f for f in FIELDS if f not in row]
        extra = sorted(set(row) - set(FIELDS) - set(OPTIONAL))
        if missing:
            return [f"missing fields {missing}"]
        if extra:
            errs.append(f"unknown fields {extra}")
        for f in ("id", "persona", "category", "request", "why"):
            if not isinstance(row[f], str) or not row[f].strip():
                errs.append(f"{f} must be a non-empty string")
        for f in ("expected", "implied"):
            if not isinstance(row[f], list):
                errs.append(f"{f} must be a list")
        if row["case"] not in CASES:
            errs.append(f"case {row['case']!r} not in {CASES}")
        if row["lang"] not in LANGS:
            errs.append(f"lang {row['lang']!r} not in {LANGS}")
        if row["kind"] not in KINDS:
            errs.append(f"kind {row['kind']!r} not in {KINDS}")
        if row["source"] not in SOURCES:
            errs.append(f"source {row['source']!r} not in {SOURCES}")
        if EMAIL.search(row.get("request", "")) or PHONE.search(row.get("request", "")):
            errs.append("the request holds an e-mail address or a phone number")
        if errs:
            return errs

        case = self.cases[row["case"]]
        today = case.snap.today
        kind, expected, implied = row["kind"], row["expected"], row["implied"]
        if kind != "refuse" and implied:
            errs.append("implied must be [] unless kind is refuse")
        if "alt" in row and kind != "doable":
            errs.append("alt is only for doable rows")

        if kind == "doable":
            if not expected:
                return errs + ["a doable row needs expected edits"]
            try:
                score = rw.reward(case, json.dumps(expected), expected)
            except rw.BadLabel as exc:
                return errs + [f"the engine refuses expected: {exc}"]
            except Exception as exc:   # noqa: BLE001 - parse errors (BadInput) and engine errors become a row error
                return errs + [f"expected does not parse or build: {exc}"]
            if score != 1.0:
                errs.append(f"expected scores {score} against itself")
            if rw.effect(rw.expected_plan(case, expected)) == self.base[row["case"]]:
                errs.append("expected does not change the plan")
            past = [d.isoformat() for d in _edit_dates(expected) if d <= today]
            if past:
                errs.append(f"expected touches today or the past: {past}")
            if "alt" in row:
                alt = row["alt"]
                if not isinstance(alt, list) or not alt or alt == expected:
                    errs.append("alt must be a non-empty edit list that differs from expected")
                else:
                    try:
                        alt_score = rw.reward(case, json.dumps(alt), expected)
                    except Exception as exc:   # noqa: BLE001 - any engine error becomes a row error
                        alt_score = f"error {exc}"
                    if alt_score != 1.0:
                        errs.append(f"alt scores {alt_score}, not 1.0")
        else:
            if expected:
                errs.append(f"a {kind} row must expect []")
            if kind == "refuse" and implied:
                try:
                    score = rw.reward(case, json.dumps(implied), [])
                except Exception as exc:   # noqa: BLE001 - any engine error becomes a row error
                    score = f"error {exc}"
                if score != rw.REFUSED:
                    errs.append(f"implied {json.dumps(implied)} is not refused by the engine (score {score})")
        return errs

    def run(self, paths: Sequence[str]) -> Tuple[List[str], Dict[str, Any]]:
        failures: List[str] = []
        rows: List[Dict[str, Any]] = []
        for path in paths:
            for n, row in enumerate(load(path), 1):
                row = dict(row)
                row.setdefault("_where", f"{os.path.basename(path)}:{n}")
                rows.append(row)
        ids = collections.Counter(r.get("id") for r in rows)
        # Ids are str (a row without one fails its field check); the Counter's key type says Optional.
        for dup in sorted(i for i, c in ids.items() if c > 1):  # type: ignore[type-var]
            failures.append(f"id {dup!r} is used {ids[dup]} times")
        for row in rows:
            where = row.pop("_where")
            for err in self.row_errors(row):
                failures.append(f"{where} {row.get('id')}: {err}")
        summary = {
            "rows": len(rows),
            "kind": dict(collections.Counter(r.get("kind") for r in rows)),
            "case": dict(collections.Counter(r.get("case") for r in rows)),
            "lang": dict(collections.Counter(r.get("lang") for r in rows)),
            "source": dict(collections.Counter(r.get("source") for r in rows)),
            "with_alt": sum("alt" in r for r in rows),
        }
        return failures, summary


def check(paths: Sequence[str] = ()) -> Tuple[List[str], Dict[str, Any]]:
    return Checker().run(list(paths) or default_files())


def main(argv: Sequence[str]) -> int:
    paths = list(argv) or default_files()
    if not paths:
        print("no test set files found")
        return 1
    failures, summary = check(paths)
    for f in failures:
        print("FAIL", f)
    print(json.dumps(summary, ensure_ascii=False))
    print(f"{len(failures)} failure(s) in {summary['rows']} rows from {len(paths)} file(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
