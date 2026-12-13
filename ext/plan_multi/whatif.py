"""What-if, sport history, assess_combined and sample_snapshot of a multisport plan."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_swim

from plan_multi.rules import QUALITY_FIELDS, SPORT_ORDER, resolved_quality, tri_preset_of
from plan_multi.planners import BikePlanner, RunPlanner, SwimPlanner
from plan_multi.cap import MultiPlan
from plan_multi.build import build_combined


# --- what-if for a multisport plan (1.2) ----------------------------------------------------------------------------
#
# The variants: the goal +-5% (+-5 min for a half or a marathon run race, plan_engine.what_if_goal_delta) when the
# race has a goal and its sport's planner reads it (a triathlon's goal_time shapes no session yet, so it has none),
# and per scheduled sport one quality session a week fewer and one more (quality_per_week, bike_quality,
# swim_quality: 0 to 2), each a count the athlete gives (quality_given, so 2 is kept, F5), left out when the
# quality the plan resolves does not change. Each is the whole plan built again with that one input changed; one the planner
# refuses (PlanError) is left out, and so is one whose plan is the base plan again (pe.what_if_unchanged). At most 2 + 2 x 3 builds (a triathlon builds in well under 0.1 s).


def what_if_combined(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    base: Mapping[str, Any],
    rules: Mapping[str, Any] = pe.RULES,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """A multisport plan's what-if variants: [{variant, goal_time, quality {sport: n}, by_sport {sport: {unit,
    peak, peak_long, delta_peak, delta_peak_long}}, verdict, checks_failed, checks_passed, warnings_added,
    warnings_removed, invariants_ok}]."""
    variants: List[Tuple[str, pe.PlanInputs]] = []
    if inputs.goal_time_s and inputs.sport != "tri":
        delta, names = pe.what_if_goal_delta(inputs, rules)
        for sign, name in zip((-1, 1), names):
            variants.append((name, dataclasses.replace(inputs, goal_time_s=inputs.goal_time_s + sign * delta)))
    preset_name = tri_preset_of(inputs, snap) if inputs.sport == "tri" else None
    quality = resolved_quality(inputs, preset_name)
    for sport in SPORT_ORDER:
        if sport not in inputs.sports:
            continue
        for n in (quality[sport] - 1, quality[sport] + 1):
            if not 0 <= n <= 2:
                continue
            # the variant's count is one the athlete would give (quality_given): 2 is kept, not read as the
            # default (F5)
            given = tuple(sorted(set(inputs.quality_given) | {sport}))
            var = (
                dataclasses.replace(inputs, quality_per_week=n, quality_given=given)
                if sport == "run"
                else dataclasses.replace(inputs, bike_quality=n, quality_given=given)
                if sport == "bike"
                else dataclasses.replace(inputs, swim_quality=n, quality_given=given)
            )
            if resolved_quality(var, preset_name) != quality:
                variants.append((f"{QUALITY_FIELDS[sport]}_{n}", var))
    base_ids = {w["id"] for w in base["warnings"]}
    base_by = base["summary"]["by_sport"]
    out: List[Dict[str, Any]] = []
    for name, var in variants:
        try:
            other = pe.build_plan(var, snap, rules, what_if_runs=False, born=born, history=history)
        except pe.PlanError:
            continue
        if pe.what_if_unchanged(base, other):  # 1.2: the base plan again, session for session
            continue
        ids = {w["id"] for w in other["warnings"]}
        by: Dict[str, Any] = {}
        for sport in SPORT_ORDER:
            o_s, b_s = other["summary"]["by_sport"].get(sport), base_by.get(sport)
            if o_s is None or b_s is None:
                continue
            by[sport] = {
                "unit": o_s["unit"],
                "peak": o_s["peak"],
                "peak_long": o_s["peak_long"],
                "delta_peak": round(float(o_s["peak"] or 0) - float(b_s["peak"] or 0), 1),
                "delta_peak_long": round(float(o_s["peak_long"] or 0) - float(b_s["peak_long"] or 0), 1),
            }
        out.append(
            {
                "variant": name,
                "goal_time": pe.hms(var.goal_time_s) if var.goal_time_s else None,
                "quality": resolved_quality(var, preset_name),
                "by_sport": by,
                "verdict": other["feasibility"]["verdict"],
                **pe.checks_changed(base, other),
                "warnings_added": sorted(ids - base_ids),
                "warnings_removed": sorted(base_ids - ids),
                "invariants_ok": other["invariants"]["ok"],
            }
        )
    return out


def sport_history(mp: MultiPlan, sport: str) -> Dict[str, Any]:
    """plan_assess' per_sport numbers of one planned sport beside the plan's own (1.2.0 live test A1, B5: a
    multisport assess gave only the plan's peaks): the recorded weeks, the 4-week average and the longest
    session as the sport's own assess gives them; the run's lactate threshold pace (and Garmin's prediction for
    a run A race), the ride speed, FTP and the event's minutes (a bike race's or a triathlon's bike leg's only), the
    swim threshold."""
    p, snap = mp.planners[sport], mp.snap
    if isinstance(p, RunPlanner):
        rules = p.run_ctx.rules
        recent = list(snap.week_m)[-int(rules["km0_weeks"]) :]
        out: Dict[str, Any] = {
            "history": [{"km": pe.km(m), "runs": r} for m, r in zip(snap.week_m, snap.week_runs)],
            "avg_km_4w": pe.km(sum(recent) / len(recent)) if recent and sum(recent) > 0 else None,
            "longest_run_8w_km": pe.km(snap.longest_run_8w_m) if snap.longest_run_8w_m else None,
            "lt_pace": pe.pace_text(snap.lt_speed_mps) if snap.lt_speed_mps else None,
        }
        if mp.inputs.sport == "run":
            pred = pe.race_prediction(p.inputs, snap)
            out["prediction"] = pe.hms(pred) if pred else None
        return out
    if isinstance(p, BikePlanner):
        bp = p.bp
        rides = list(snap.bike_week_rides) + [0] * max(0, len(snap.bike_week_s) - len(snap.bike_week_rides))
        speed = pb.ride_speed(snap)
        bike: Dict[str, Any] = {
            "history": [{"minutes": pb.minutes(x), "rides": k} for x, k in zip(snap.bike_week_s, rides)],
            "avg_min_4w": pb.minutes(bp.v0_recorded) if snap.bike_week_s else None,
            "longest_ride_8w_min": pb.minutes(bp.longest) if snap.longest_ride_8w_s else None,
            "ride_speed_kmh": round(speed * 3.6, 1) if speed else None,
            "ftp_w": snap.ftp_w,
        }
        if mp.inputs.sport in (pb.SPORT, "tri"):  # a supporting ride's event is the made-up ride, not the race
            bike["event_minutes"] = pb.minutes(bp.event_s) if bp.event_s else None
        return bike
    assert isinstance(p, SwimPlanner)
    week_m, longest, _n = plan_swim.swim_history(snap, p.parts.ctx.rules)
    setup = p.parts.setup
    return {
        "history": [{"m": int(round(m))} for m in week_m],
        "avg_m_4w": int(round(p.parts.start.v0_raw)),
        "longest_swim_8w_m": int(round(longest)) if longest else None,
        "swim_threshold": plan_swim.pace_text(setup.threshold_mps) if setup.threshold_mps else None,
        "swim_threshold_source": setup.threshold_source,
    }


def assess_combined(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a multisport plan: the race, the weeks, per sport the recorded history and start
    (sport_history), the projected peak week and long session (the plan build_combined would build), the
    feasibility."""
    missing: List[str] = []
    per_sport: Dict[str, Any] = {}
    n: Optional[int] = None
    race: Dict[str, Any] = {"date": inputs.race_date.isoformat(), "sport": inputs.sport}
    feas: Dict[str, Any] = {"verdict": "unrealistic", "checks": [], "missing": []}
    assumptions: List[Dict[str, Any]] = []
    try:
        plan = build_combined(inputs, snap, rules)
        race, feas, assumptions = plan["race"], plan["feasibility"], plan["assumptions"]
        n = int(plan["summary"]["weeks"] or 0)
        mp: MultiPlan = plan["_check"]["multi"]
        per_sport = {
            sport: {**sport_history(mp, sport), **entry} if sport in mp.planners else entry
            for sport, entry in plan["summary"]["by_sport"].items()
        }
        missing = list(plan["missing"])
    except pe.PlanError as exc:
        missing.append(f"plan: {exc}")
        first = pe.week1_start(snap.today)
        if inputs.race_date > first:
            n = (pe.monday(inputs.race_date) - first).days // 7 + 1
    return {
        "kind": "plan_assessment",
        "rules_version": pe.RULES_VERSION,
        "race": race,
        "weeks_to_race": n,
        "per_sport": per_sport,
        "assumptions": assumptions,
        "acwr": snap.acwr,
        "feasibility": feas,
        "missing": sorted(set(missing + list(feas.get("missing") or []))),
    }


