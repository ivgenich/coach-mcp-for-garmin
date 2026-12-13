"""The swim planner's answer: the plan as JSON, the summary, feasibility and answer."""

from __future__ import annotations

import copy
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

import plan_engine as pe

from plan_swim.rules import QUALITY_SWIMS, SPORT, YARD_M, swim_rules
from plan_swim.pool import SwimSetup, band, band_text, pace_text
from plan_swim.sessions import swim_seconds
from plan_swim.place import corrected_goal_s, goal_limit, long_held
from plan_swim.week_notes import _leaves
from plan_swim.cap import acwr_answer
from plan_swim.checks import invariants_built
from plan_swim.weeks import _Start, basis_of


def shown_m(swims: Iterable[pe.Session]) -> int:
    """The metres of `swims` as the answer shows them, each whole (a yard pool's 1700 yd swim is 1554 m, 1554.48
    m before rounding): a week's planned metres are what its swims add up to (app test 6d, as shown_km)."""
    return sum(int(round(float(s.distance))) for s in swims)


def summary(weeks: Sequence[pe.Week]) -> Dict[str, Any]:
    real = [w for w in weeks if w.kind != "week0"]
    planned = [shown_m(s for s in w.sessions if s.counts and s.sport == SPORT) for w in real]
    longs = [float(s.distance) for w in real for s in w.sessions if s.role == "long" and s.sport == SPORT]
    return {
        "sport": SPORT,
        "peak_m": int(round(max(planned, default=0.0))),
        "peak_long_m": int(round(max(longs))) if longs else None,
        "weeks": float(len(real)),
    }


def step_json(st: pe.Step, setup: SwimSetup, rules: Mapping[str, Any]) -> Dict[str, Any]:
    if st.kind == "repeat":
        return {"type": "repeat", "times": st.times, "steps": [step_json(c, setup, rules) for c in st.children]}
    out: Dict[str, Any] = {"type": st.kind}
    if st.end == "distance":
        out["distance_m"] = int(round(st.value)) if setup.unit_m == 1.0 else round(st.value, 2)
        if setup.yards:
            out["distance_yd"] = int(round(st.value / YARD_M))
    else:
        out["time_s"] = int(round(st.value))
    b = band(st.band, setup, rules)
    if b is not None:
        out["speed_mps"] = [b[0], b[1]]
        out["pace_100m"] = band_text(b)
        if setup.yards:  # F10: a yard pool's swimmer reads the clock per 100 yd
            out["pace_100yd"] = band_text(b, YARD_M)
    elif st.band and st.band not in ("easy",):
        out["target"] = st.band
    return out


def structure_text(s: pe.Session, setup: SwimSetup, rules: Mapping[str, Any]) -> str:
    unit = setup.unit

    def one(st: pe.Step) -> str:
        if st.kind == "repeat":
            return f"{st.times} x (" + ", ".join(one(c) for c in st.children) + ")"
        if st.end == "time":
            return f"{int(st.value)} s rest"
        what = {"warmup": "warm-up", "cooldown": "cool-down"}.get(st.kind, st.band or "swim")
        if st.band == "race":
            # app test 8d: the race in its own unit, metres (a 1.5 km race in a 25 yd plan read "1640 yd race"),
            # at its pace per 100 m, and in a yard pool per 100 yd beside it
            b = band(st.band, setup, rules)
            pace = band_text(b, 1.0)
            yd = f" ({band_text(b, YARD_M)}/100 yd)" if setup.yards and pace else ""
            return f"{int(round(st.value))} m {what}" + (f" at {pace}/100 m{yd}" if pace else "")
        size = f"{int(round(st.value / setup.unit_m))} {unit}"
        pace = band_text(band(st.band, setup, rules), setup.unit_m)
        return f"{size} {what}" + (f" at {pace}/{setup.pace_per}" if pace else "")

    return ", ".join(one(st) for st in s.steps)


