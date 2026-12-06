"""Random accepted edits on the run golden plans (lab/README.md step 2.2): the answers, before any words.

For a base case, sample 1-3 edits of the eight kinds with plausible arguments (taken from the plan itself:
real session days and keys, km under the planned km, other days of the same week), build the plan, and keep
the edit list only when the engine applies every edit, every invariant holds, and the plan changed. Each kept
row is one JSON line:

  {"case_id": "G1", "plan_summary": "...", "edits": [...], "effect_fingerprint": "..."}

Seeded and deterministic. Requests in words come later (templates, then a local model).

  python3 lab/gen_edits.py --n 50 [--seed 0] [--out lab/data/edits.jsonl] [--cases G1,G2]
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import random
import sys
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import plan_cases as pc
import reward as rw

KINDS = ("rest", "move", "swap", "easy", "cap_km", "cap_long", "cap_week_km", "long_run_day")
N_EDITS = (1, 2, 3)
N_WEIGHTS = (0.5, 0.3, 0.2)
SKIP = ("race", "b_race")
DEFAULT_OUT = os.path.join(pc.HERE, "data", "edits.jsonl")


class Base:
    """A case's base plan, read once: its editable sessions (after today, not a race) by week."""

    def __init__(self, case: pc.PlanCase) -> None:
        self.case = case
        self.plan = pc.build(case)
        self.summary = pc.summarize(self.plan, case.case_id, case.snap.today)
        self.effect = rw.effect(self.plan)
        today, race = case.snap.today, case.inputs.race_date
        self.weeks: List[Tuple[Mapping[str, Any], List[Mapping[str, Any]], List[dt.date]]] = []
        for w in self.plan["weeks"]:
            start = dt.date.fromisoformat(w["start"])
            days = [start + dt.timedelta(days=i) for i in range(7)]
            days = [d for d in days if today < d <= race]
            sessions = [s for s in w["sessions"] if s["role"] not in SKIP and s["date"] > today.isoformat()]
            if sessions:
                self.weeks.append((w, sessions, days))
        self.sessions = [s for _w, ss, _d in self.weeks for s in ss]
        self.rest_days = set(case.inputs.rest_days)

    def pick_day(self, rng: random.Random, days: Sequence[dt.date]) -> Optional[dt.date]:
        """A day for a move, swap or long-run day: nine times in ten not a rest day (the athlete's own plan has
        none there, so a request to run on one is rarer; the engine refuses it anyway)."""
        open_days = [d for d in days if d.weekday() not in self.rest_days]
        pool = open_days if open_days and rng.random() < 0.9 else list(days)
        return rng.choice(pool) if pool else None


def _addr(rng: random.Random, s: Mapping[str, Any]) -> Dict[str, Any]:
    """Name a session by its key or by its date, half and half."""
    return {"key": s["key"]} if rng.random() < 0.5 else {"date": s["date"]}


def sample_edit(rng: random.Random, base: Base, kind: str) -> Optional[Dict[str, Any]]:
    """One edit of `kind` with arguments taken from the base plan, or None when the plan has nothing for it."""
    weeks: list  # week dicts for cap_week_km, (week, sessions, days) for long_run_day
    if kind == "rest":
        return {"kind": "rest", "date": rng.choice(base.sessions)["date"]}
    if kind == "easy":
        hard = [s for s in base.sessions if s["role"] != "easy"]
        s = rng.choice(hard if hard and rng.random() < 0.9 else base.sessions)
        return {"kind": "easy", **_addr(rng, s)}
    if kind == "cap_km":
        pool = [s for s in base.sessions if s["role"] in ("easy", "strides", "long") and s["km"] >= 5]
        if not pool:
            return None
        s = rng.choice(pool)
        return {"kind": "cap_km", **_addr(rng, s), "km": rng.randint(4, math.ceil(s["km"]) - 1)}
    if kind == "cap_long":
        longs = [s for s in base.sessions if s["role"] == "long" and s["km"] >= 6]
        if not longs:
            return None
        s = rng.choice(longs)
        top = math.ceil(s["km"]) - 1
        km = rng.randint(max(4, math.ceil(0.5 * s["km"])), top)
        return (
            {"kind": "cap_long", "date": s["date"], "km": km}
            if rng.random() < 0.8
            else {"kind": "cap_long", "key": s["key"], "km": km}
        )
    if kind == "cap_week_km":
        weeks = [w for w, _ss, _d in base.weeks if w["planned_km"] >= 10]
        if not weeks:
            return None
        w = rng.choice(weeks)
        km = rng.randint(math.floor(0.6 * w["planned_km"]), math.ceil(w["planned_km"]) - 1)
        return {"kind": "cap_week_km", "week_start": w["start"], "km": km}
    if kind == "move":
        w, sessions, days = rng.choice(base.weeks)
        s = rng.choice(sessions)
        taken = {x["date"] for x in w["sessions"]}
        day = base.pick_day(rng, [d for d in days if d.isoformat() not in taken])
        if day is None:
            return None
        return {"kind": "move", "key": s["key"], "date": day.isoformat()}
    if kind == "swap":
        w, sessions, days = rng.choice(base.weeks)
        a = rng.choice(sessions)["date"]
        day = base.pick_day(rng, [d for d in days if d.isoformat() != a])
        if day is None:
            return None
        pair = [a, day.isoformat()]
        rng.shuffle(pair)
        return {"kind": "swap", "date": pair[0], "date_b": pair[1]}
    # long_run_day
    weeks = [(w, ss, d) for w, ss, d in base.weeks if any(s["role"] == "long" for s in ss)]
    if not weeks:
        return None
    w, sessions, days = rng.choice(weeks)
    long_day = next(s["date"] for s in sessions if s["role"] == "long")
    day = base.pick_day(rng, [d for d in days if d.isoformat() != long_day])
    if day is None:
        return None
    return {"kind": "long_run_day", "week_start": w["start"], "weekday": pc.pe.WEEKDAYS[day.weekday()]}


