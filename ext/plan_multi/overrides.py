"""Overrides in a multisport plan: each routed to the planner of its sport, then the plan-wide rules."""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_sport_overrides as pso
import plan_swim

from plan_multi.planners import BikePlanner, RunPlanner, SportPlanner, SwimPlanner, _planner_weeks
from plan_multi.cap import MultiPlan
from plan_multi.weeks import merged_weeks
from plan_multi.checks import _LONG_SHOWN, _sessions_on, override_sports
from plan_multi.invariants import multi_invariants


# --- overrides in a multisport plan (1.2) --------------------------------------------------------------------------
#
# The same eight kinds as a single-sport plan, each routed to the planner of its sport (plan_engine.apply_overrides
# for the runs, plan_sport_overrides for the rides and swims) with that planner's own checks and unit (km, minutes,
# m). Then the plan-wide rules (multi_invariants: two sessions and one hard session a day, D5, the bricks, the B
# races, the combined load cap) and every sport's weekly volume and long session: an edit that adds a problem or
# raises any of them is undone and refused, so an override only ever moves a session within its week or reduces.
#
# Its sport: the override's sport; else the session its key names; else its unit (km a run, minutes a ride, m a
# swim); else what the day holds: easy {date} takes the day's hard or long session and cap_long {date} its long
# session (one hard session a day at most, so there is one), cap_km {date} the day's only session; rest {date}
# rests every sport that day (a brick's run with its ride) and swap {date, date_b} swaps every sport's sessions of
# the two days; long_run_day moves the runs' long run. Otherwise (several sports that day, cap_week_km with
# neither sport nor unit) it is refused: sport_required.