def session_json(s: pe.Session, setup: SwimSetup, rules: Mapping[str, Any]) -> Dict[str, Any]:
    if s.raw is not None:
        return copy.deepcopy(dict(s.raw))  # a stored session: the caller may change the copy
    if s.role == "b_race":
        return pe.b_race_json(s)
    main = next(
        (st for st, _t in _leaves(s.steps) if st.kind == "interval" and st.band in QUALITY_SWIMS + ("race",)), None
    )
    out: Dict[str, Any] = {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": pe.WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "sport": SPORT,
        "km": pe.km(s.distance),
        "m": int(round(s.distance)),
        "minutes": int(round(swim_seconds(s, setup, rules) / 60)),
        "pace": None,
        "pace_100m": band_text(band(main.band, setup, rules)) if main is not None else None,
        "hard_or_long": s.hard_or_long,
        "structure": structure_text(s, setup, rules),
        "steps": [step_json(st, setup, rules) for st in s.steps],
        "rpe": swim_rules(rules)["rpe"].get(s.role),
        "pool": {"length": setup.pool_units, "unit": setup.unit},
    }
    if setup.yards:  # F10: per 100 yd beside per 100 m
        out["pace_100yd"] = band_text(band(main.band, setup, rules), YARD_M) if main is not None else None
    return out


def week_json(w: pe.Week, setup: SwimSetup, rules: Mapping[str, Any]) -> Dict[str, Any]:
    if w.raw is not None:
        return copy.deepcopy(dict(w.raw))  # a stored week: the caller may change the copy
    sw = w.volumes.get(SPORT) or pe.SportWeek()
    swims = [s for s in w.sessions if s.sport == SPORT and s.counts]
    longs = [float(s.distance) for s in swims if s.role == "long"]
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
            SPORT: {
                "unit": "m",
                "target": int(round(sw.target)),
                "planned": shown_m(swims),
                "long": int(round(max(longs))) if longs else None,
            }
        },
        "sessions": [session_json(s, setup, rules) for s in w.sessions],
    }


def race_block(inputs: pe.PlanInputs, setup: Optional[SwimSetup] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "date": inputs.race_date.isoformat(),
        "sport": SPORT,
        "distance": inputs.race_distance,
        "distance_km": round(float(inputs.race_m) / 1000.0, 3),
        "distance_m": int(round(inputs.race_m)),
        "goal_time": pe.hms(inputs.goal_time_s) if inputs.goal_time_s else None,
    }
    if inputs.goal_time_s:
        # app test 8c: the pace the race step uses (the corrected goal's when the goal is out of reach, setup_of);
        # it was the goal's, beside a race step at the corrected goal. The goal's own pace is goal_pace_100m then
        given = float(inputs.race_m) / inputs.goal_time_s
        raced = setup.goal_mps if setup is not None and setup.goal_mps else given
        out["race_pace_100m"] = pace_text(raced)
        if setup is not None and setup.yards:
            out["race_pace_100yd"] = pace_text(raced, YARD_M)
        if abs(raced - given) > 1e-9:
            out["goal_pace_100m"] = pace_text(given)
            if setup is not None and setup.yards:
                out["goal_pace_100yd"] = pace_text(given, YARD_M)
    return out