def sample_edits(rng: random.Random, base: Base) -> List[Dict[str, Any]]:
    n = rng.choices(N_EDITS, N_WEIGHTS)[0]
    out: List[Dict[str, Any]] = []
    while len(out) < n:
        edit = sample_edit(rng, base, rng.choice(KINDS))
        if edit is not None and edit not in out:
            out.append(edit)
    return out


def generate(
    n: int,
    seed: int = 0,
    case_ids: Optional[Sequence[str]] = None,
    stats: Optional[Dict[str, Any]] = None,
    cases: Optional[Mapping[str, pc.PlanCase]] = None,
    bases: Optional[Sequence[Base]] = None,
) -> Iterator[Dict[str, Any]]:
    """Yield n accepted rows (fewer if 100 * n attempts are not enough). `stats` collects the counts. The base
    cases: `bases` (already read), else `cases` (default: the run golden plans), narrowed to `case_ids`."""
    if bases is None:
        cases = cases if cases is not None else pc.load_cases()
        bases = [Base(cases[c]) for c in (case_ids or list(cases))]
    rng = random.Random(seed)
    st = stats if stats is not None else {}
    st.update(
        attempts=0,
        accepted=0,
        refused=0,
        failed_invariant=0,
        no_change=0,
        duplicate=0,
        rules=collections.Counter(),
        kind_applied=collections.Counter(),
        kind_refused=collections.Counter(),
    )
    seen = set()
    while st["accepted"] < n and st["attempts"] < 100 * n:
        st["attempts"] += 1
        base = rng.choice(bases)
        edits = sample_edits(rng, base)
        plan = pc.build(base.case, rw.parse_completion(json.dumps(edits)))
        for a in plan["overrides"]["applied"]:
            st["kind_applied"][a["kind"]] += 1
        for r in plan["overrides"]["refused"]:
            st["kind_refused"][r["edit"]["kind"]] += 1
            st["rules"][r["rule"]] += 1
        if plan["overrides"]["refused"]:
            st["refused"] += 1
            continue
        if not rw.engine_ok(plan):
            st["failed_invariant"] += 1
            continue
        if rw.effect(plan) == base.effect:
            st["no_change"] += 1
            continue
        ident = (base.case.case_id, json.dumps(edits, sort_keys=True))
        if ident in seen:
            st["duplicate"] += 1
            continue
        seen.add(ident)
        st["accepted"] += 1
        yield {
            "case_id": base.case.case_id,
            "plan_summary": base.summary,
            "edits": edits,
            "effect_fingerprint": rw.effect_fingerprint(plan),
        }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--n", type=int, default=50, help="accepted rows to write")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=DEFAULT_OUT, help="JSONL file (default lab/data/edits.jsonl)")
    ap.add_argument("--cases", default="", help="comma-separated case ids (default: every run golden plan)")
    args = ap.parse_args(argv)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    stats: Dict[str, Any] = {}
    case_ids = [c.strip() for c in args.cases.split(",") if c.strip()] or None
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in generate(args.n, args.seed, case_ids, stats):
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    rate = stats["accepted"] / stats["attempts"] if stats["attempts"] else 0.0
    kinds = {k: f"{stats['kind_applied'][k]}/{stats['kind_applied'][k] + stats['kind_refused'][k]}" for k in KINDS}
    print(
        f"wrote {stats['accepted']} rows to {args.out}: {stats['attempts']} attempts, {rate:.0%} kept "
        f"(refused {stats['refused']}, invariant failed {stats['failed_invariant']}, no change "
        f"{stats['no_change']}, duplicate {stats['duplicate']})",
        file=sys.stderr,
    )
    print(f"edits applied/tried by kind: {kinds}", file=sys.stderr)
    print(f"refusal rules: {dict(stats['rules'].most_common())}", file=sys.stderr)
    return 0 if stats["accepted"] == args.n else 1


if __name__ == "__main__":
    sys.exit(main())
