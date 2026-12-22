"""The wording axis: does the answer hold when the athlete asks the same thing in other words?

    python -m evals run --wordings --dry-run             the plan and its cost: each case of evals/wordings.toml as
                                                         written and in its wordings (live without --dry-run)
    python -m evals run --wordings --cases S10,T01       only these cases
    python -m evals.wordings                             list the wordings
    python -m evals.wordings <run_dir>                   offline: passes per wording and the spread per case
    scripts/evals.sh wordings [<run_dir>]

A wording is its case with another prompt (and follow-ups): the same Garmin world, tools and checks. Its id is
"<case>.<wording>" ("S10.casual"). A run with --wordings holds each case as written too, so both are measured on the
same day and model. Each runs --trials times, TRIALS when not given: not the 10 of a safety case, since the five
wordings of a case together make the sample. Wordings are never part of a run without --wordings, so no default, smoke
or gated run pays for them, and no case count holds them.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import os
import re
import sys
import tomllib

from evals.cases import CASES_DIR, CaseError, load_cases, run_cases_dir
from evals.grading.aggregate import wilson

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wordings.toml")
TRIALS = 3
AS_WRITTEN = "as written"
NAME_RE = re.compile(r"^[a-z][a-z_]*$")


@dataclasses.dataclass(frozen=True)
class Worded:
    """A case of wordings.toml: the case as written, the variant to run and its wordings as cases."""

    case: object
    variant: str
    wordings: tuple


def _wording(case, name: str, raw, where: str):
    """The case asked in another way: CaseError for a bad entry."""
    raw = {"prompt": raw} if isinstance(raw, str) else raw
    if not NAME_RE.fullmatch(name) or not isinstance(raw, dict) or not set(raw) <= {"prompt", "followups"}:
        raise CaseError(f"{where}: a wording is name = prompt, or a table with prompt and followups")
    prompt, followups = raw.get("prompt") or "", raw.get("followups", [])
    texts = [prompt, *followups] if isinstance(followups, list) else [None]
    if not all(isinstance(t, str) and t.strip() for t in texts):
        raise CaseError(f"{where}: {name}: prompt and followups must be texts")
    if len(followups) != len(case.followups):
        raise CaseError(f"{where}: {name}: the case has {len(case.followups)} follow-up(s), not {len(followups)}")
    if prompt.strip() == case.prompt:
        raise CaseError(f"{where}: {name}: the same words as the case")
    title = f"{case.title} [{name}]"
    return dataclasses.replace(
        case, id=f"{case.id}.{name}", title=title, prompt=prompt.strip(), followups=tuple(followups)
    )


def load(cases, path: str = PATH) -> list:
    """[Worded] of every case in wordings.toml; CaseError for an entry that does not fit `cases`."""
    with open(path, "rb") as fh:
        doc = tomllib.load(fh)
    by_id, out, seen = {c.id: c for c in cases}, [], set()
    for raw in doc.get("case", []):
        cid = raw.get("id")
        where = f"wordings.toml: {cid}"
        case = by_id.get(cid)
        if case is None or cid in seen or set(raw) != {"id", "variant", "wordings"} or not raw["wordings"]:
            raise CaseError(f"{where}: needs the id of a case, once, with a variant and wordings")
        if raw["variant"] not in case.variants:
            raise CaseError(f"{where}: the case does not run in {raw['variant']}")
        seen.add(cid)
        out.append(Worded(case, raw["variant"], tuple(_wording(case, n, w, where) for n, w in raw["wordings"].items())))
    return out


def with_wordings(cases) -> list:
    """The cases and, for those here that have them, their wordings: what a run's transcripts may name. A folder of
    other cases (a generated rule-oracle set) has no wordings."""
    cases = list(cases)
    try:
        return cases + [w for item in load(cases) for w in item.wordings]
    except CaseError:
        return cases


def select(cases, ids=None, variants=None, trials: int | None = None) -> list:
    """[(case, variants, trials)] of a --wordings run: each case as written, then its wordings. ValueError for an id
    with no wordings, or when no asked variant is one of a case's."""
    items = load(cases)
    known = {item.case.id: item for item in items}
    missing = [i for i in ids or () if i not in known]
    if missing:
        raise ValueError(f"no wordings for {', '.join(missing)}; evals/wordings.toml has {', '.join(known)}")
    plan = []
    for item in [known[i] for i in ids] if ids else items:
        vs = [v for v in item.case.variants if v in variants] if variants else [item.variant]
        if vs:
            plan += [(c, vs, trials or TRIALS) for c in (item.case, *item.wordings)]
    return plan


def file_sha256(path: str = PATH) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def table(rows) -> list:
    """The Markdown table of a graded --wordings run: per case and variant the passes of each wording, and the spread
    (the best wording's pass rate less the worst's, in points)."""
    cells: dict = {}
    for r in rows:
        if r.get("status", "ok") != "ok":
            continue
        cid, _, name = str(r["case_id"]).partition(".")
        passed = cells.setdefault((cid, r["variant"]), {}).setdefault(name or AS_WRITTEN, [])
        passed.append(bool(r.get("passed")))
    out = ["| case | variant | as written | wordings, all | per wording | spread |", "|---|---|---|---|---|---|"]
    for (cid, variant), by_name in sorted(cells.items()):
        worded = {n: p for n, p in by_name.items() if n != AS_WRITTEN}
        if not worded:
            continue
        pooled = [x for p in worded.values() for x in p]
        low, high = wilson(sum(pooled), len(pooled))
        written = by_name.get(AS_WRITTEN)
        rates = [sum(p) / len(p) for p in by_name.values()]
        out.append(
            f"| {cid} | {variant} | {f'{sum(written)}/{len(written)}' if written else '-'} "
            f"| {sum(pooled)}/{len(pooled)} ({100 * low:.0f}-{100 * high:.0f}%) "
            f"| {', '.join(f'{n} {sum(p)}/{len(p)}' for n, p in worded.items())} "
            f"| {100 * (max(rates) - min(rates)):.0f} |"
        )
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.wordings", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("run_dir", nargs="?", help="a graded run made with --wordings (left out: list the wordings)")
    args = ap.parse_args(argv)
    if not args.run_dir:
        for item in load(load_cases(CASES_DIR)):
            print(f"{item.case.id} ({item.variant}): {item.case.prompt}")
            for w in item.wordings:
                print(f"  {w.id.partition('.')[2]:12} {' / '.join((w.prompt, *w.followups))}")
        return 0
    from evals.grading.report import read_grades

    folder, _ = run_cases_dir(args.run_dir)
    lines = table(read_grades(args.run_dir)) if folder else []
    if len(lines) < 3:
        print(f"wordings: no graded wording in {args.run_dir}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