def feasibility(
    inputs: pe.PlanInputs,
    n_weeks: Optional[int],
    v0: Optional[float],
    peak: Optional[float],
    longest: Optional[float],
    setup: Optional[SwimSetup],
    rules: Mapping[str, Any],
) -> Dict[str, Any]:
    """Checks that warn or fail; never change the plan. verdict feasible | ambitious | unrealistic."""
    f = swim_rules(rules)["feasibility"]
    race = float(inputs.race_m)
    checks: List[Dict[str, Any]] = []
    missing: List[str] = []

    def check(cid: str, level: str, failed: bool, value: Any, limit: Any) -> None:
        checks.append({"id": cid, "level": level, "ok": not failed, "value": value, "limit": limit})

    if n_weeks is not None:
        check("weeks", "fail", n_weeks < int(f["min_weeks"]), n_weeks, int(f["min_weeks"]))
    if v0 is not None:
        lim = int(round(race * float(f["min_v0_of_race"])))
        check("base_m", "warn", v0 < lim, int(round(v0)), lim)
    if peak is not None:
        lim = int(round(race * float(f["min_peak_of_race"])))
        check("peak_m", "warn", peak < lim, int(round(peak)), lim)
    if longest is not None:
        lim = int(round(race * float(f["min_long_of_race"])))
        check("long_swim_m", "warn" if longest > 0 else "fail", longest < lim, int(round(longest)), lim)
    corrected: Optional[int] = None
    if inputs.goal_time_s:
        if setup is not None and setup.threshold_mps:
            limit = goal_limit(race, rules)
            ratio = round((race / inputs.goal_time_s) / setup.threshold_mps, 3)
            check("goal_vs_threshold", "fail", ratio > limit, ratio, limit)
            # 1.2.0 live test A11: a goal out of reach gets the fastest goal goal_vs_threshold accepts, up to the
            # whole minute (as the run's corrected goal); the race step races at it (setup_of)
            corrected = corrected_goal_s(inputs, setup.threshold_mps, rules)
        else:
            missing.append("goal_vs_threshold")
    failed = [c for c in checks if not c["ok"]]
    verdict = "unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible"
    return {
        "verdict": verdict,
        "checks": checks,
        "corrected_goal_s": corrected,
        "corrected_goal": pe.hms(corrected) if corrected else None,
        "missing": missing,
    }


def answer(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any],
    ctx: pe.Context,
    weeks: List[pe.Week],
    start: _Start,
    setup: SwimSetup,
    assumptions: List[Dict[str, Any]],
    refused: List[Dict[str, Any]],
    applied: Sequence[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    held = long_held(ctx, start, weeks)
    if held is not None:
        ctx.warnings.append(held)
    ctx.warnings.extend(pe.calendar_warnings(snap.fixed, weeks, inputs, ctx.windows, snap.today))
    week_list = [week_json(w, setup, rules) for w in weeks]
    pe.race_sessions_json(week_list, weeks, inputs, ctx.load, rules)
    echo = inputs.echo()
    summ = summary(weeks)
    real = [w for w in weeks if w.kind != "week0"]
    feas = feasibility(inputs, len(real), start.v0_raw, summ["peak_m"], summ["peak_long_m"] or 0.0, setup, rules)
    acwr = acwr_answer(weeks, ctx)
    pe.note_missing_load(ctx.load, ctx.missing)
    plan: Dict[str, Any] = {
        "kind": "training_plan",
        "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs, setup),
        "b_races": pe.b_races_answer(ctx.windows),
        "start": {
            "sport": SPORT,
            "swim_m0": int(round(start.v0_raw)),
            "longest_swim_8w_m": int(round(start.longest)) if start.longest else None,
            "swim_threshold": pace_text(setup.threshold_mps) if setup.threshold_mps else None,
            "swim_threshold_source": setup.threshold_source,
            "pool": {"length": setup.pool_units, "unit": setup.unit},
        },
        "summary": summ,
        "weeks": week_list,
        "warnings": pe._dedupe(ctx.warnings),
        "assumptions": assumptions,
        "feasibility": feas,
        "missing": sorted(set(ctx.missing)),
        "overrides": {"applied": list(applied), "refused": refused},
        "acwr": acwr,
        "inputs": echo,
        "content_hash": pe.content_hash(pe.RULES_VERSION, echo, week_list),
        "_check": {
            "weeks": weeks,
            "ctx": ctx,
            "sport": SPORT,
            "invariants": invariants_built,
            "basis": lambda: basis_of(ctx, weeks, start),
        },
    }
    inv = pe.check_invariants(plan, rules)
    plan["invariants"] = pe.invariants_answer(inv)
    plan["what_if"] = []
    return plan
