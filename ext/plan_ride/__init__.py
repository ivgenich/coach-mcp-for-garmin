"""The bike planner (plan rules v7; since v4 step B, 1.2.0): a bike A race's plan, and the rides of a multisport plan.

plan_multi.build_multi hands a bike A race here (build_ride: plan_sports "bike"; runs and swims on the Garmin
calendar stay fixed sessions: step B), and its coordinator (plan_multi.BikePlanner) plans the rides of a triathlon
or of a plan of several sports with bike_weeks. Pure and standard library only, like plan_engine; plan_bike holds
the bike rules and the ride library. Moved out of plan_multi in 1.2.4, unchanged.

A bike plan, by the same fixed rules as a run plan where they apply (docs/training-plan.md, "Plan rules v7"):
 1. the run planner's weeks, phases and deloads (plan_engine.skeleton; week 0, the rest of this week, easy rides);
 2. weekly ride time: s0 = the mean of the last 4 full weeks; +8% per normal week at most on the last normal week
    as placed, never above max(1.3 x the biggest week of the last 8, s0 + 3 h); deload x0.78, taper x0.70 and race
    week x0.45 (pro rata to the race day) of the peak week; under 1 h a week the sport is new: the plan starts at
    1:30 and grows 30 min a normal week (warning sport_new);
 3. the long ride in normal weeks <= min(max(0.45 x the week, the longest ride of the last 8 weeks), the last
    normal week's long ride + 20 min, the event's cap: 4 h under 100 km, 5 h under 150 km, else 6 h, and
    max_long_ride_min); reduced weeks scale it; none within 14 days of the race above 0.80 x the peak long ride;
 4. quality rides by phase (sweet spot, threshold, intervals) inside their dose caps, >= 80% of the time easy;
 5. targets: % FTP, else the watch's cycling heart-rate zones, else none (D1);
 6. placement: the long ride, then the quality rides, no two hard-or-long days touching (a fixed run or ride on the
    calendar that is hard or long counts, a swim does not: D5), with the run planner's fallbacks and warnings;
 8. feasibility from the weeks, the start, the peak week and the long ride against the event's duration;
 9. the invariants checked on the finished plan; 12. the planned all-sport ACWR, ride minutes x the ride load per
    minute (the all-sport rate without one: warning load_rate_fallback), cut like the run planner's.
Step E: B races (plan_bike, the B races block), overrides (plan_sport_overrides), the what-if variants
(plan_engine.what_if_sport, which build_plan adds) and the weekly review in minutes (plan_review). Race pacing
(course_id) stays for running races (check_ride_inputs refuses it).
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional

import plan_bike as pb
import plan_engine as pe

from plan_ride.state import (
    _FALLBACK_TEXT as _FALLBACK_TEXT,
    _start as _start,
    bike_quality as bike_quality,
    BikePlan as BikePlan,
    check_ride_inputs as check_ride_inputs,
    DEFAULT_BIKE_QUALITY as DEFAULT_BIKE_QUALITY,
    default_bike_quality as default_bike_quality,
    DEFAULT_LONG_RIDE_DAY as DEFAULT_LONG_RIDE_DAY,
    DELOAD_LEFTOVER_SAID_S as DELOAD_LEFTOVER_SAID_S,
    EPS_S as EPS_S,
    FEW_RIDE_DAYS as FEW_RIDE_DAYS,
    FEW_RIDE_DAYS_BIKE_QUALITY as FEW_RIDE_DAYS_BIKE_QUALITY,
    long_ride_day as long_ride_day,
    long_ride_weekday as long_ride_weekday,
    planned_s as planned_s,
    ride_days as ride_days,
    RIDE_RULES as RIDE_RULES,
    sw as sw,
)
from plan_ride.targets import (
    base_floor as base_floor,
    count_given as count_given,
    growth_limit as growth_limit,
    history_floor as history_floor,
    late_long_limit as late_long_limit,
    long_cap as long_cap,
    long_room as long_room,
    step_counts as step_counts,
    week_base as week_base,
    week_quality_s as week_quality_s,
)
from plan_ride.fill_easy import (
    _adjacent_ok as _adjacent_ok,
    _easy_rides as _easy_rides,
    _event_long_yields as _event_long_yields,
    _free_ride_day as _free_ride_day,
    b_easy_capped as b_easy_capped,
    b_long_capped as b_long_capped,
    calendar_share as calendar_share,
    tri_leg_need_s as tri_leg_need_s,
    week0 as week0,
    week_credit as week_credit,
)
from plan_ride.fill import (
    _hard_share_ok as _hard_share_ok,
    _long_moved_text as _long_moved_text,
    _say_small_leftover as _say_small_leftover,
    fill_week as fill_week,
    long_day_options as long_day_options,
    place_week as place_week,
    ride_hard_share as ride_hard_share,
)
from plan_ride.cap import (
    _shorter as _shorter,
    acwr_answer as acwr_answer,
    cap_sport as cap_sport,
    easy_floor as easy_floor,
    enforce_acwr as enforce_acwr,
    fewer_reps as fewer_reps,
    long_floor as long_floor,
    RIDE_NAMES as RIDE_NAMES,
    shorter_by as shorter_by,
)
from plan_ride.checks import (
    bike_invariants as bike_invariants,
    feasibility as feasibility,
    stored_ride as stored_ride,
    stored_ride_problems as stored_ride_problems,
    stored_ride_steps as stored_ride_steps,
)
from plan_ride.weeks import (
    _history as _history,
    _say_base_mix as _say_base_mix,
    _say_floor_cut as _say_floor_cut,
    assign_bike_kinds as assign_bike_kinds,
    assign_quality as assign_quality,
    assign_targets_for as assign_targets_for,
    bike_invariants_built as bike_invariants_built,
    bike_ops as bike_ops,
    bike_weeks as bike_weeks,
)
from plan_ride.answers import (
    _ride_min as _ride_min,
    bike_answer as bike_answer,
    bike_long_held as bike_long_held,
    race_block as race_block,
    summary as summary,
    week_json as week_json,
)


# --- the bike halves of plan_multi's entries -----------------------------------------------------------------------


def build_ride(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any] = pe.RULES,
    *,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """The plan for a bike A race (build_multi's, after check_inputs)."""
    bp, all_weeks = bike_weeks(inputs, snap, rules, born=born, history=history)
    return bike_answer(bp, all_weeks)


def check_ride_plan(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The invariants of a bike plan built by build_ride (check_plan's)."""
    bp: BikePlan = plan["_check"]["bike"]
    return [{k: v for k, v in x.items() if k != "problems"} for x in bike_invariants_built(bp, plan["_check"]["weeks"])]


def assess_ride(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a bike race (assess_multi's, after check_inputs): the ride history, the start, the
    targets, the event's duration and the feasibility with the peak week and long ride build_ride would plan
    (per_sport.bike)."""
    bp = _start(snap, inputs, rules)
    missing = list(bp.ctx.missing)
    peak = long_s = None
    n: Optional[int] = None
    try:
        plan = build_ride(inputs, snap, rules)
        peak, long_s = plan["summary"]["peak_min"], plan["summary"]["peak_long_min"]
        n = int(plan["summary"]["weeks"] or 0)
        missing = list(plan["missing"])
    except pe.PlanError as exc:
        missing.append(f"plan: {exc}")
        first = pe.week1_start(snap.today)
        if inputs.race_date > first:
            n = (pe.monday(inputs.race_date) - first).days // 7 + 1
    feas = feasibility(
        bp, n, peak * 60.0 if peak is not None else None, (long_s or 0.0) * 60.0 if peak is not None else None
    )
    rides = list(snap.bike_week_rides) + [0] * max(0, len(snap.bike_week_s) - len(snap.bike_week_rides))
    speed = pb.ride_speed(snap)
    return {
        "kind": "plan_assessment",
        "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs, bp.event_s),
        "weeks_to_race": n,
        "per_sport": {
            pb.SPORT: {
                "history": [{"minutes": pb.minutes(s), "rides": k} for s, k in zip(snap.bike_week_s, rides)],
                "avg_min_4w": pb.minutes(bp.v0_recorded) if snap.bike_week_s else None,
                "longest_ride_8w_min": pb.minutes(bp.longest) if snap.longest_ride_8w_s else None,
                "ride_speed_kmh": round(speed * 3.6, 1) if speed else None,
                "ftp_w": snap.ftp_w,
                "targets": bp.targets.mode,
                "event_minutes": pb.minutes(bp.event_s) if bp.event_s else None,
                "long_ride_cap_min": pb.minutes(bp.cap),
                "projected_peak_min": peak,
                "projected_long_min": long_s,
            }
        },
        "assumptions": bp.assumptions,
        "acwr": snap.acwr,
        "feasibility": feas,
        "missing": sorted(set(missing + feas["missing"])),
    }
