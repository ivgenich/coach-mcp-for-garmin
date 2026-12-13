"""The training-plan engine (rules v7): a race plan built by fixed, versioned rules.

Pure and standard library only, like daily_status' rules: build_plan(inputs, snapshot) takes the athlete's
numbers (plan_tools reads them from Garmin) and returns the plan as a JSON-ready dict. The same inputs give
the same plan, byte for byte (content_hash). Code decides every number; a chat model only explains them.
docs/training-plan.md ("Plan rules v7") says the rules in words; RULES holds every number (the ACWR and
race-pacing rules are echoed in their blocks of the answer).

What it does (Engine v1, items 1-11 of the plan; rules v2 adds 12 and 13; v3: a cut of 12 never takes a normal
week's long run below the last normal week's; v4: a run A race at any distance from 3 km to the marathon (5k, 10k,
half, marathon or a custom distance, which takes the rules of the nearest of them), each distance with its own
long-run cap, taper, quality mix, dose caps, peak ceiling and feasibility (RULES "by_distance"); marathon and half
plans are the same as in v3):
 1. weeks Monday to Sunday up to the A-race week (week 1 starts the next Monday; week 0 is the rest of this
    week, easy runs only); phases taper / peak / base / build; a stored plan rebuilt (history=...) keeps its
    grid, its weeks that ended and today's days up to today, and plans the rest around them;
 2. weekly km: km0 = mean of the last 4 full weeks; +8% per normal week at most, on the last normal week
    as planned (min(target, what was placed); days lost to blocked dates or fixed sessions do not count);
    never above the peak ceiling max(1.3 x the biggest week of the last 8, km0 + 25 km), held once reached; a
    deload (x0.78 of the last normal week) after every 3 normal weeks, and a B-race block counts as one (the
    deload due just before it is skipped); no make-up after a reduced week; taper x0.70 and race week x0.45 of
    the peak week (as planned), the race itself not counted;
 3. long run in normal weeks <= min(max(0.50 x week km, longest run of the last 8 weeks), 3 h at the slow edge
    of its pace band, the last normal week's long run + 2 km (the first normal week after a gap: + 0), 32 km);
    reduced weeks scale it; no long run within 21 days of the A race is longer than 0.80 x the peak long run,
    so the peak long run is >= 21 days out;
 4. quality by phase with dose caps (threshold <= 10%, intervals <= 8%, marathon pace <= 20% of week km) and
    >= 80% of the week's time easy; strides stay <= 8 x 100 m so daily_status' classifier keeps them easy;
 5. pace bands as fractions of the lactate-threshold speed (no LT speed: steps without targets, "missing");
 6. placement: long run, Q1, Q2 so that no two hard-or-long days touch (fixed calendar sessions, the races
    and the next and previous weeks included), with fallbacks that each warn with dates;
 7. B races: a 4-day mini-taper (x0.6, strides only, each run <= 8 km), the race, then easy recovery (x0.5,
    6 days; 7 and a warning for a full-distance triathlon); a long run 5-13 days before a run or triathlon B
    race and the first long run after any B race <= 0.70 x the peak long run so far (0.60 after a full-distance triathlon, and
    not within 10 days of it: an easy run instead), the km taken off not made up (warning b_race_capped), and
    a held long run shorter than its week's easy runs an easy run instead;
    peak weeks inside a B block become B weeks (warning b_race_in_peak); the A taper never moves;
 8. feasibility (never raises growth to meet a goal) with corrected_goal_s;
 9. check_invariants(): every rule above checked on the finished plan;
10. what_if(): goal +-5 min and a long-run share of 0.35 and 0.45;
11. blocked dates (no run, their share of the week dropped, not spread over other days) and overrides that only move or reduce load;
12. planned all-sport ACWR (v2): each day's load = minutes x the sport's load per minute from the recent
    activity list (fixed calendar sessions count with their own sport); acute = the last 7 days, chronic =
    the last 28 days / 4, as Garmin's. While the model tracks Garmin's reported ratio within 0.15 on the
    history, a day whose planned ratio passes 1.3 has its week's runs cut: first a session shorter, the one
    whose cut is the largest share of its length first (in practice easy runs down to the easy minimum before a
    quality rep or the long run), the long run never below the last normal week's; then an easy run dropped;
    one easy run kept, 80% easy kept; never raised, never below 0.6 x its target; reduce-only overrides never
    cause a cut. A day with nothing left to cut is held and reported; otherwise (not enforced) the ratio is
    only reported, with a warning;
13. race pacing (v2): with a course, per-segment paces for the A race at the goal pace, slower on climbs
    (course_profile's climbs) and the flats faster, so the course takes the goal time.

Units: Meters, Seconds and MetersPerSecond are NewTypes, converted to km, minutes and min/km only in the
answer, so mypy catches a km/m or pace/speed mix-up.

The engine's modules (split by area in 1.4.2, a package since 1.4.3; no rule changed): rules (units, RULES,
PlanError), sessions (steps and sessions), planners (_planner), inputs (the inputs and the snapshot), weeks (weeks,
phases, B windows, Context, long-run limits), paces (goal, predictions, pace bands, context, check_inputs), calendar
(calendar stand-ins), model (the planned ACWR), cap (the load cap), history (a stored plan rebuilt), targets (weekly
targets), fill_parts, place and fill (placement), checks (invariants, long_said, feasibility), overrides, answer
(the answer JSON, the rules on a stored plan), build_core (the build's core), pacing (race pacing), after (the
checks and warnings after the build), samples (selfcheck's data) and whatif (the what-if's parts). This module keeps
build_plan, what_if, what_if_sport, assess and selfcheck (they call build_plan) and re-exports every public name of
the others, so plan_engine.X reaches each of them; a private name (_x) is reached here only when this module, or
code that left it in 1.4.3, uses it, else in its own module.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Tuple

from plan_engine.rules import (
    _floor_m as _floor_m,
    a_an as a_an,
    b_race_blocks as b_race_blocks,
    B_RACE_KINDS as B_RACE_KINDS,
    b_race_runs as b_race_runs,
    B_RACE_SPORTS as B_RACE_SPORTS,
    band_text as band_text,
    DISTANCES as DISTANCES,
    EPS_M as EPS_M,
    FALLBACK_JOG_MPS as FALLBACK_JOG_MPS,
    HARD_ROLES as HARD_ROLES,
    km as km,
    LONG_YIELD_SHARE as LONG_YIELD_SHARE,
    MAX_EASY_BAND_SLOWDOWN as MAX_EASY_BAND_SLOWDOWN,
    Meters as Meters,
    MetersPerSecond as MetersPerSecond,
    monday as monday,
    OVERRIDE_KINDS as OVERRIDE_KINDS,
    pace_text as pace_text,
    PlanError as PlanError,
    PREDICTION_DISTANCES as PREDICTION_DISTANCES,
    QUALITY_ROLES as QUALITY_ROLES,
    RACE_DISTANCES as RACE_DISTANCES,
    REDUCE_ONLY_OVERRIDES as REDUCE_ONLY_OVERRIDES,
    ROLES as ROLES,
    RULES as RULES,
    Seconds as Seconds,
    shown_km as shown_km,
    spacing_group as spacing_group,
    TEXT_B_RACE_KIND as TEXT_B_RACE_KIND,
    week1_start as week1_start,
    WEEKDAYS as WEEKDAYS,
)
from plan_engine.sessions import (
    easy_steps as easy_steps,
    hard_seconds as hard_seconds,
    long_steps as long_steps,
    make_session as make_session,
    Paces as Paces,
    quality_steps as quality_steps,
    quality_work as quality_work,
    Session as Session,
    session_key as session_key,
    session_seconds as session_seconds,
    SESSION_SLOTS as SESSION_SLOTS,
    Step as Step,
    step_distance as step_distance,
    step_seconds as step_seconds,
    strides_steps as strides_steps,
)
from plan_engine.planners import (
    _planner as _planner,
    by_distance as by_distance,
    hms as hms,
    long_run_weekday as long_run_weekday,
    mp_label as mp_label,
    multisport as multisport,
    rules_for as rules_for,
)
from plan_engine.inputs import (
    ActivityLoad as ActivityLoad,
    BRace as BRace,
    Climb as Climb,
    Course as Course,
    FixedSession as FixedSession,
    GarminLoad as GarminLoad,
    Override as Override,
    PlanInputs as PlanInputs,
    Snapshot as Snapshot,
    SwimActivity as SwimActivity,
)
from plan_engine.weeks import (
    _longs as _longs,
    assign_targets_for as assign_targets_for,
    b_first_long_day as b_first_long_day,
    B_KIND_TEXT as B_KIND_TEXT,
    b_last_long as b_last_long,
    b_long_limit as b_long_limit,
    b_long_reason as b_long_reason,
    b_long_ref as b_long_ref,
    b_races_answer as b_races_answer,
    b_window_side as b_window_side,
    b_windows as b_windows,
    BWindow as BWindow,
    Context as Context,
    easy_cap as easy_cap,
    first_long_day_after as first_long_day_after,
    late_full_limit as late_full_limit,
    late_long_limit as late_long_limit,
    long_cap as long_cap,
    long_floor as long_floor,
    long_room as long_room,
    long_step_start as long_step_start,
    long_time_cap as long_time_cap,
    max_long_m as max_long_m,
    NO_DELOAD_BEFORE as NO_DELOAD_BEFORE,
    peak_ceiling as peak_ceiling,
    phase_counts as phase_counts,
    plan_ceiling as plan_ceiling,
    skeleton as skeleton,
    SportWeek as SportWeek,
    Week as Week,
    windows_for as windows_for,
)
from plan_engine.paces import (
    accepted_speed as accepted_speed,
    anchored_bands as anchored_bands,
    check_inputs as check_inputs,
    context as context,
    corrected_goal_s as corrected_goal_s,
    corrected_source as corrected_source,
    goal_bounds as goal_bounds,
    goal_out_of_reach as goal_out_of_reach,
    marathon_pace as marathon_pace,
    plans_mp as plans_mp,
    prediction_speed as prediction_speed,
    RACE_PACE_NAMES as RACE_PACE_NAMES,
    race_pace_sessions as race_pace_sessions,
    race_prediction as race_prediction,
    realistic_goal_s as realistic_goal_s,
    report_out_of_limits as report_out_of_limits,
    riegel_speed as riegel_speed,
    TEXT_QUALITY_GIVEN as TEXT_QUALITY_GIVEN,
    TEXT_SWIM_INPUTS as TEXT_SWIM_INPUTS,
    TEXT_ULTRA as TEXT_ULTRA,
)
from plan_engine.calendar import (
    acwr_calendar_clause as acwr_calendar_clause,
    base_floor as base_floor,
    calendar_counted_problems as calendar_counted_problems,
    calendar_credit as calendar_credit,
    calendar_long as calendar_long,
    CALENDAR_LONG_GAP_DAYS as CALENDAR_LONG_GAP_DAYS,
    CALENDAR_LONG_OF_TARGET as CALENDAR_LONG_OF_TARGET,
    calendar_long_warning as calendar_long_warning,
    calendar_near_warning as calendar_near_warning,
    CALENDAR_NOUN as CALENDAR_NOUN,
    calendar_quality_left as calendar_quality_left,
    calendar_quality_warning as calendar_quality_warning,
    calendar_race_warnings as calendar_race_warnings,
    calendar_rest_day_warnings as calendar_rest_day_warnings,
    CALENDAR_REST_NAMED as CALENDAR_REST_NAMED,
    calendar_stand_ins as calendar_stand_ins,
    calendar_volume as calendar_volume,
    calendar_volume_text as calendar_volume_text,
    calendar_volume_warning as calendar_volume_warning,
    calendar_warnings as calendar_warnings,
    calendar_week as calendar_week,
    CalendarStandIns as CalendarStandIns,
    closed_days as closed_days,
    long_gap as long_gap,
    near_calendar_long as near_calendar_long,
    step_counts as step_counts,
)
from plan_engine.model import (
    _acwr_floor as _acwr_floor,
    _built_m as _built_m,
    _easy_share_ok as _easy_share_ok,
    _fewer_reps as _fewer_reps,
    _leaves as _leaves,
    _planned as _planned,
    _ratio as _ratio,
    acwr_cap_days as acwr_cap_days,
    acwr_long_floor_m as acwr_long_floor_m,
    acwr_on as acwr_on,
    acwr_taken as acwr_taken,
    b_race_minutes as b_race_minutes,
    calendar_credit_of as calendar_credit_of,
    day_loads as day_loads,
    EASY_ROLES as EASY_ROLES,
    easy_share_over as easy_share_over,
    held_after_passes as held_after_passes,
    load_model as load_model,
    LoadModel as LoadModel,
    long_of as long_of,
    placed_of as placed_of,
    QUALITY_MIN_REPS as QUALITY_MIN_REPS,
    race_sessions_json as race_sessions_json,
    run_race_minutes as run_race_minutes,
    session_load as session_load,
    volume_after_passes as volume_after_passes,
)
from plan_engine.cap import (
    _cut_options as _cut_options,
    acwr_answer as acwr_answer,
    acwr_edited_warning as acwr_edited_warning,
    acwr_held as acwr_held,
    acwr_unplanned_warning as acwr_unplanned_warning,
    apply_cut as apply_cut,
    b_race_loads as b_race_loads,
    cap_answer as cap_answer,
    cap_built as cap_built,
    cap_cuts as cap_cuts,
    cap_may_cut as cap_may_cut,
    cap_room as cap_room,
    CapSport as CapSport,
    enforce_acwr as enforce_acwr,
    enforce_cap as enforce_cap,
    has_race as has_race,
    reenforce_acwr as reenforce_acwr,
    run_cap as run_cap,
    run_long_floor as run_long_floor,
    RUN_NAMES as RUN_NAMES,
    run_shorter_by as run_shorter_by,
)
from plan_engine.history import (
    _history_of as _history_of,
    _number as _number,
    _own_keys as _own_keys,
    _rebase as _rebase,
    _same_days as _same_days,
    history_b_races as history_b_races,
    history_session as history_session,
    history_week as history_week,
    plan_basis as plan_basis,
    WEEK_KINDS as WEEK_KINDS,
    with_history_b_races as with_history_b_races,
)
from plan_engine.targets import (
    assign_quality as assign_quality,
    assign_targets as assign_targets,
    hard_quality as hard_quality,
    HOLD_WARNINGS as HOLD_WARNINGS,
    quality_base as quality_base,
    quality_credit as quality_credit,
    stalled_weeks as stalled_weeks,
    week_base as week_base,
)
from plan_engine.fill_parts import (
    _adjacent_ok as _adjacent_ok,
    _cap_at_long_run as _cap_at_long_run,
    _easy_run_count as _easy_run_count,
    _quality_displaced as _quality_displaced,
    _quality_moves as _quality_moves,
    _spread_days as _spread_days,
    b_notes as b_notes,
    blocked_run_warning as blocked_run_warning,
    BLOCKED_RUNS_NAMED as BLOCKED_RUNS_NAMED,
    EASY_STEP_M as EASY_STEP_M,
    first_long_note as first_long_note,
    NOTE_FIRST_LONG as NOTE_FIRST_LONG,
    NOTE_SORE as NOTE_SORE,
    quality_left as quality_left,
    week0 as week0,
)
from plan_engine.place import (
    _FALLBACK_TEXT as _FALLBACK_TEXT,
    _long_moved_text as _long_moved_text,
    long_day_options as long_day_options,
    place_week as place_week,
)
from plan_engine.fill import (
    _cap_week as _cap_week,
    fill_week as fill_week,
)
from plan_engine.checks import (
    _classified as _classified,
    _invariant_problems as _invariant_problems,
    _long_exempt as _long_exempt,
    acwr_cut_names_long as acwr_cut_names_long,
    check_invariants as check_invariants,
    deload_lower_problems as deload_lower_problems,
    edited_week as edited_week,
    feasibility as feasibility,
    LONG_GONE_WARNINGS as LONG_GONE_WARNINGS,
    LONG_NOUN as LONG_NOUN,
    long_rule_small as long_rule_small,
    long_said as long_said,
    over_text as over_text,
    says_long_gone as says_long_gone,
)
from plan_engine.overrides import (
    _refuse as _refuse,
    apply_overrides as apply_overrides,
    checkpoint as checkpoint,
    edit_day as edit_day,
    race_named as race_named,
    race_refusal as race_refusal,
    RACE_SESSION_LIMIT as RACE_SESSION_LIMIT,
    RACE_SESSION_RULE as RACE_SESSION_RULE,
    RELAXED_BY_REDUCING as RELAXED_BY_REDUCING,
    RELAXED_LABELS as RELAXED_LABELS,
    relaxed_set as relaxed_set,
    relaxed_warnings as relaxed_warnings,
)
from plan_engine.answer import (
    _stored_bands as _stored_bands,
    b_race_json as b_race_json,
    b_windows_of_answer as b_windows_of_answer,
    content_hash as content_hash,
    invariants_answer as invariants_answer,
    leg_pace_label as leg_pace_label,
    LEG_PACE_LABELS as LEG_PACE_LABELS,
    long_step_chain as long_step_chain,
    LongWeek as LongWeek,
    note_missing_load as note_missing_load,
    race_block as race_block,
    session_json as session_json,
    step_json as step_json,
    stored_race_day as stored_race_day,
    stored_run_hard as stored_run_hard,
    stored_run_problems as stored_run_problems,
    stored_run_steps as stored_run_steps,
    stored_sessions as stored_sessions,
    stored_steps as stored_steps,
    stored_weeks as stored_weeks,
    structure_text as structure_text,
    summary as summary,
    week_json as week_json,
)
from plan_engine.build_core import (
    _build_core as _build_core,
    _capacity as _capacity,
    _clean_week as _clean_week,
    _fill_current as _fill_current,
    _review_cap as _review_cap,
    _without_calendar as _without_calendar,
    q1_strides_after_cuts as q1_strides_after_cuts,
    run_split_warnings as run_split_warnings,
    week_numbers_text as week_numbers_text,
)
from plan_engine.pacing import (
    race_pacing as race_pacing,
)
from plan_engine.after import (
    _dedupe as _dedupe,
    drop_unused_band_warnings as drop_unused_band_warnings,
    long_held as long_held,
    long_share_warning as long_share_warning,
    merged_invariants as merged_invariants,
    plan_answer as plan_answer,
    run_long_limits as run_long_limits,
)
from plan_engine.samples import (
    sample_loads as sample_loads,
    sample_snapshot as sample_snapshot,
)
from plan_engine.whatif import (
    _sport_goal_bounds as _sport_goal_bounds,
    _sport_quality as _sport_quality,
    checks_changed as checks_changed,
    what_if_goal_delta as what_if_goal_delta,
    WHAT_IF_SPORT_UNITS as WHAT_IF_SPORT_UNITS,
    what_if_unchanged as what_if_unchanged,
)

RULES_VERSION = 7


def build_plan(
    inputs: PlanInputs,
    snap: Snapshot,
    rules: Mapping[str, Any] = RULES,
    *,
    what_if_runs: bool = True,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """The plan for `inputs` on `snap` as a JSON-ready dict. Raises PlanError for inputs it cannot plan from.
    The "_check" key holds the objects check_invariants() reads; plan_answer() drops it. born: the day an
    existing plan was first built (it keeps that plan's week grid, see _build_core); None for a new plan.
    history: that plan's stored version (its answer, with plan_basis under "basis"): its weeks that ended by
    today and today's sessions up to today are kept as stored and the rest is planned around them (rule 1);
    its B races up to today still count (rule 7); the merged plan is checked whole, and a rule only the kept
    days break is a warning (history_rule), not a failed invariant."""
    if inputs.goal != "race":  # 1.2.2: a fitness plan (plan_fitness: the coordinator under its own rules)
        return _planner("fitness").build(inputs, snap, rules, what_if_runs=what_if_runs, born=born, history=history)
    if multisport(inputs):
        plan_multi = _planner("multi")
        multi = plan_multi.build_multi(inputs, snap, rules, what_if_runs=what_if_runs, born=born, history=history)
        if what_if_runs and inputs.sport in WHAT_IF_SPORT_UNITS and not plan_multi.combined(inputs):
            # v4 step E: a bike or swim plan's variants (a plan of several sports gets what_if_combined in build_multi)
            multi["what_if"] = what_if_sport(inputs, snap, multi, rules, born, history)
        return multi
    rules = rules_for(rules, inputs)
    engine_inputs = inputs
    if history is not None:
        past_b = history_b_races(history, snap.today, inputs)
        if past_b:
            engine_inputs = dataclasses.replace(
                inputs, b_races=tuple(sorted(inputs.b_races + past_b, key=lambda b: b.date))
            )
    weeks, ctx = _build_core(engine_inputs, snap, rules, born, history)
    run_placed = placed_of("run", lambda s: float(s.distance))
    before = {w.start: run_placed(w) for w in weeks} if inputs.overrides else {}
    long_before = long_of(weeks, "run", lambda s: km(s.distance)) if inputs.overrides else {}
    applied, refused = apply_overrides(weeks, ctx)
    q1_strides_after_cuts(weeks, ctx)  # an applied move can make the cap drop a strides run too
    b_notes(weeks, ctx)
    # the week's km as its sessions show them (shown_km, as planned_km): km(run_placed) summed the metres first,
    # so the clause could say 0.1 km off the week's planned_km (fuzz of the warning-number checker, round 5)
    volume_after_passes(
        ctx.warnings,
        weeks,
        "run",
        run_placed,
        before,
        lambda w: f"{shown_km(s for s in w.sessions if s.counts and s.key.endswith('-run'))} of {km(w.target)} km",
        1.0,
    )
    held_after_passes(ctx.warnings, weeks, "run", lambda s: km(s.distance), long_before)
    paces = ctx.paces
    if inputs.easy_band_slowdown:
        # Stage 4 (plan_review A4): the easy and long runs keep their planned distances, only their pace band
        # (and so their minutes) is slower in the answer and the workouts; every rule above ran on the plan's bands,
        # but the long run's time cap (long_time_cap) on the slower band's slow edge.
        paces = Paces(
            ctx.paces.lt, ctx.paces.mp, rules, inputs.easy_band_slowdown, ctx.paces.anchored, ctx.paces.mp_estimate
        )
        paces.mp_label = ctx.paces.mp_label
        report_out_of_limits(paces, ctx.warnings, ctx.missing)
    week_list = [week_json(w, paces) for w in weeks]
    race_sessions_json(week_list, weeks, inputs, ctx.load, rules, run_race_minutes(inputs, snap, ctx.rules))
    echo = inputs.echo()
    summ = summary(weeks)
    real = [w for w in weeks if w.kind != "week0"]
    feas = feasibility(inputs, snap, len(real), summ["peak_km"], summ["peak_long_km"] or 0.0, km(ctx.km0), rules)
    long_check = next((c for c in feas["checks"] if c["id"] == "long_run_km"), None)
    long_cuts = sorted(
        ((op[3], op[1], op[2]) for w in real for op in w.acwr_ops.values() if op[0] == "long" and op[2] < op[1]),
        key=lambda x: x[0],
    )
    if long_check is not None and not long_check["ok"] and long_cuts:
        ctx.warnings.append(
            {
                "id": "long_run_acwr_cut",
                "dates": [d.isoformat() for d, _w, _n in long_cuts],
                "detail": f"the longest planned long run is {long_check['value']} km, under the "
                f"{long_check['limit']} km {a_an(inputs.race_distance)} plan should reach; the "
                f"ratio cap shortened long runs ("
                + ", ".join(f"{d.isoformat()} {km(was)} -> {km(now)} km" for d, was, now in long_cuts)
                + ")",
            }
        )
    acwr = acwr_answer(weeks, ctx)
    pacing = race_pacing(inputs, snap, rules, ctx.warnings)
    held = long_held(
        [w for w in weeks if not w.history],
        "run",
        "km",
        lambda m: f"{km(m)} km",
        lambda x: float(x.distance),
        lambda w: float(w.target),
        run_long_limits(ctx),
        int(rules["long_held_weeks"]),
        100.0,
    )
    if held is not None:
        ctx.warnings.append(held)
    ctx.warnings.extend(blocked_run_warning(weeks))
    ctx.warnings.extend(calendar_warnings(snap.fixed, weeks, inputs, ctx.windows, snap.today))
    drop_unused_band_warnings(weeks, ctx.warnings)
    note_missing_load(ctx.load, ctx.missing)
    plan: Dict[str, Any] = {
        "kind": "training_plan",
        "rules_version": RULES_VERSION,
        "race": race_block(inputs, paces),
        "b_races": b_races_answer(ctx.windows),
        "start": {
            "km0": km(ctx.km0),
            "longest_run_8w_km": km(ctx.longest) if snap.longest_run_8w_m else None,
            "lt_pace": pace_text(snap.lt_speed_mps) if snap.lt_speed_mps else None,
        },
        "summary": summ,
        "weeks": week_list,
        "warnings": _dedupe(ctx.warnings),
        "feasibility": feas,
        "missing": sorted(set(ctx.missing)),
        "overrides": {"applied": applied, "refused": refused},
        "acwr": acwr,
        "inputs": echo,
        "content_hash": content_hash(RULES_VERSION, echo, week_list),
        "_check": {"weeks": weeks, "ctx": ctx},
    }
    if pacing is not None:
        plan["race_pacing"] = pacing
    kept: List[Dict[str, Any]] = []
    if history is None:
        inv = check_invariants(plan, rules)
    else:
        inv, kept = merged_invariants(plan, rules)
    plan["invariants"] = invariants_answer(inv)
    if kept:
        plan["invariants"]["history"] = kept
        plan["warnings"] = _dedupe(
            plan["warnings"]
            + [
                {
                    "id": "history_rule",
                    "dates": [],
                    "detail": f"{k['id']}: {k['detail']} (days up to today, kept as "
                    f"they were; the days after them keep the rule)",
                }
                for k in kept
            ]
        )
    if what_if_runs:
        plan["what_if"] = what_if(inputs, snap, plan, rules, born, history)
    return plan


# --- what-if (Engine v1 item 10) ------------------------------------------------------------------------------


def what_if(
    inputs: PlanInputs,
    snap: Snapshot,
    base: Mapping[str, Any],
    rules: Mapping[str, Any] = RULES,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    variants: List[Tuple[str, PlanInputs]] = []
    delta, names = what_if_goal_delta(inputs, rules)
    if inputs.goal_time_s:
        lo, hi = goal_bounds(inputs, rules)
        for sign, name in zip((-1, 1), names):
            g = inputs.goal_time_s + sign * delta
            if lo <= g <= hi:
                variants.append((name, dataclasses.replace(inputs, goal_time_s=g)))
    for share in rules["what_if"]["long_shares"]:
        variants.append((f"long_share_{share:.2f}", dataclasses.replace(inputs, long_share=float(share))))
    base_ids = {w["id"] for w in base["warnings"]}
    out = []
    for name, var in variants:
        other = build_plan(var, snap, rules, what_if_runs=False, born=born, history=history)
        ids = {w["id"] for w in other["warnings"]}
        bs, os_ = base["summary"], other["summary"]
        out.append(
            {
                "variant": name,
                "goal_time": hms(var.goal_time_s) if var.goal_time_s else None,
                "long_share": var.long_share,
                "peak_km": os_["peak_km"],
                "peak_long_km": os_["peak_long_km"],
                "delta_peak_km": round((os_["peak_km"] or 0) - (bs["peak_km"] or 0), 1),
                "delta_peak_long_km": round((os_["peak_long_km"] or 0) - (bs["peak_long_km"] or 0), 1),
                "verdict": other["feasibility"]["verdict"],
                **checks_changed(base, other),
                "warnings_added": sorted(ids - base_ids),
                "warnings_removed": sorted(base_ids - ids),
                "invariants_ok": other["invariants"]["ok"],
            }
        )
    return out


# --- what-if for a bike or swim A race (v4 step E) -------------------------------------------------------------
#
# The run's variants are its goal +-5 min (5% for a 5K, 10K or custom race) and a long-run share of 0.35 and 0.45.
# A bike or swim plan takes no long_share (its long session's share is a fixed rule of its sport), so its variants
# are the goal +-5% (the goal is the event's duration, as for a custom run) when a goal is given, and one quality
# session a week fewer and one more (bike_quality, swim_quality: 0 to 2). Each variant is the whole plan built
# again with that one input changed; one the planner refuses (PlanError) is left out, and so is one whose plan is the
# base plan again (what_if_unchanged, 1.2). Volume in the sport's unit: minutes for a ride, metres for a swim.


def what_if_sport(
    inputs: PlanInputs,
    snap: Snapshot,
    base: Mapping[str, Any],
    rules: Mapping[str, Any] = RULES,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """A bike or swim plan's what-if variants: [{variant, goal_time, quality, unit, peak, peak_long, delta_peak,
    delta_peak_long, verdict, checks_failed, checks_passed, warnings_added, warnings_removed, invariants_ok}]."""
    unit, peak_key, long_key = WHAT_IF_SPORT_UNITS[inputs.sport]
    variants: List[Tuple[str, PlanInputs]] = []
    delta, names = what_if_goal_delta(inputs, rules)
    if inputs.goal_time_s:
        lo, hi = _sport_goal_bounds(inputs)
        for sign, name in zip((-1, 1), names):
            g = inputs.goal_time_s + sign * delta
            if lo <= g <= hi:
                variants.append((name, dataclasses.replace(inputs, goal_time_s=g)))
    field, quality = _sport_quality(inputs)
    for n in (quality - 1, quality + 1):
        if 0 <= n <= 2:
            var = (
                dataclasses.replace(inputs, swim_quality=n)
                if field == "swim_quality"
                else dataclasses.replace(inputs, bike_quality=n)
            )
            variants.append((f"{field}_{n}", var))
    base_ids = {w["id"] for w in base["warnings"]}
    bs = base["summary"]
    out = []
    for name, var in variants:
        try:
            other = build_plan(var, snap, rules, what_if_runs=False, born=born, history=history)
        except PlanError:
            continue
        if what_if_unchanged(base, other):
            continue
        ids = {w["id"] for w in other["warnings"]}
        os_ = other["summary"]
        out.append(
            {
                "variant": name,
                "goal_time": hms(var.goal_time_s) if var.goal_time_s else None,
                "quality": _sport_quality(var)[1],
                "unit": unit,
                "peak": os_.get(peak_key),
                "peak_long": os_.get(long_key),
                "delta_peak": round(float(os_.get(peak_key) or 0) - float(bs.get(peak_key) or 0), 1),
                "delta_peak_long": round(float(os_.get(long_key) or 0) - float(bs.get(long_key) or 0), 1),
                "verdict": other["feasibility"]["verdict"],
                **checks_changed(base, other),
                "warnings_added": sorted(ids - base_ids),
                "warnings_removed": sorted(base_ids - ids),
                "invariants_ok": other["invariants"]["ok"],
            }
        )
    return out


# --- assess (plan_assess) --------------------------------------------------------------------------------------


def assess(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any] = RULES) -> Dict[str, Any]:
    """plan_assess' numbers: the history, the start values and the feasibility of the goal (with the peak
    and longest run the engine would plan), and what is missing."""
    if inputs.goal != "race":  # 1.2.2: a fitness plan (plan_fitness)
        return _planner("fitness").assess(inputs, snap, rules)
    if multisport(inputs):
        return _planner("multi").assess_multi(inputs, snap, rules)
    check_inputs(inputs)
    weeks_m = list(snap.week_m)
    recent = weeks_m[-int(rules["km0_weeks"]) :]
    km0 = km(sum(recent) / len(recent)) if recent and sum(recent) > 0 else None
    peak = longest = None
    n: Optional[int] = None
    missing: List[str] = []
    try:
        plan = build_plan(inputs, snap, rules, what_if_runs=False)
        peak, longest = plan["summary"]["peak_km"], plan["summary"]["peak_long_km"]
        n = int(plan["summary"]["weeks"] or 0)
        missing = list(plan["missing"])
    except PlanError as exc:
        missing.append(f"plan: {exc}")
        first = week1_start(snap.today)
        if inputs.race_date > first:
            n = (monday(inputs.race_date) - first).days // 7 + 1
    feas = feasibility(inputs, snap, n, peak, (longest or 0.0) if peak is not None else None, km0, rules)
    pred = race_prediction(inputs, snap)
    if snap.vo2max is None:  # live test A17: answered as null, and not listed missing
        missing.append("vo2max")
    return {
        "kind": "plan_assessment",
        "rules_version": RULES_VERSION,
        "race": race_block(inputs),
        "weeks_to_race": n,
        "history": [{"km": km(m), "runs": r} for m, r in zip(weeks_m, snap.week_runs)],
        "avg_km_4w": km0,
        "longest_run_8w_km": km(snap.longest_run_8w_m) if snap.longest_run_8w_m else None,
        "lt_speed_mps": round(snap.lt_speed_mps, 3) if snap.lt_speed_mps else None,
        "lt_pace": pace_text(snap.lt_speed_mps) if snap.lt_speed_mps else None,
        "vo2max": snap.vo2max,
        "prediction": hms(pred) if pred else None,
        "prediction_s": pred,
        "acwr": snap.acwr,
        "projected_peak_km": peak,
        "projected_long_km": longest,
        "feasibility": feas,
        "missing": sorted(set(missing + feas["missing"])),
    }


# --- selfcheck -------------------------------------------------------------------------------------------------


def selfcheck() -> None:
    """A sample plan (marathon with a B race) builds, is deterministic and passes every invariant."""
    inputs = PlanInputs(
        race_date=dt.date(2028, 2, 25),
        goal_time_s=3 * 3600 + 52 * 60,
        b_races=(BRace(dt.date(2028, 1, 28), "tri_half"),),
    )
    a = build_plan(inputs, sample_snapshot(), what_if_runs=False)
    b = build_plan(inputs, sample_snapshot(), what_if_runs=False)
    if a["content_hash"] != b["content_hash"]:
        raise RuntimeError("plan_engine: the same inputs gave two plans")
    if not a["invariants"]["ok"]:
        raise RuntimeError(
            "plan_engine: the sample plan fails " + ", ".join(i["id"] for i in a["invariants"]["failed"])
        )
