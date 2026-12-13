"""After the build (plan_engine): the merged invariants, the long-run limits and warnings, and plan_answer.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import copy
import math
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from plan_engine.rules import EPS_M, km, RULES
from plan_engine.sessions import Session
from plan_engine.planners import hms
from plan_engine.weeks import Context, long_floor, long_time_cap, max_long_m, Week
from plan_engine.model import _leaves
from plan_engine.cap import has_race
from plan_engine.checks import _classified


def merged_invariants(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """A rebuilt plan's invariants (rule 1), checked on the whole merged plan: (check_invariants' list, the
    problems only the days up to today cause). A problem the kept days have on their own (the plan cut at
    today: the same text) is history, a warning; any other one is a failure, so the days planned after today
    keep every rule against the kept ones. Rule 4's easy share of today's week is history when the kept days
    alone already miss it and the days after today add no quality session."""
    out: List[Dict[str, Any]] = []
    kept: List[Dict[str, Any]] = []
    for i, new, history in _classified(plan, rules):
        entry = {k: v for k, v in i.items() if k != "problems"}
        if i.get("problems"):
            entry.update(ok=not new, detail="; ".join(new[:5]))
        out.append(entry)
        if history:
            kept.append({"id": i["id"], "detail": "; ".join(history[:5])})
    return out, kept


def run_long_limits(ctx: Context) -> List[Tuple[Optional[float], str]]:
    """The fixed limits of a long run, (metres or None, the words for it), in the order long_held names them."""
    t_cap = long_time_cap(ctx.paces, ctx.rules, ctx.inputs.easy_band_slowdown)
    floor = float(long_floor(ctx))
    return [
        (
            float(max_long_m(ctx)),
            (f"the longest long run the race distance and max_long_km allow ({km(max_long_m(ctx))} km)")
            if has_race(ctx.rules)
            else f"the longest long run a fitness plan and max_long_km allow ({km(max_long_m(ctx))} km)",
        ),
        (
            float(t_cap) if t_cap is not None else None,
            f"the long run's {hms(int(ctx.rules['long_max_s']))[:-3]} cap at the long-run pace "
            f"({km(t_cap) if t_cap is not None else 0} km)",
        ),
        (
            floor,
            f"what the race's run leg needs ({km(floor)} km)"
            if ctx.long_need is not None and floor < float(ctx.longest) - EPS_M
            else f"your longest run of the last {ctx.rules['history_weeks']} weeks ({km(ctx.longest)} km): a long run "
            f"is never shorter than it while the week allows it",
        ),
    ]


def long_share_warning(weeks: Sequence[Week], ctx: Context) -> Optional[Dict[str, Any]]:
    """D-long: a triathlon's run (ctx.long_share_max) whose normal week places its long run over that share of the
    km it placed (the cap reads the week's target: a week that places fewer runs than its km need, its other
    days held by the other sports' sessions, calendar sessions or rest days), the warning long_run_share, or
    None."""
    if ctx.long_share_max is None:
        return None
    most = max(ctx.inputs.long_share, ctx.long_share_max)
    over: List[Tuple[Week, float, float]] = []
    for w in weeks:
        if w.kind != "normal" or w.history:
            continue
        runs = [s for s in w.sessions if s.sport == "run" and s.counts]
        longs = [float(s.distance) for s in runs if s.role == "long"]
        total = math.fsum(float(s.distance) for s in runs)
        if longs and total > 0 and longs[0] > most * total + 300.0:
            over.append((w, longs[0], total))
    if not over:
        return None
    return {
        "id": "long_run_share",
        "dates": [w.start.isoformat() for w, _l, _t in over],
        "detail": (
            f"{len(over)} week(s) have a long run over {most:g} of the week's run km: the week places fewer runs than "
            f"its km need (its other days hold two sessions, a calendar session or a rest day), and the long run is "
            f"sized from the week's target ("
            + "; ".join(f"week {w.number} {km(lg)} of {km(t)} km" for w, lg, t in over[:5])
            + (f" and {len(over) - 5} more" if len(over) > 5 else "")
            + ")"
        ),
    }


def long_held(
    weeks: Sequence[Week],
    sport: str,
    noun: str,
    fmt: Callable[[float], str],
    measure: Callable[[Session], float],
    target_of: Callable[[Week], float],
    limits: Sequence[Tuple[Optional[float], str]],
    least: int,
    tol: float,
    kind_of: Optional[Callable[[Week], str]] = None,
) -> Optional[Dict[str, Any]]:
    """D-long (owner's Claude-app test, 2a/2c): the warning long_held when `sport`'s long session is the same
    (as `fmt` shows it) in `least` or more normal weeks in a row (kind_of: the week's kind on the sport's own
    grid; a deload, taper or B week between them neither breaks nor counts; a normal week without one does), or
    None. It names what holds each such run: the first of `limits` the long session sits at (at it or under it
    by less than `tol`, the session's rounding), else the week's
    volume when that is the same in all of them (the peak ceiling or the ramp: the long session is its share),
    else the share of a week growing by less than the long session's step."""
    kind = kind_of or (lambda w: w.kind)
    runs: List[List[Tuple[Week, float]]] = []
    cur: List[Tuple[Week, float]] = []
    for w in weeks:
        if kind(w) != "normal":
            continue
        longs = [x for x in w.sessions if x.sport == sport and x.role == "long"]
        v = measure(longs[0]) if longs else None
        if v is not None and cur and fmt(cur[-1][1]) == fmt(v):
            cur.append((w, v))
            continue
        if len(cur) >= least:
            runs.append(cur)
        cur = [(w, v)] if v is not None else []
    if len(cur) >= least:
        runs.append(cur)
    if not runs:
        return None
    parts = []
    for run in runs:
        v = run[0][1]
        why = next((text for lim, text in limits if lim is not None and -1e-6 <= lim - v < tol), None)
        if why is None:
            sizes = {fmt(target_of(w)) for w, _v in run}
            one = noun == "ride time"  # the verb's number
            why = (
                f"the week's {noun} {'holds' if one else 'hold'} at {sizes.pop()} in those weeks (the peak "
                f"ceiling or the ramp), and the long session is its share of them"
                if len(sizes) == 1
                else f"its share of weeks whose {noun} {'grows' if one else 'grow'} too little for the next step"
            )
        parts.append(
            f"{fmt(v)} in {len(run)} normal weeks in a row (weeks {run[0][0].number} to {run[-1][0].number}): {why}"
        )
    name = {"run": "long run", "bike": "long ride", "swim": "long swim"}.get(sport, f"long {sport} session")
    return {
        "id": "long_held",
        "dates": [w.start.isoformat() for run in runs for w, _v in run],
        "detail": f"the {name} holds at " + "; at ".join(parts),
    }


def drop_unused_band_warnings(weeks: Sequence[Week], warnings: List[Dict[str, Any]]) -> None:
    """Leave out threshold_anchor_conflict when no planned run has a step in the threshold band (owner's second
    live test: a 5K with quality_per_week 0 warned that a band no session uses was narrowed)."""
    if any(st.band == "threshold" for w in weeks for s in w.sessions if s.is_run for st in _leaves(s.steps)):
        return
    warnings[:] = [x for x in warnings if x.get("id") != "threshold_anchor_conflict"]


def _dedupe(warnings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for w in warnings:
        if w not in out:
            out.append(w)
    return out


def plan_answer(plan: Mapping[str, Any]) -> Dict[str, Any]:
    """The plan without its internal "_check" objects (deep-copied, JSON-ready)."""
    return {k: copy.deepcopy(v) for k, v in plan.items() if k != "_check"}
