"""The multisport planner and coordinator (plan rules v7; since v4, 1.2.0): the plans plan_engine's run planner does not build.

plan_engine.build_plan hands a plan to build_multi() when its A race is not a run or it schedules another sport
than running (plan_engine.multisport). A bike A race goes to plan_ride, which plans its rides (plan_sports "bike";
runs and swims on the Garmin calendar stay fixed sessions: step B); a swim A race goes to plan_swim, which builds
it whole (step C); build_combined coordinates triathlons and plans of several sports (step D). Pure and standard
library only, like plan_engine; plan_bike holds the bike rules and the ride library, plan_ride the bike planner
(its rules are in its docstring), plan_swim the swim planner.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional

import plan_bike as pb  # noqa: F401 - re-exported: code reaches plan_multi.pb
import plan_engine as pe
import plan_ride as pr
import plan_swim

from plan_multi.rules import (
    _check_swim as _check_swim,
    _defaulted as _defaulted,
    _run_speed as _run_speed,
    _swim_pace as _swim_pace,
    check_combined as check_combined,
    check_inputs as check_inputs,
    combined as combined,
    MULTI_RULES as MULTI_RULES,
    MULTI_RULES_TRI_GOAL_S as MULTI_RULES_TRI_GOAL_S,
    PLACE_ORDER as PLACE_ORDER,
    QUALITY_FIELDS as QUALITY_FIELDS,
    QUALITY_NOUN as QUALITY_NOUN,
    QUALITY_OF as QUALITY_OF,
    resolved_quality as resolved_quality,
    sport_b_races as sport_b_races,
    SPORT_INVARIANTS as SPORT_INVARIANTS,
    SPORT_ORDER as SPORT_ORDER,
    sub_inputs as sub_inputs,
    TEXT_SPORT as TEXT_SPORT,
    TEXT_TRI_ONLY as TEXT_TRI_ONLY,
    tri_legs as tri_legs,
    tri_preset_of as tri_preset_of,
)
from plan_multi.layout import (
    _lost_quality_warning as _lost_quality_warning,
    FreeWeek as FreeWeek,
    lay_out_weeks as lay_out_weeks,
    long_pair_allowed as long_pair_allowed,
    MultiLayout as MultiLayout,
    run_first_given as run_first_given,
)
from plan_multi.planners import (
    _brick_session as _brick_session,
    _filtered as _filtered,
    _given_rides_text as _given_rides_text,
    _own_fixed as _own_fixed,
    _planner_weeks as _planner_weeks,
    _run_rules as _run_rules,
    _say_full_run_days as _say_full_run_days,
    _SKELETON_KEYS as _SKELETON_KEYS,
    _turns_text as _turns_text,
    BikePlanner as BikePlanner,
    RunPlanner as RunPlanner,
    SportPlanner as SportPlanner,
    SwimPlanner as SwimPlanner,
)
from plan_multi.cap import (
    _Cut as _Cut,
    MultiPlan as MultiPlan,
)
from plan_multi.facts import (
    _caps_cost_volume as _caps_cost_volume,
    _fewer_text as _fewer_text,
    _fewer_weeks_the_cap_cut as _fewer_weeks_the_cap_cut,
    _flat_swim_weeks as _flat_swim_weeks,
    _given_reduced_warning as _given_reduced_warning,
    _history_hours as _history_hours,
    _layout_warnings as _layout_warnings,
    _own_kept_text as _own_kept_text,
    _planned_totals as _planned_totals,
    _quality_reduced_warnings as _quality_reduced_warnings,
    _recent_hours as _recent_hours,
    _recount_given_reduced as _recount_given_reduced,
    _ride_hard_counts as _ride_hard_counts,
    _ride_short as _ride_short,
    _run_hard_counts as _run_hard_counts,
    _run_room as _run_room,
    _run_snapshot as _run_snapshot,
    _small_ride_weeks as _small_ride_weeks,
    _soft_swim_weeks as _soft_swim_weeks,
    _stored_soft_swims as _stored_soft_swims,
    _swim_hard_counts as _swim_hard_counts,
    _technique_swim_weeks as _technique_swim_weeks,
    CAP_COST_MAX as CAP_COST_MAX,
    CAP_COST_SHARE as CAP_COST_SHARE,
    TRI_EASY_PASSES as TRI_EASY_PASSES,
)
from plan_multi.weeks import (
    _long_pairs as _long_pairs,
    _recorded_km0 as _recorded_km0,
    _session_json as _session_json,
    _swim_shared as _swim_shared,
    _week_json as _week_json,
    held_peak_check as held_peak_check,
    LONG_CHECK_OF as LONG_CHECK_OF,
    LONG_CHECKS as LONG_CHECKS,
    merged_weeks as merged_weeks,
    multi_acwr as multi_acwr,
    multi_feasibility as multi_feasibility,
    multi_race_block as multi_race_block,
    multi_summary as multi_summary,
    sport_feasibility as sport_feasibility,
    tri_long_check as tri_long_check,
    tri_long_limit as tri_long_limit,
    tri_long_ride_need_s as tri_long_ride_need_s,
)
from plan_multi.checks import (
    _edited_days as _edited_days,
    _hard_quality_of as _hard_quality_of,
    _long_min as _long_min,
    _LONG_SHOWN as _LONG_SHOWN,
    _long_small as _long_small,
    _own_week as _own_week,
    _quality_why as _quality_why,
    _run_km as _run_km,
    _says_quality_gone as _says_quality_gone,
    _sessions_on as _sessions_on,
    _week_exempt as _week_exempt,
    hard_days_in_a_row as hard_days_in_a_row,
    long_short_of_race as long_short_of_race,
    multi_long_said as multi_long_said,
    override_sports as override_sports,
    QUALITY_GONE_WARNINGS as QUALITY_GONE_WARNINGS,
    quality_not_kept as quality_not_kept,
    quality_said as quality_said,
    QUALITY_SIZE_WARNINGS as QUALITY_SIZE_WARNINGS,
    QUALITY_WHY as QUALITY_WHY,
    slot_unused as slot_unused,
    UNIT_SPORT as UNIT_SPORT,
)
from plan_multi.invariants import (
    multi_invariants as multi_invariants,
)
from plan_multi.answers import (
    _support_long_day_moved as _support_long_day_moved,
    _support_moved_warning as _support_moved_warning,
    _volume_after_passes as _volume_after_passes,
    blocked_runs as blocked_runs,
    brick_held as brick_held,
    default_long_day_moved as default_long_day_moved,
    fewer_run_days as fewer_run_days,
    long_held_warnings as long_held_warnings,
    LONG_NOUN as LONG_NOUN,
    multi_answer as multi_answer,
    plan_said as plan_said,
    run_split as run_split,
    support_ramp as support_ramp,
    week_numbers_text as week_numbers_text,
)
from plan_multi.overrides import (
    _apply_sport as _apply_sport,
    _plan_problems as _plan_problems,
    _relaxed_of as _relaxed_of,
    _restore as _restore,
    _save as _save,
    _volumes as _volumes,
    apply_overrides as apply_overrides,
)
from plan_multi.build import (
    _build_combined as _build_combined,
    _check_grid as _check_grid,
    _partial_out as _partial_out,
    _support_long_dropped as _support_long_dropped,
    _take_race as _take_race,
    brick_pace_assumption as brick_pace_assumption,
    build_combined as build_combined,
)
from plan_multi.whatif import (
    assess_combined as assess_combined,
    sample_snapshot as sample_snapshot,
    sport_history as sport_history,
    what_if_combined as what_if_combined,
)


def build_multi(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any] = pe.RULES,
    *,
    what_if_runs: bool = True,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """The plan for a bike A race as a JSON-ready dict (plan_engine.build_plan's keys; "_check" holds the objects
    the checks read). born and history: a stored plan rebuilt keeps its week grid, its weeks that ended by today
    and today's rides up to today as stored; the rest is planned from today's numbers around them."""
    check_inputs(inputs)
    if combined(inputs):  # a triathlon or several sports: the coordinator (a rebuild keeps the week grid only)
        plan = build_combined(inputs, snap, rules, born=born, history=history)
        if what_if_runs:  # 1.2: its what-if variants (what_if_combined)
            plan["what_if"] = what_if_combined(inputs, snap, plan, rules, born, history)
        return plan
    if inputs.sport == "swim":  # a swim A race: plan_swim plans it (the same answer shape, "_check" included)
        swim: Dict[str, Any] = plan_swim.build(
            inputs, snap, rules, what_if_runs=what_if_runs, born=born, history=history
        )
        return swim
    del what_if_runs  # a bike plan's what-if variants: plan_engine.what_if_sport (build_plan adds them)
    return pr.build_ride(inputs, snap, rules, born=born, history=history)


def check_plan(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The invariants of a bike or multisport plan built by build_multi (plan_engine.check_invariants' shape)."""
    if "multi" in plan["_check"]:
        return [
            {k: v for k, v in x.items() if k != "problems"}
            for x in multi_invariants(plan["_check"]["multi"], plan["_check"]["weeks"])
        ]
    return pr.check_ride_plan(plan)