def sample_snapshot(
    today: dt.date,
    run_km: Sequence[float],
    bike_h: Sequence[float],
    swim_m: Sequence[float],
    *,
    lt_pace_s: Optional[float] = 300.0,
    ftp_w: Optional[int] = 220,
    swim_pace_s: float = 120.0,
    loads: bool = True,
    garmin_gap: float = 0.03,
    fixed: Sequence[pe.FixedSession] = (),
) -> pe.Snapshot:
    """A fictional triathlete for tests: per full week before today's (oldest first) run km (Tue, Thu, Sun 40%),
    ride hours (Wed, Sat 50%) and pool swim metres (Mon, Fri), the LT pace (s per km), FTP and swim pace (s per
    100 m); loads: the activity list's training loads and Garmin's acute/chronic on the check days (the model's
    ratio raised by garmin_gap x chronic). A sport with zeros has no history."""
    n = max(len(run_km), len(bike_h), len(swim_m))
    first = pe.monday(today) - dt.timedelta(days=7 * n)
    acts: List[pe.ActivityLoad] = []
    swims: List[pe.SwimActivity] = []
    for k in range(n):
        start = first + dt.timedelta(days=7 * k)
        run = float(run_km[k]) * 1000.0 if k < len(run_km) else 0.0
        for off, share in ((1, 0.3), (3, 0.3), (6, 0.4)):
            if run > 0:
                m = run * share
                acts.append(
                    pe.ActivityLoad(
                        start + dt.timedelta(days=off),
                        "run",
                        pe.Seconds(m / 2.9),
                        round(m / 2.9 / 60 * 1.6, 1),
                        pe.Meters(m),
                    )
                )
        ride = float(bike_h[k]) * 3600.0 if k < len(bike_h) else 0.0
        for off, share in ((2, 0.5), (5, 0.5)):
            if ride > 0:
                acts.append(
                    pe.ActivityLoad(
                        start + dt.timedelta(days=off),
                        "bike",
                        pe.Seconds(ride * share),
                        round(ride * share / 60 * 1.1, 1),
                        pe.Meters(ride * share * 7.5),
                    )
                )
        swim = float(swim_m[k]) if k < len(swim_m) else 0.0
        for off in (0, 4):
            if swim > 0:
                secs = swim / 2 / 100.0 * swim_pace_s
                swims.append(pe.SwimActivity(start + dt.timedelta(days=off), swim / 2, secs, True, 25.0))
                acts.append(
                    pe.ActivityLoad(
                        start + dt.timedelta(days=off),
                        "swim",
                        pe.Seconds(secs * 1.1),
                        round(secs * 1.1 / 60 * 0.9, 1),
                        pe.Meters(swim / 2),
                    )
                )
    garmin: List[pe.GarminLoad] = []
    if loads:
        daily: Dict[dt.date, float] = {}
        for a in acts:
            daily[a.date] = daily.get(a.date, 0.0) + a.load
        for back in pe.RULES["acwr"]["check_days_ago"]:
            day = today - dt.timedelta(days=int(back))
            acute = sum(daily.get(day - dt.timedelta(days=i), 0.0) for i in range(7))
            chronic = sum(daily.get(day - dt.timedelta(days=i), 0.0) for i in range(28)) / 4
            if chronic > 0:
                garmin.append(pe.GarminLoad(day, round(acute + garmin_gap * chronic, 1), round(chronic, 1)))
    return pe.Snapshot(
        today=today,
        week_m=tuple(pe.Meters(float(x) * 1000.0) for x in run_km),
        week_runs=(3,) * len(run_km),
        longest_run_8w_m=pe.Meters(max(run_km, default=0.0) * 400.0) if any(run_km) else None,
        lt_speed_mps=pe.MetersPerSecond(1000.0 / lt_pace_s) if lt_pace_s else None,
        bike_week_s=tuple(pe.Seconds(h * 3600.0) for h in bike_h),
        bike_week_rides=(2,) * len(bike_h),
        longest_ride_8w_s=pe.Seconds(max(bike_h, default=0.0) * 1800.0) if any(bike_h) else None,
        ftp_w=ftp_w,
        swims=tuple(swims),
        activity_load=tuple(acts) if loads else (),
        garmin_load=tuple(garmin),
        fixed=tuple(fixed),
    )
