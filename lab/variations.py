"""Varied run-plan base cases from the golden athletes G1-G8 (lab/README.md step 2.1).

A variant keeps one golden athlete's snapshot and changes the rest:

- the calendar: everything (today, race, B races, the recorded history) moves by whole weeks, so weekdays stay
  and the dates the model sees are not always December 2027
- the race: its date (a few weeks earlier or later), its distance (5k, 10k, half, marathon; a custom distance
  for the custom athlete), the goal time (scaled by Riegel, or none)
- the week: rest days, run days (a day in neither is a free day a session may move to), the long-run day and
  the quality sessions a week
- the weekly km: the recorded history scaled up or down
- the B races: kept, dropped, or one run or triathlon B race added in the build

A variant is kept only when build_plan accepts it, every invariant holds on the base plan and the plan length is
within bounds. Seeded and deterministic. A variant is stored as a small JSON spec (case_spec) and rebuilt with
case_from_spec, so the reward in a notebook needs only the spec, the golden file and the engine.

  python3 lab/variations.py --n 20 [--seed 0]     # print one line per variant
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import random
import sys
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import plan_cases as pc
from plan_cases import PlanCase, pe

DISTANCES = ("5k", "10k", "half", "marathon")
CUSTOM_KM = (8.0, 12.0, 15.0, 25.0, 30.0)
# (rest days, run days); a weekday in neither is free: a session may move there
WEEK_PATTERNS: Tuple[Tuple[Tuple[int, ...], Tuple[int, ...]], ...] = (
    ((0, 4), (1, 2, 3, 5, 6)),  # the default: no free day
    ((0, 4), (1, 3, 5, 6)),  # Wednesday free
    ((0, 4), (1, 2, 3, 6)),  # Saturday free
    ((0,), (1, 2, 3, 5, 6)),  # Friday free
    ((0,), (1, 3, 4, 6)),  # Wednesday and Saturday free
    ((4,), (0, 1, 3, 5, 6)),  # Wednesday free, rest Friday
    ((0, 2, 4, 5), (1, 3, 6)),  # three run days (G2)
    ((0, 3), (1, 2, 4, 6)),  # Saturday free, rest Monday and Thursday
    ((0, 4, 5), (1, 2, 3, 6)),  # rest Monday, Friday, Saturday
)
B_KINDS = ("run", "tri_half", "tri_olympic", "tri_sprint")
MIN_WEEKS, MAX_WEEKS = 4, 18
RIEGEL = 1.06


def _days(d: dt.date, n: int) -> dt.date:
    return d + dt.timedelta(days=n)


def shift_snapshot(snap: pe.Snapshot, days: int) -> pe.Snapshot:
    """The snapshot `days` later: every dated record moves with it."""
    if not days:
        return snap
    mv = lambda xs: tuple(dataclasses.replace(x, date=_days(x.date, days)) for x in xs)  # noqa: E731
    return dataclasses.replace(
        snap,
        today=_days(snap.today, days),
        fixed=mv(snap.fixed),
        activity_load=mv(snap.activity_load),
        garmin_load=mv(snap.garmin_load),
        swims=mv(snap.swims),
    )


def scale_snapshot(snap: pe.Snapshot, f: float) -> pe.Snapshot:
    """The recorded volume times f: weekly km, the longest run and the recorded loads (load per minute and the
    acute:chronic ratio stay the same)."""
    if f == 1.0:
        return snap
    acts = tuple(
        dataclasses.replace(
            a,
            seconds=pe.Seconds(round(a.seconds * f, 1)),
            load=round(a.load * f, 1),
            meters=pe.Meters(round(a.meters * f)),
        )
        for a in snap.activity_load
    )
    garmin = tuple(
        dataclasses.replace(g, acute=round(g.acute * f, 1), chronic=round(g.chronic * f, 1)) for g in snap.garmin_load
    )
    longest = None if snap.longest_run_8w_m is None else pe.Meters(round(snap.longest_run_8w_m * f))
    return dataclasses.replace(
        snap,
        week_m=tuple(pe.Meters(round(m * f)) for m in snap.week_m),
        longest_run_8w_m=longest,
        activity_load=acts,
        garmin_load=garmin,
    )


def case_from_spec(spec: Mapping[str, Any], goldens: Optional[Mapping[str, PlanCase]] = None) -> PlanCase:
    """Rebuild a variant from its spec (the inverse of sample_spec)."""
    base = (goldens or pc.load_cases())[spec["base"]]
    snap = shift_snapshot(scale_snapshot(base.snap, float(spec["km_scale"])), int(spec["cal_shift_days"]))
    i = spec["inputs"]
    inputs = dataclasses.replace(
        base.inputs,
        race_date=dt.date.fromisoformat(i["race_date"]),
        race_distance=i["race_distance"],
        distance_m=i["distance_m"],
        goal_time_s=i["goal_time_s"],
        b_races=tuple(pe.BRace(dt.date.fromisoformat(d), k) for d, k in i["b_races"]),
        rest_days=tuple(i["rest_days"]),
        run_days=tuple(i["run_days"]),
        long_run_day=int(i["long_run_day"]),
        quality_per_week=int(i["quality_per_week"]),
        overrides=(),
    )
    return PlanCase(spec["case_id"], inputs, snap, f"variant of {spec['base']}")


def _goal(rng: random.Random, base: pe.PlanInputs, inputs: pe.PlanInputs) -> Optional[int]:
    """The base goal time scaled by Riegel to the new distance (30% of the time no goal), or None when out of the
    engine's bounds."""
    if base.goal_time_s is None or rng.random() < 0.3:
        return None
    t = base.goal_time_s * (float(inputs.race_m) / float(base.race_m)) ** RIEGEL
    t = int(round(t * rng.uniform(0.97, 1.03) / 10.0) * 10)
    lo, hi = pe.goal_bounds(inputs)
    return t if lo <= t <= hi else None


