"""The ride planner's answer: the race block, the weeks as JSON, the summary and bike_answer."""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Sequence, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sport_overrides as pso

from plan_ride.state import BikePlan, planned_s, sw
from plan_ride.cap import acwr_answer
from plan_ride.checks import feasibility
from plan_ride.weeks import bike_invariants_built, bike_ops


# --- the answer -------------------------------------------------------------------------------------------------


def race_block(inputs: pe.PlanInputs, event_s: Optional[float]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "date": inputs.race_date.isoformat(),
        "sport": inputs.sport,
        "distance": inputs.race_distance,
    }
    if inputs.distance_m is not None:
        out["distance_km"] = round(float(inputs.distance_m) / 1000.0, 3)
    out["goal_time"] = pe.hms(inputs.goal_time_s) if inputs.goal_time_s else None
    out["event_minutes"] = pb.minutes(event_s) if event_s else None
    return out


def week_json(bp: BikePlan, w: pe.Week) -> Dict[str, Any]:
    if w.raw is not None:
        return copy.deepcopy(dict(w.raw))  # a stored week: the caller may change the copy
    race_km = round(float(bp.inputs.distance_m) / 1000.0, 1) if bp.inputs.distance_m else None
    longs = [pb.ride_seconds(s) for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
    return {
        "week": w.number,
        "start": w.start.isoformat(),
        "end": w.end.isoformat(),
        "phase": w.phase,
        "kind": w.kind,
        "target_km": 0.0,
        "planned_km": 0.0,
        "long_km": None,
        "sports": {
            pb.SPORT: {
                "target_min": pb.minutes(sw(w).target),
                "planned_min": pb.minutes(planned_s(w)),
                "long_min": pb.minutes(max(longs)) if longs else None,
            }
        },
        "sessions": [pb.session_json(s, bp.targets, race_km) for s in w.sessions],
    }


def summary(weeks: Sequence[pe.Week]) -> Dict[str, Optional[float]]:
    real = [w for w in weeks if w.kind != "week0"]
    longs = [pb.ride_seconds(s) for w in real for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
    return {
        "peak_km": None,
        "peak_long_km": None,
        "weeks": float(len(real)),
        "peak_min": float(pb.minutes(max((planned_s(w) for w in real), default=0.0))),
        "peak_long_min": float(pb.minutes(max(longs))) if longs else None,
    }


def _ride_min(s: pe.Session) -> int:
    return pb.minutes(pb.ride_seconds(s))


def bike_long_held(bp: BikePlan, weeks: Sequence[pe.Week]) -> Optional[Dict[str, Any]]:
    """The rides' long_held (pe.long_held): the ride's cap, twice a triathlon's bike leg, the longest recent
    ride."""
    limits: List[Tuple[Optional[float], str]] = [
        (bp.cap, f"the long ride's cap ({pb.minutes(bp.cap)} min: the event's, or max_long_ride_min)"),
        (bp.tri_need_s, f"twice the bike leg's estimated duration ({pb.minutes(bp.tri_need_s or 0.0)} min)"),
        (
            bp.longest,
            f"your longest ride of the last {pb.RULES['history_weeks']} weeks ({pb.minutes(bp.longest)} "
            f"min): a long ride is never shorter than it while the week allows it",
        ),
    ]
    return pe.long_held(
        [w for w in weeks if not w.history],
        pb.SPORT,
        "ride time",
        lambda v: f"{pb.minutes(v)} min",
        pb.ride_seconds,
        lambda w: float(sw(w).target),
        limits,
        int(pe.RULES["long_held_weeks"]),
        float(pb.RULES["round_s"]),
    )


def bike_answer(bp: BikePlan, all_weeks: List[pe.Week]) -> Dict[str, Any]:
    """A bike plan's answer (plan_engine.build_plan's keys) from bike_weeks."""
    ctx = bp.ctx
    inputs, snap = bp.inputs, ctx.snapshot
    today = snap.today
    ride_placed = pe.placed_of(pb.SPORT, pb.ride_seconds)
    before = {w.start: ride_placed(w) for w in all_weeks} if inputs.overrides else {}
    long_before = pe.long_of(all_weeks, pb.SPORT, _ride_min) if inputs.overrides else {}
    applied, refused = pso.apply(all_weeks, ctx, bike_ops(bp)) if inputs.overrides else ([], [])  # step E
    pe.volume_after_passes(
        ctx.warnings,
        all_weeks,
        pb.SPORT,
        ride_placed,
        before,
        lambda w: f"{pb.minutes(ride_placed(w))} of {pb.minutes(sw(w).target)} min",
        1.0,
    )
    pe.held_after_passes(ctx.warnings, all_weeks, pb.SPORT, _ride_min, long_before)
    held = bike_long_held(bp, all_weeks)
    if held is not None:
        ctx.warnings.append(held)
    ctx.warnings.extend(pe.calendar_warnings(snap.fixed, all_weeks, inputs, ctx.windows, today))
    week_list = [week_json(bp, w) for w in all_weeks]
    pe.race_sessions_json(week_list, all_weeks, inputs, ctx.load, ctx.rules)
    echo = inputs.echo()
    summ = summary([w for w in all_weeks if not w.history])
    real = [w for w in all_weeks if w.kind != "week0" and not w.history]
    peak_s = max((planned_s(w) for w in real), default=0.0)
    long_s = max((pb.ride_seconds(s) for w in real for s in w.sessions if s.role == "long"), default=0.0)
    feas = feasibility(bp, len([w for w in all_weeks if w.kind != "week0"]), peak_s, long_s)
    acwr = acwr_answer(bp, all_weeks)
    pe.note_missing_load(ctx.load, ctx.missing)
    basis_weeks: Dict[str, Dict[str, Any]] = {
        w.start.isoformat(): {"base_s": sw(w).base}
        for w in all_weeks
        if w.kind == "normal" and (not w.history or sw(w).base > 0)
    }
    for start, caps in pso.basis_caps(all_weeks, pb.SPORT).items():  # plan_review's caps, for the next rebuild
        basis_weeks.setdefault(start, {}).update(caps)
    basis = {
        "born": (ctx.born or today).isoformat(),
        "sport": pb.SPORT,
        "v0_s": bp.v0,
        "v0_raw_s": bp.v0_recorded,
        "longest_s": bp.longest,
        "ceiling_s": bp.ceiling,
        "biggest_s": bp.biggest,
        "weeks": basis_weeks,
    }
    plan: Dict[str, Any] = {
        "kind": "training_plan",
        "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs, bp.event_s),
        "b_races": pe.b_races_answer(ctx.windows),
        "start": {
            "bike_min0": pb.minutes(bp.v0_recorded),
            "longest_ride_8w_min": pb.minutes(bp.longest) if snap.longest_ride_8w_s else None,
            "ftp_w": snap.ftp_w,
            "targets": bp.targets.mode,
        },
        "summary": summ,
        "weeks": week_list,
        "warnings": pe._dedupe(ctx.warnings),
        "feasibility": feas,
        "missing": sorted(set(ctx.missing)),
        "assumptions": bp.assumptions,
        "overrides": {"applied": applied, "refused": refused},
        "acwr": acwr,
        "inputs": echo,
        "content_hash": pe.content_hash(pe.RULES_VERSION, echo, week_list),
        "_check": {"weeks": all_weeks, "ctx": ctx, "bike": bp, "basis": basis},
    }
    inv = bike_invariants_built(bp, all_weeks)
    inv = [{k: v for k, v in x.items() if k != "problems"} for x in inv]
    plan["invariants"] = pe.invariants_answer(inv)
    plan["what_if"] = []
    return plan