def assess_multi(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a bike race: the ride history, the start, the targets, the event's duration and
    the feasibility with the peak week and long ride build_multi would plan (per_sport.bike). A swim race: plan_swim's
    own assessment."""
    check_inputs(inputs)
    if combined(inputs):
        return assess_combined(inputs, snap, rules)
    if inputs.sport == "swim":
        swim: Dict[str, Any] = plan_swim.assess(inputs, snap, rules)
        return swim
    return pr.assess_ride(inputs, snap, rules)


# =============================================================================================================
# Multisport plans (step D): the coordinator
# =============================================================================================================
#
# A plan whose A race is a triathlon, or that schedules more than one sport (a bike race with runs, a run race
# with rides, a triathlon with two or three sports planned). Each sport keeps its own planner (the run planner of
# plan_engine, plan_ride.bike_weeks, plan_swim.swim_weeks): its weekly volumes by the one generic chain, its session
# library, its invariants. The coordinator drives them through one interface (SportPlanner):
#
#  1. one week grid (pe.skeleton: every planner's weeks are the same weeks);
#  2. a week layout per week (plan_tri.week_layout_candidates): the long session of each sport, its quality days
#     and the brick, under the rest days, each sport's days, at most 2 sessions a day, at most 1 hard session a
#     day (a brick's ride and run are one), D5 and nothing hard next to a brick (a triathlon's long ride and long
#     run may still be on adjacent days: plan_tri's long_pair); the previous week's hard days
#     count as fixed on its day -1; the defaults' quality steps down (MULTI_RULES ladder) when a week has no
#     layout, else the plan fails plainly (no_week_layout);
#  3. the planners place their sessions on those days in a fixed order: rides, then the brick runs, then swims,
#     then runs (plan_engine's fill_week), each later planner seeing the earlier ones' sessions as its own fixed
#     sessions (pe.FixedSession(own=True)) and the layout's free days for easy sessions;
#  4. the combined load cap (rule 12) over every sport (combined_cap);
#  5. the invariants: each sport's own loop, then the plan-wide ones (multi_invariants).
#
# Sports not in plan_sports stay on the Garmin calendar as fixed sessions (snap.fixed), as before.