def sample_spec(rng: random.Random, base: PlanCase, case_id: str) -> Dict[str, Any]:
    """Random variant parameters for one golden case (not yet checked by the engine)."""
    cal = 7 * rng.randint(-26, 52)
    race = _days(base.inputs.race_date, cal + 7 * rng.randint(-6, 6))
    if base.inputs.race_distance == "custom":
        dist, dm = ("custom", rng.choice(CUSTOM_KM) * 1000.0) if rng.random() < 0.6 else (rng.choice(DISTANCES), None)
    else:
        dist, dm = (base.inputs.race_distance, None) if rng.random() < 0.4 else (rng.choice(DISTANCES), None)
    rest, run = rng.choice(WEEK_PATTERNS)
    weekend = [d for d in run if d in (5, 6)]
    long_day = rng.choice(weekend) if weekend and rng.random() < 0.9 else rng.choice(run)
    quality = base.inputs.quality_per_week if rng.random() < 0.7 else rng.choice((1, 2))
    b_races: List[Tuple[str, str]] = []
    roll = rng.random()
    if roll < 0.5:
        b_races = [(_days(b.date, cal).isoformat(), b.kind) for b in base.inputs.b_races]
    elif roll < 0.75:
        day = _days(race, -7 * rng.randint(4, 8))
        day = _days(day, (rng.choice((5, 6)) - day.weekday()))  # a Saturday or Sunday that week
        b_races = [(day.isoformat(), rng.choice(B_KINDS))]
    probe = dataclasses.replace(base.inputs, race_distance=dist, distance_m=dm)
    return {
        "case_id": case_id,
        "base": base.case_id,
        "cal_shift_days": cal,
        "km_scale": round(rng.uniform(0.7, 1.4), 2),
        "inputs": {
            "race_date": race.isoformat(),
            "race_distance": dist,
            "distance_m": dm,
            "goal_time_s": _goal(rng, base.inputs, probe),
            "b_races": b_races,
            "rest_days": list(rest),
            "run_days": list(run),
            "long_run_day": long_day,
            "quality_per_week": quality,
        },
    }


def check(case: PlanCase) -> Optional[str]:
    """None when the variant is usable, else why not."""
    try:
        plan = pc.build(case)
    except pe.PlanError as exc:
        return f"PlanError: {exc}"
    if not all(i["ok"] for i in pe.check_invariants(plan)):
        return "invariant"
    if not MIN_WEEKS <= len(plan["weeks"]) <= MAX_WEEKS:
        return "length"
    if sum(1 for w in plan["weeks"] for s in w["sessions"] if s["role"] not in ("race", "b_race")) < 10:
        return "too_few_sessions"
    return None


def generate(
    n: int, seed: int = 0, base_ids: Optional[Sequence[str]] = None, stats: Optional[Dict[str, Any]] = None
) -> Iterator[Tuple[Dict[str, Any], PlanCase]]:
    """Yield n accepted (spec, case) pairs, ids V0000, V0001, ... in order (fewer if 50 * n tries fail)."""
    goldens = pc.load_cases()
    bases = [goldens[b] for b in (base_ids or list(goldens))]
    rng = random.Random(seed)
    st = stats if stats is not None else {}
    st.update(tries=0, kept=0, why={})
    seen = set()
    while st["kept"] < n and st["tries"] < 50 * n:
        st["tries"] += 1
        spec = sample_spec(rng, rng.choice(bases), f"V{st['kept']:04d}")
        ident = repr((spec["base"], spec["cal_shift_days"], spec["km_scale"], sorted(spec["inputs"].items())))
        if ident in seen:
            st["why"]["duplicate"] = st["why"].get("duplicate", 0) + 1
            continue
        seen.add(ident)
        case = case_from_spec(spec, goldens)
        why = check(case)
        if why is not None:
            key = why.split(":")[0] if why.startswith("PlanError") else why
            if why.startswith("PlanError"):
                key = "PlanError: " + why.split(": ", 1)[1][:40]
            st["why"][key] = st["why"].get(key, 0) + 1
            continue
        st["kept"] += 1
        yield spec, case


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    stats: Dict[str, Any] = {}
    for spec, _case in generate(args.n, args.seed, stats=stats):
        i = spec["inputs"]
        print(
            spec["case_id"],
            spec["base"],
            i["race_distance"],
            i["race_date"],
            "rest",
            i["rest_days"],
            "run",
            i["run_days"],
            "long",
            i["long_run_day"],
            "x",
            spec["km_scale"],
            "B",
            i["b_races"],
        )
    print(f"kept {stats['kept']} of {stats['tries']}: {stats['why']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
