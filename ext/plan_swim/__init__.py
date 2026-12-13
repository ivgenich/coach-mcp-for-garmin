"""The swim planner (plan rules v7; since v4 step C, 1.2.0): a plan to a swim A race, built by fixed, versioned rules.

Pure and standard library only, like plan_engine. plan_multi.build_multi hands a swim A race here; the answer has
the run plan's shape (plan_engine.build_plan), and docs/training-plan.md ("Plan rules v4", the swim part) says the
rules in words. SWIM_RULES holds every number.

- Volume in metres per week; the start is the mean of the last 4 full weeks of swims (every recorded swim, pool
  and open water); the weeks, phases, deloads, B weeks, taper and race week are the run plan's (skeleton) with the
  run's growth, deload, taper and race-week factors (plan_engine.assign_targets_for). A swimmer under min_v0_m
  starts at start_v0_m and grows by new_step_m a week (warning sport_new). Peak ceiling: the larger of 1.3 x the
  biggest week of the last 8 and the start + 6 km, at most 4 x the race distance (never under the start).
- The long swim (one continuous swim): in a normal week at most the larger of 0.40 x the week and the longest
  swim of the last 8 weeks, the last normal week's long swim + 400 m, the race distance x 1.1 (a supporting
  swim: the longest recent swim x 1.1, at least 1500 m) and 4200 m (and max_long_swim_m); none under 1500 m. Reduced weeks scale the peak long swim; within 14 days of the race no long
  swim above 0.80 x the peak one.
- Sessions (in the pool's unit: a 25 yd pool's sets are in yards, their steps in metres, as Garmin takes them,
  status_common.step_distance_m): easy 4-8 x 200 (x 400 in a big week); technique: drills (50s) and 100s;
  threshold 8-15 x 100 at the threshold pace (down to 6 x 100 when the dose cap holds fewer), 10-15 s rest; intervals 8-12 x 100 (or x 50 in a small week)
  faster than threshold, 20 s rest; long continuous; warm-up and cool-down around each set.
- Threshold pace (estimate_threshold): the median of the three fastest paces per 100 m (moving time) of the pool
  swims of 800 m or more in the last 8 weeks, x 0.97, labelled an estimate (assumption swim_threshold_estimated);
  fewer than two such swims: no threshold ("swim_threshold" in missing; sessions carry distance, structure and
  RPE only). The swim_threshold input overrides it. Open-water swims count toward the volume, not the pace.
- Hard-day spacing (D5): a hard or long swim never on the day after or before another hard or long swim (the
  plan's, a fixed calendar swim, the A race); runs and rides do not count against swims.
- Load cap (rule 12): a swim's minutes (from the threshold, else the recent mean swim speed) x the swim load per
  minute (else the all-sport one, warning load_rate_fallback); cuts take an easy swim shorter (not under 1500 m),
  a quality swim's easy part or one rep, the long swim (not under the last normal week's), then drop an easy swim,
  never the week under 0.6 x its target.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional

import plan_engine as pe
import plan_sport_overrides as pso

from plan_swim.rules import (
    EASY_SWIMS as EASY_SWIMS,
    EPS as EPS,
    QUALITY_SWIMS as QUALITY_SWIMS,
    SPEC as SPEC,
    SPORT as SPORT,
    SWIM_RULES as SWIM_RULES,
    swim_rules as swim_rules,
    TEXT_NO_SWIM_DAY as TEXT_NO_SWIM_DAY,
    YARD_M as YARD_M,
)
from plan_swim.pool import (
    band as band,
    band_text as band_text,
    check_inputs as check_inputs,
    common_pool as common_pool,
    estimate_threshold as estimate_threshold,
    goal_bounds as goal_bounds,
    mean_speed as mean_speed,
    pace_text as pace_text,
    setup_of_ctx as setup_of_ctx,
    speed as speed,
    swim_history as swim_history,
    SwimSetup as SwimSetup,
)
from plan_swim.sessions import (
    _m as _m,
    _pick as _pick,
    _rest as _rest,
    _st as _st,
    _units as _units,
    _wrap as _wrap,
    build_session as build_session,
    easy_steps as easy_steps,
    long_steps as long_steps,
    make_swim as make_swim,
    quality_steps as quality_steps,
    race_session as race_session,
    session_m as session_m,
    step_seconds as step_seconds,
    swim_seconds as swim_seconds,
    technique_steps as technique_steps,
)
from plan_swim.place import (
    _fixed_swim as _fixed_swim,
    _LAYOUT_WORDS as _LAYOUT_WORDS,
    _race_sessions as _race_sessions,
    _window as _window,
    calendar_swims_text as calendar_swims_text,
    corrected_goal_s as corrected_goal_s,
    deload_long_m as deload_long_m,
    easy_cap_m as easy_cap_m,
    fixed_hard_swim as fixed_hard_swim,
    free_long_day as free_long_day,
    goal_limit as goal_limit,
    hard_days as hard_days,
    kinds_by_week as kinds_by_week,
    layout_long_text as layout_long_text,
    long_cap_m as long_cap_m,
    long_cap_terms as long_cap_terms,
    long_day_options as long_day_options,
    long_held as long_held,
    long_limit as long_limit,
    open_day as open_day,
    planned_long_day as planned_long_day,
    quality_kinds as quality_kinds,
    support_long_cap_m as support_long_cap_m,
    supporting as supporting,
    swim_day_refusal as swim_day_refusal,
    swimmable as swimmable,
    week_cap_m as week_cap_m,
)
from plan_swim.week_notes import (
    _check_short_week as _check_short_week,
    _hard_share_ok as _hard_share_ok,
    _keep_easy_share as _keep_easy_share,
    _leaves as _leaves,
    _say_days_taken as _say_days_taken,
    _say_short_week as _say_short_week,
    _window_sizes as _window_sizes,
    blocked_share as blocked_share,
    calendar_share as calendar_share,
    last_long_m as last_long_m,
    week0 as week0,
    week_hard_m as week_hard_m,
    window_shares as window_shares,
)
from plan_swim.fill import (
    _close_week as _close_week,
    fill_week as fill_week,
)
from plan_swim.cap import (
    _shorter as _shorter,
    acwr_answer as acwr_answer,
    cap_sport as cap_sport,
    enforce as enforce,
    load_model as load_model,
    long_floor as long_floor,
    session_load as session_load,
    shorter_by as shorter_by,
)
from plan_swim.checks import (
    _rebanded as _rebanded,
    invariant_problems as invariant_problems,
    invariants_built as invariants_built,
    stored_swim as stored_swim,
    stored_swim_problems as stored_swim_problems,
    stored_swim_steps as stored_swim_steps,
    stored_swims as stored_swims,
)
from plan_swim.weeks import (
    _history_weeks as _history_weeks,
    _Start as _Start,
    _start as _start,
    basis_of as basis_of,
    ceiling_cap_m as ceiling_cap_m,
    peak_capped_text as peak_capped_text,
    setup_of as setup_of,
    swim_ops as swim_ops,
    swim_weeks as swim_weeks,
    SwimParts as SwimParts,
)
from plan_swim.answers import (
    answer as answer,
    feasibility as feasibility,
    race_block as race_block,
    session_json as session_json,
    shown_m as shown_m,
    step_json as step_json,
    structure_text as structure_text,
    summary as summary,
    week_json as week_json,
)


def build(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any] = pe.RULES,
    *,
    what_if_runs: bool = True,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """The swim plan for `inputs` on `snap` (plan_engine.build_plan's answer shape). born and history as there: a
    rebuilt plan keeps its week grid, its stored weeks that ended by today and today's swims up to today, and its
    volume chain goes on from its stored start (basis)."""
    check_inputs(inputs, rules)
    parts = swim_weeks(inputs, snap, rules, born=born, history=history)
    del what_if_runs
    swim_placed = pe.placed_of(SPORT, lambda s: float(s.distance))
    before = {w.start: swim_placed(w) for w in parts.weeks} if inputs.overrides else {}
    applied, refused = (
        pso.apply(parts.weeks, parts.ctx, swim_ops(parts.ctx, parts.start)) if inputs.overrides else ([], [])
    )
    pe.volume_after_passes(
        parts.ctx.warnings,
        parts.weeks,
        SPORT,
        swim_placed,
        before,
        lambda w: (
            f"{int(round(swim_placed(w)))} of {int(round(float((w.volumes.get(SPORT) or pe.SportWeek()).target)))} m"
        ),
        0.5,
    )
    return answer(
        inputs, snap, rules, parts.ctx, parts.weeks, parts.start, parts.setup, parts.assumptions, refused, applied
    )


# --- assess -----------------------------------------------------------------------------------------------------


def assess(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess for a swim A race: the swim history, the start values, the threshold pace and the feasibility
    of the goal with the peak week and long swim the plan would reach."""
    check_inputs(inputs, rules)
    week_m, longest, _n = swim_history(snap, rules)
    recent = week_m[-int(swim_rules(rules)["v0_weeks"]) :]
    v0 = math.fsum(recent) / len(recent) if recent else 0.0
    missing: List[str] = []
    peak = long_m = None
    n: Optional[int] = None
    setup: Optional[SwimSetup] = None
    try:
        plan = build(inputs, snap, rules, what_if_runs=False)
        peak, long_m = plan["summary"]["peak_m"], plan["summary"]["peak_long_m"]
        n = int(plan["summary"]["weeks"] or 0)
        missing = list(plan["missing"])
        setup = plan["_check"]["ctx"].swim
    except pe.PlanError as exc:
        missing.append(f"plan: {exc}")
        first = pe.week1_start(snap.today)
        if inputs.race_date > first:
            n = (pe.monday(inputs.race_date) - first).days // 7 + 1
    feas = feasibility(inputs, n, v0, peak, (long_m or 0.0) if peak is not None else None, setup, rules)
    return {
        "kind": "plan_assessment",
        "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs),
        "weeks_to_race": n,
        "history": [{"m": int(round(m))} for m in week_m],
        "avg_m_4w": int(round(v0)),
        "longest_swim_8w_m": int(round(longest)) if longest else None,
        "swim_threshold": pace_text(setup.threshold_mps) if setup is not None and setup.threshold_mps else None,
        "swim_threshold_source": setup.threshold_source if setup is not None else None,
        "projected_peak_m": peak,
        "projected_long_m": long_m,
        "feasibility": feas,
        "missing": sorted(set(missing + feas["missing"])),
    }