def _apply_sport(p: SportPlanner, o: pe.Override) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Override `o` on one sport's planner, by that sport's own rules (applied, refused)."""
    ctx = p.ctx
    assert ctx is not None
    saved = ctx.inputs
    ctx.inputs = dataclasses.replace(saved, overrides=(o,))
    try:
        if isinstance(p, RunPlanner):
            return pe.apply_overrides(p.weeks, p.run_ctx, relaxed=False)
        if isinstance(p, BikePlanner):
            return pso.apply(p.weeks, p.bp.ctx, pr.bike_ops(p.bp), relaxed=False)
        assert isinstance(p, SwimPlanner)
        return pso.apply(p.parts.weeks, p.parts.ctx, plan_swim.swim_ops(p.parts.ctx, p.parts.start), relaxed=False)
    finally:
        ctx.inputs = saved


def _relaxed_of(p: SportPlanner) -> Tuple[Set[Tuple[str, str]], float]:
    """One sport's override_relaxed problems on the plan as it is (plan_engine.relaxed_set, plan_sport_overrides.
    relaxed_set) and its easy share."""
    if isinstance(p, RunPlanner):
        return pe.relaxed_set(p.weeks, p.run_ctx), float(p.run_ctx.rules["easy_share_min"])
    if isinstance(p, BikePlanner):
        ops = pr.bike_ops(p.bp)
    else:
        assert isinstance(p, SwimPlanner)
        ops = plan_swim.swim_ops(p.parts.ctx, p.parts.start)
    return pso.relaxed_set(_planner_weeks(p), ops), ops.easy_share_min


def _save(mp: MultiPlan) -> Dict[str, Any]:
    weeks = []
    for p in mp.planners.values():
        for w in _planner_weeks(p):
            weeks.append(
                (w, copy.deepcopy(w.sessions), w.acwr_from, w.acwr_held, copy.deepcopy(w.acwr_ops), w.acwr_first)
            )
    ctxs = [
        (p.ctx, dict(p.ctx.cap_as), dict(p.ctx.cap_ghosts), len(p.ctx.warnings), list(p.ctx.applied_overrides))
        for p in mp.planners.values()
        if p.ctx is not None
    ]
    return {
        "weeks": weeks,
        "ctxs": ctxs,
        "bricks": list(mp.bricks),
        "ghosts": list(mp.brick_ghosts),
        "held": list(mp.held),
    }


def _restore(mp: MultiPlan, saved: Mapping[str, Any]) -> None:
    for w, sessions, a_from, a_held, a_ops, a_first in saved["weeks"]:
        w.sessions, w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = sessions, a_from, a_held, a_ops, a_first
    for ctx, cap_as, ghosts, n_warn, applied in saved["ctxs"]:
        ctx.cap_as, ctx.cap_ghosts, ctx.applied_overrides = cap_as, ghosts, applied
        del ctx.warnings[n_warn:]
    mp.bricks, mp.brick_ghosts, mp.held = saved["bricks"], saved["ghosts"], saved["held"]


def _plan_problems(mp: MultiPlan) -> Set[Tuple[str, str]]:
    """(rule, problem) of every failing rule of the plan as it stands, and each day the load cap holds."""
    inv = multi_invariants(mp, merged_weeks(mp))
    out = {(i["id"], str(p)) for i in inv if not i["ok"] for p in (i.get("problems") or [i["detail"]])}
    return out | {("acwr_cap", f"{d.isoformat()}: above the limit with nothing left to cut") for d, _r in mp.held}


def _volumes(mp: MultiPlan) -> Dict[Tuple[str, dt.date, str], float]:
    """Each sport's planned volume and longest long session per week (its unit), and each week's brick minutes."""
    out: Dict[Tuple[str, dt.date, str], float] = {}
    for sport, p in mp.planners.items():
        for w in p.weeks:
            mine = [s for s in w.sessions if s.sport == sport and s.counts and not s.history]
            out[(sport, w.start, "week")] = math.fsum(p.measure(s) for s in mine)
            out[(sport, w.start, "long")] = max((p.measure(s) for s in mine if s.role == "long"), default=0.0)
    for b in mp.bricks:
        key = ("brick", pe.monday(b.date), "week")
        out[key] = out.get(key, 0.0) + pb.ride_seconds(b)
    return out


def apply_overrides(mp: MultiPlan) -> None:
    """The inputs' overrides on the finished multisport plan, one at a time and in order (mp.applied, mp.refused,
    mp.applied_overrides). Then each sport's warning override_relaxed, once, on the final plan (live test A12)."""
    base = (
        {sport: _relaxed_of(p)[0] for sport, p in mp.planners.items()}
        if any(o.kind in pe.REDUCE_ONLY_OVERRIDES for o in mp.inputs.overrides)
        else {}
    )
    reduced: Dict[str, List[Tuple[pe.Override, Optional[dt.date], Set[Tuple[str, str]]]]] = {}
    running = {sport: set(b) for sport, b in base.items()}  # each sport's relaxed problems after the edits so far
    mp.before_edits = {
        sport: {w.start: pe.placed_of(p.sport, p.measure)(w) for w in _planner_weeks(p)}
        for sport, p in mp.planners.items()
    }
    mp.before_long = {
        sport: pe.long_of(_planner_weeks(p), sport, _LONG_SHOWN[sport])
        for sport, p in mp.planners.items()
        if sport in _LONG_SHOWN and mp.inputs.overrides
    }
    for o in mp.inputs.overrides:
        sports, why = override_sports(mp, o)
        if why is not None:
            mp.refused.append(pe._refuse(o, *why))
            continue
        was = {s.key: (w, s) for p in mp.planners.values() for w in _planner_weeks(p) for s in w.sessions}
        bricks = [b for b in mp.bricks if o.kind == "rest" and b.date == o.date and o.sport in (None, "bike", "run")]
        if (
            o.kind == "rest"
            and o.sport == "run"
            and bricks
            and not any(sp == "run" for sp, _s in _sessions_on(mp, bricks[0].date))
        ):
            sports = []  # the day's run is the brick's: it goes alone
        saved = _save(mp)
        before = _plan_problems(mp)
        volumes = _volumes(mp)
        refusal: Optional[Dict[str, Any]] = None
        for sport in sports:
            _ok, no = _apply_sport(mp.planners[sport], o)
            if no:
                refusal = no[0]
                break
        if refusal is None:
            for b in bricks:  # a rested ride takes its brick run along (the load cap still counts it as built)
                mp.bricks.remove(b)
                mp.brick_ghosts.append(b)
            if o.kind not in pe.REDUCE_ONLY_OVERRIDES:  # a moved session: the load cap again (it only cuts)
                mp.held = []
                mp.combined_cap(mp.grid)
            new = sorted(_plan_problems(mp) - before)
            raised = sorted(k for k, v in _volumes(mp).items() if v > volumes.get(k, 0.0) + 1e-6)
            if new:
                rule = new[0][0]
                refusal = pe._refuse(o, rule, "; ".join([p for r, p in new if r == rule][:5]), "the plan's rules")
            elif raised:
                sport, start, what = raised[0]
                refusal = pe._refuse(
                    o,
                    "raises_load",
                    f"{sport} {what} of the week of {start.isoformat()}",
                    "never above the plan as built",
                )
        if refusal is not None:
            _restore(mp, saved)
            mp.refused.append(refusal)
            continue
        mp.applied.append(o.echo())
        mp.applied_overrides.append(o)
        for sport in running:
            # owner's second live test (N3): what this edit added, so override_relaxed names its own
            cur = _relaxed_of(mp.planners[sport])[0]
            if o.kind in pe.REDUCE_ONLY_OVERRIDES and sport in sports:
                reduced.setdefault(sport, []).append((o, pe.edit_day(o, was), cur - running[sport]))
            running[sport] = cur
    for sport, edits in reduced.items():
        p = mp.planners[sport]
        assert p.ctx is not None
        now, share = _relaxed_of(p)
        p.ctx.warnings.extend(pe.relaxed_warnings(edits, _planner_weeks(p), base[sport], now, share))
