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

The engine's modules (1.4.2: split from this file by area, no rule changed): plan_engine_core (units, RULES, the
inputs, steps and sessions, _planner), plan_engine_weeks (weeks, phases, B windows, Context, long-run limits),
plan_engine_paces (goal, predictions, pace bands, context, check_inputs), plan_engine_calendar (calendar stand-ins),
plan_engine_load (the planned ACWR and the load cap), plan_engine_history (a stored plan rebuilt),
plan_engine_targets (weekly targets), plan_engine_fill (placement), plan_engine_checks (invariants, long_said,
feasibility), plan_engine_overrides (overrides), plan_engine_answer (the answer JSON, the rules on a stored plan).
This module keeps the rest (build_plan, what-if, assess, selfcheck) and re-exports every public name of the others,
so plan_engine.X reaches each of them; a private name (_x) is reached here only when this module uses it, else in
its own module.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import math
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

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
    _longs,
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
    _history_of,
    _number as _number,
    _own_keys,
    _rebase,
    _same_days,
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
    _classified,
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

RULES_VERSION = 7


def _fill_current(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int], carried: Sequence[Session]) -> None:
    """A rebuilt plan's current week (rule 1): the stored days up to today stay. The week is planned as first
    planned; when its own days up to today are the carried ones, its later days stay as planned. Else the days
    after today are planned again around the carried ones (fill_week(carried=...)) from the week's target less
    the larger of the carried km and the km the week as planned had on those days (nothing made up)."""
    today = ctx.snapshot.today
    hard_before, n_warnings, index_before = set(hard), len(ctx.warnings), dict(index)
    fill_week(w, ctx, hard, index)
    _review_cap(w, ctx)
    mine = [s for s in w.sessions if s.date <= today]
    if _same_days(mine, carried):
        w.sessions = sorted(list(carried) + [s for s in w.sessions if s.date > today], key=lambda s: (s.date, s.key))
    else:
        del ctx.warnings[n_warnings:]
        hard.clear()
        hard.update(hard_before | {s.date for s in carried if s.hard_or_long})
        index.clear()
        index.update(index_before)
        past_m = max(
            sum(float(s.distance) for s in carried if s.counts), sum(float(s.distance) for s in mine if s.counts)
        )
        opens = ctx.opens_after
        ctx.opens_after = today
        try:
            fill_week(w, ctx, hard, index, carried=carried, past_m=past_m)
        finally:
            ctx.opens_after = opens
        _review_cap(w, ctx, carried)
    _own_keys(w, ctx)


def _review_cap(w: Week, ctx: Context, frozen: Sequence[Session] = ()) -> None:
    """plan_review's accepted cap of a rebuilt week (Week.review_cap): its days after the review day are cut
    to it as the review cut them (_cap_week, the order plan_review's cap follows); review_cut: the metres it
    took off, which count as planned (the weeks after grow from the week at its cut size)."""
    w.review_cut = 0.0
    if w.review_cap is None:
        return
    before = sum(s.distance for s in w.sessions if s.counts)
    keep = list(frozen) + [s for s in w.sessions if w.review_from is not None and s.date <= w.review_from]
    _cap_week(w, w.review_cap, ctx, keep)
    w.review_cut = max(0.0, before - sum(s.distance for s in w.sessions if s.counts))


def _build_core(
    inputs: PlanInputs,
    snap: Snapshot,
    rules: Mapping[str, Any],
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
    layout: Optional[Any] = None,
) -> Tuple[List[Week], Context]:
    ctx = context(inputs, snap, rules)
    if layout is None and history is None and float(ctx.km0) < float(ctx.rules["easy_min_km"]) * 1000.0:
        # V2-F4 (1.2.2): the weekly targets grow from km0, and a week under the shortest run the plan plans
        # holds no run at all: every week planned 0 km and growth_cap failed (a preview with no commit token).
        # Refused in plain words, as a history of no runs is (a plan of several sports starts such a runner as a
        # new one: plan_multi._run_snapshot)
        raise PlanError(
            f"under {ctx.rules['easy_min_km']:g} km of running a week in the last "
            f"{ctx.rules['km0_weeks']} weeks ({km(ctx.km0)} km), so the plan has no starting volume: "
            f"its shortest run is {ctx.rules['easy_min_km']:g} km"
        )
    if layout is not None:  # v4 multisport: plan_multi's week layout, ceiling and combined load cap
        ctx.layout = layout
        if getattr(layout, "preset", None) is not None:  # D-long: a triathlon's run leg
            # what the race needs: the leg, at least the smallest long run of its distance (feasibility
            # min_long_km: a sprint's 5 km leg 8 km), at most max_long_m and the long run's time cap (a 70.3
            # 21.1 km; a full about 30 km, the marathon's 32 km or the 3-hour cap at the long-run pace)
            t_cap = long_time_cap(ctx.paces, ctx.rules, inputs.easy_band_slowdown)
            own = float(ctx.rules["feasibility"][inputs.rules_distance]["min_long_km"]) * 1000.0
            ctx.long_need = Meters(
                min(
                    [max(float(inputs.distance_m or 0.0), own), float(max_long_m(ctx))]
                    + ([float(t_cap)] if t_cap is not None else [])
                )
            )
            ctx.long_share_max = float(rules["tri_long_share_max"])
        cap = layout.ceiling_cap("run")
        if cap is not None:
            ceiling, biggest = plan_ceiling(ctx)
            if float(cap) < float(ceiling):  # 1.2.0 app test: the capped warning says what holds the runs
                ctx.ceiling_note = getattr(layout, "ceiling_notes", {}).get("run")
            ctx.ceiling = (Meters(max(float(ctx.km0), min(float(ceiling), float(cap)))), biggest)
    today = snap.today
    # An existing plan first built on `born` keeps its week grid once its week 1 has begun: the weeks, phases,
    # deloads and quality kinds of the plan built then. This week is planned as a week of that grid (not a
    # week 0) from where it was first planned; the weeks before it are history and are not planned again.
    first = week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= monday(today)
    ctx.born = min(born, today) if born is not None else today
    weeks, windows, warnings = skeleton(inputs, today, rules, first=first if anchored else None)
    ctx.windows = windows
    ctx.warnings.extend(warnings)
    assign_quality(weeks, ctx)
    past: List[Week] = []
    carried: List[Session] = []
    if history is not None:
        # The stored version (rule 1): its weeks that ended by today are history, kept whole, and the volume
        # chain, rule 3's step and rule 7's references go on from them; today's week keeps its stored days up
        # to today and plans only the days after today around them; the merged plan is checked whole.
        h = _history_of(history, today, inputs)
        ctx.rebuilt = True
        past, carried, ctx.keys_after = h.weeks, h.carried, h.keys_after
        for s in carried + [s for w in past for s in w.sessions]:
            # the stored km are rounded to 0.1: the metres the steps give at this plan's paces when they round
            # to the same km (a timed recovery's metres come from the pace)
            if s.counts and s.steps:
                exact = Meters(round(sum(step_distance(st, ctx.paces) for st in s.steps), 0))
                if km(exact) == km(s.distance):
                    s.distance = exact
        _rebase(ctx, history, h)
        raw_basis = history.get("basis")
        if not (isinstance(raw_basis, Mapping) and _number(raw_basis.get("km0_m"))):
            ctx.stored_targets, ctx.derive_until = h.targets, h.reviewed
    if born is not None and anchored:
        weeks = [w for w in weeks if w.end > today]
        ctx.opens_after = max(min(born, today), monday(today) - dt.timedelta(days=1))
    if history is not None:
        for w in past + weeks:  # a past week keeps it too (rule 4 counts its room from it)
            w.review_cap, w.review_from = h.caps.get(w.start, (None, None))
    past = [w for w in past if not weeks or w.start < weeks[0].start]
    hard: Set[dt.date] = {s.date for w in past for s in w.sessions if s.hard_or_long}
    index: Dict[str, int] = {}
    w0 = None if anchored else week0(ctx)
    held = bool(weeks) and weeks[0].start <= today  # a planned week holds today
    if carried and not held and (w0 is None or w0.start != monday(today)):
        w0 = Week(0, monday(today), "base", "week0")  # carried days with no planned week left to hold them
    all_weeks = sorted(past + ([w0] if w0 is not None else []) + weeks, key=lambda w: w.start)
    ctx.all_weeks = all_weeks
    if w0 is not None and carried and not held:
        w0.sessions = sorted(carried + [s for s in w0.sessions if s.date > today], key=lambda s: (s.date, s.key))
        w0.target = Meters(sum(s.distance for s in w0.sessions if s.counts))
        _own_keys(w0, ctx)
        hard |= {s.date for s in carried if s.hard_or_long}
    ctx.load = load_model(snap, ctx)
    if layout is not None:  # the coordinator caps the load of every sport together (plan_multi.combined_cap)
        ctx.load.enforced = False
    if w0 is not None:
        enforce_acwr(w0, ctx)

    def place(w: Week) -> None:
        if w.history:
            return
        if history is not None and held and w is weeks[0]:
            _fill_current(w, ctx, hard, index, carried)
        else:
            fill_week(w, ctx, hard, index)
            _review_cap(w, ctx)

    assign_targets(
        [w for w in past if w.kind != "week0"] + weeks,
        ctx,
        place,
        lambda w: _capacity(w, ctx, hard, index),
        lambda w: _clean_week(w, ctx, hard, index),
    )
    ctx.built_longs = _longs(all_weeks, ctx)
    if history is not None:
        # the plan is built: from here on (overrides, invariants) no day up to today is a run day of it
        ctx.opens_after = today
    reenforce_acwr(all_weeks, ctx)  # item 12: the days after a week before the next week's first run
    q1_strides_after_cuts(all_weeks, ctx)
    if layout is None:  # a plan of several sports says them after its coordinator's cuts (plan_multi.run_split)
        ctx.warnings.extend(run_split_warnings(all_weeks, ctx))
    return all_weeks, ctx


def week_numbers_text(numbers: Sequence[int]) -> str:
    """Week numbers as a warning says them: "week 4", "weeks 1-3, 5 and 7"."""
    spans: List[List[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    parts = [str(a) if a == b else f"{a}-{b}" for a, b in spans]
    said = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"week{'s' if len(spans) > 1 or spans[0][0] != spans[0][1] else ''} {said}"


def run_split_warnings(weeks: Sequence[Week], ctx: Context) -> List[Dict[str, Any]]:
    """Rules v7 (1.2.4), every plan with runs but a triathlon (G2's base deload: a 7.6 km strides run beside a
    7.5 km long run, its third run day empty and unsaid; G17's deload 6.6 km beside 6.4 km): a plan of runs from
    _build_core, a run on a week layout from plan_multi.run_split. fewer_run_days names the weeks whose easy km
    are on fewer runs than their free run days, as each run would be under the easy minimum
    (Week.easy_runs_merged; a triathlon's has its own, plan_multi.fewer_run_days, which names these weeks beside
    its fewer, longer runs). easy_longer_than_long names the weeks with an easy or strides run longer than their
    long run, which could not take the excess within its own caps (_cap_at_long_run) or was cut after (rule 7,
    the load cap): the week's km stay on the easy runs."""
    out: List[Dict[str, Any]] = []
    merged = [w for w in weeks if w.easy_runs_merged and not w.history]
    if merged:
        out.append(
            {
                "id": "fewer_run_days",
                "dates": [w.start.isoformat() for w in merged],
                "detail": (
                    f"{len(merged)} week(s) plan fewer easy runs than their free run days would hold "
                    f"({week_numbers_text([w.number for w in merged])}): split over every free run day the easy runs would "
                    f"be under the {float(ctx.rules['easy_min_km']):g} km easy minimum, so the same km are on fewer run "
                    f"days; the long run and the quality runs stay as they are"
                ),
            }
        )
    over: List[Tuple[Week, float, float]] = []
    for w in weeks:
        longs = [float(s.distance) for s in w.sessions if s.role == "long" and s.is_run]
        easy = [float(s.distance) for s in w.sessions if s.role in EASY_ROLES and s.is_run]
        if not w.history and longs and easy and max(easy) > max(longs) + EPS_M:
            over.append((w, max(easy), max(longs)))
    if over:
        # rule 7 only in a plan with a B race (a fitness plan's texts name no race)
        caps = "rule 3, rule 7 around a B race" if ctx.windows else "rule 3"
        out.append(
            {
                "id": "easy_longer_than_long",
                "dates": [w.start.isoformat() for w, _e, _l in over],
                "detail": (
                    f"{len(over)} week(s) plan an easy or strides run longer than the long run ("
                    + "; ".join(f"week {w.number}: {km(e)} km, the long run {km(lg)} km" for w, e, lg in over)
                    + f"): the long run is at its own caps ({caps}) or the load cap cut it, so the week's km stay on the "
                    "easy runs"
                ),
            }
        )
    return out


def q1_strides_after_cuts(weeks: Sequence[Week], ctx: Context) -> None:
    """q1_to_strides names a strides run the plan has: a week whose strides run the ACWR cap dropped (item 12,
    after fill_week said so) and that has none left says q1_dropped instead."""
    for w in weeks:
        cut = any(op[0] == "strides" and float(op[2]) <= 0 for op in w.acwr_ops.values())
        if not cut or any(s.role == "strides" for s in w.sessions):
            continue
        dates = [w.start.isoformat(), w.end.isoformat()]
        for k, warning in enumerate(ctx.warnings):
            if warning["id"] == "q1_to_strides" and warning.get("dates") == dates:
                ctx.warnings[k] = {"id": "q1_dropped", "dates": dates, "detail": _FALLBACK_TEXT["q1_dropped"]}


def _capacity(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int]) -> Tuple[float, int]:
    """(km, sessions) week `w` would get with no blocked dates, no fixed calendar sessions and every day open
    (closed_days: none of its days on or before today); a dry run that changes nothing (its warnings are
    dropped)."""
    opens = ctx.opens_after
    if closed_days(w, ctx):
        opens = min(ctx.opens_after or ctx.snapshot.today, w.start - dt.timedelta(days=1))
    dry_ctx = dataclasses.replace(
        ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), fixed={}, warnings=[], opens_after=opens
    )
    dry = dataclasses.replace(w, sessions=[])
    with _without_calendar(ctx):
        fill_week(dry, dry_ctx, set(hard), dict(index))
    counted = [s for s in dry.sessions if s.counts]
    return sum(s.distance for s in counted) + dry.b_cut, len(counted)


def _without_calendar(ctx: Context) -> Any:
    """The dry runs' view of a multisport plan's week layout (ctx.layout) with no calendar session on its days
    (plan_multi.MultiLayout.without_calendar), as the dry run's own fixed sessions are cleared; a plan of runs
    alone has no layout (nothing changes)."""
    hook = getattr(ctx.layout, "without_calendar", None)
    return hook() if hook is not None else contextlib.nullcontext()


def _clean_week(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int]) -> Callable[[Meters, Meters], float]:
    """Taken before week `w` is placed: f(target, long_target) gives the km a clean week of its run days
    places at that target (no blocked dates, no fixed calendar sessions, every day open, as _capacity; what
    rule 7 takes off a long run counted), a dry run that changes nothing. Rule 2's floor is never above it."""
    hard0, index0 = set(hard), dict(index)

    def run(target: Meters, long_target: Meters) -> float:
        opens = ctx.opens_after
        if closed_days(w, ctx):
            opens = min(ctx.opens_after or ctx.snapshot.today, w.start - dt.timedelta(days=1))
        dry_ctx = dataclasses.replace(
            ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), fixed={}, warnings=[], opens_after=opens
        )
        dry = dataclasses.replace(w, sessions=[], target=target, long_target=long_target, long_full=long_target)
        with _without_calendar(ctx):
            fill_week(dry, dry_ctx, set(hard0), dict(index0))
        return float(sum(s.distance for s in dry.sessions if s.counts)) + dry.b_cut

    return run


# --- race pacing (rules v2, item 13) --------------------------------------------------------------------------


def race_pacing(
    inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Per-segment paces for the A race on its course, at the goal time (else Garmin's prediction): each
    climb slower by 3% per 1% of its average grade, the rest of the course (flat or rolling) at one pace,
    so the whole course takes the goal time scaled to the course length. None without a course_id."""
    if inputs.course_id is None and snap.course is None:
        return None
    rp = rules["race_pacing"]
    out: Dict[str, Any] = {
        "course_id": inputs.course_id,
        "rules": {k: rp[k] for k in sorted(rp)},
        "segments": [],
        "missing": [],
    }
    course = snap.course
    goal = inputs.goal_time_s or race_prediction(inputs, snap)
    if course is None or course.distance_m <= 0:
        out["missing"].append("course")
        return out
    if not goal:
        out["missing"].append("goal_time")
        return out
    race_m = float(inputs.race_m)
    total_m = float(course.distance_m)
    if abs(total_m - race_m) / race_m > float(rp["course_distance_tolerance"]):
        warnings.append(
            {
                "id": "course_distance_mismatch",
                "dates": [inputs.race_date.isoformat()],
                "detail": f"the course is {km(total_m)} km, the race {km(race_m)} km: paced over the "
                f"course at the goal pace",
            }
        )
    k = float(rp["uphill_slowdown_per_grade_pct"])
    target_s = goal * total_m / race_m
    parts: List[Tuple[float, float, Optional[float], float]] = []  # (from m, to m, grade %, gain m)
    at = 0.0
    for c in sorted(course.climbs, key=lambda x: (x.start_m, x.end_m)):
        lo, hi = max(at, float(c.start_m)), min(total_m, float(c.end_m))
        if hi - lo < 1.0:
            continue
        if lo > at:
            parts.append((at, lo, None, 0.0))
        grade = max(0.0, float(c.gain_m)) / (float(c.end_m) - float(c.start_m)) * 100.0
        parts.append((lo, hi, grade, float(c.gain_m) * (hi - lo) / (float(c.end_m) - float(c.start_m))))
        at = hi
    if at < total_m:
        parts.append((at, total_m, None, 0.0))
    effort = sum((hi - lo) * (1.0 + k * (g or 0.0)) for lo, hi, g, _ in parts)
    flat = effort / target_s  # m/s on the flat
    clock = 0.0
    for lo, hi, g, gain in parts:
        speed = flat / (1.0 + k * (g or 0.0))
        start = int(round(clock))
        clock += (hi - lo) / speed
        # each segment's time is the rounded clock at its end minus at its start: they add up to the finish
        seg: Dict[str, Any] = {
            "from_km": round(lo / 1000.0, 2),
            "to_km": round(hi / 1000.0, 2),
            "kind": "flat" if g is None else "climb",
            "pace": pace_text(speed),
            "time_s": int(round(clock)) - start,
            "at": hms(int(round(clock))),
        }
        if g is not None:
            seg["grade_pct"] = round(g, 1)
            seg["gain_m"] = int(round(gain))
        out["segments"].append(seg)
    out.update(
        {
            "course_km": km(total_m),
            "goal_time": hms(int(goal)),
            "goal_pace": pace_text(race_m / goal),
            "flat_pace": pace_text(flat),
            "finish": hms(int(round(clock))),
        }
    )
    return out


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


# --- what-if (Engine v1 item 10) ------------------------------------------------------------------------------


def what_if_goal_delta(inputs: PlanInputs, rules: Mapping[str, Any] = RULES) -> Tuple[int, Tuple[str, str]]:
    """The goal variants' delta (s) and their names: a marathon or half 5 min (goal_minus_5min, goal_plus_5min); a
    5K, 10K or custom race goal_delta_share of the goal, rounded to goal_delta_round_s and at least that
    (goal_minus_5pct, goal_plus_5pct)."""
    w = rules["what_if"]
    if inputs.race_distance in ("half", "marathon") or not inputs.goal_time_s:
        return int(w["goal_delta_s"]), ("goal_minus_5min", "goal_plus_5min")
    step = int(w["goal_delta_round_s"])
    delta = max(step, int(round(inputs.goal_time_s * float(w["goal_delta_share"]) / step)) * step)
    pct = round(float(w["goal_delta_share"]) * 100)
    return delta, (f"goal_minus_{pct}pct", f"goal_plus_{pct}pct")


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


def checks_changed(base: Mapping[str, Any], other: Mapping[str, Any]) -> Dict[str, List[str]]:
    """A what-if variant's feasibility checks against the base plan's (app test 7e: a variant turned the verdict
    ambitious with nothing to say why): checks_failed, the ids of the checks the base passes and the variant
    fails; checks_passed, the other way round. Each id with its sport ("bike.peak_min") in a plan of several
    sports, as the checks carry it."""

    def ok(plan: Mapping[str, Any]) -> Dict[str, bool]:
        return {
            (f"{c['sport']}.{c['id']}" if c.get("sport") else str(c["id"])): bool(c.get("ok"))
            for c in (plan.get("feasibility") or {}).get("checks") or []
        }

    b, o = ok(base), ok(other)
    return {
        "checks_failed": sorted(k for k, v in o.items() if not v and b.get(k, True)),
        "checks_passed": sorted(k for k, v in o.items() if v and not b.get(k, True)),
    }


def what_if_unchanged(base: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """1.2: True when a what-if variant's plan changes nothing the athlete would see: the same weeks, session for
    session, the same verdict and the same warnings. Such a variant is left out of a bike, swim or multisport
    plan's what_if (the run plan's variants are unchanged, rules v1)."""
    return (
        other["weeks"] == base["weeks"]
        and other["feasibility"]["verdict"] == base["feasibility"]["verdict"]
        and {w["id"] for w in other["warnings"]} == {w["id"] for w in base["warnings"]}
    )


# --- what-if for a bike or swim A race (v4 step E) -------------------------------------------------------------
#
# The run's variants are its goal +-5 min (5% for a 5K, 10K or custom race) and a long-run share of 0.35 and 0.45.
# A bike or swim plan takes no long_share (its long session's share is a fixed rule of its sport), so its variants
# are the goal +-5% (the goal is the event's duration, as for a custom run) when a goal is given, and one quality
# session a week fewer and one more (bike_quality, swim_quality: 0 to 2). Each variant is the whole plan built
# again with that one input changed; one the planner refuses (PlanError) is left out, and so is one whose plan is the
# base plan again (what_if_unchanged, 1.2). Volume in the sport's unit: minutes for a ride, metres for a swim.

WHAT_IF_SPORT_UNITS: Dict[str, Tuple[str, str, str]] = {
    "bike": ("min", "peak_min", "peak_long_min"),
    "swim": ("m", "peak_m", "peak_long_m"),
}


def _sport_goal_bounds(inputs: PlanInputs) -> Tuple[int, int]:
    if inputs.sport == "swim":
        return _planner("swim").goal_bounds(inputs)
    lo, hi = (int(x) for x in _planner("bike").RULES["event_s"])
    return lo, hi


def _sport_quality(inputs: PlanInputs) -> Tuple[str, int]:
    if inputs.sport == "swim":
        return "swim_quality", int(inputs.swim_quality)
    return "bike_quality", int(_planner("ride").bike_quality(inputs))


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


def sample_loads(
    today: dt.date,
    week_m: Sequence[float],
    *,
    garmin_gap: float = 0.03,
    run_lpm: float = 1.6,
    bike_min: float = 90.0,
    swim_min: float = 45.0,
    rules: Mapping[str, Any] = RULES,
) -> Tuple[Tuple[ActivityLoad, ...], Tuple[GarminLoad, ...]]:
    """Representative recorded loads for the full weeks before today's (oldest first in week_m): runs on
    Tue, Wed, Thu, Sat and a long run on Sunday (35%) at 3.0 m/s, a ride on Monday and a swim on Friday; and
    Garmin's acute/chronic on the check days, the model's ratio raised by garmin_gap. Test and selfcheck data."""
    acts: List[ActivityLoad] = []
    first = monday(today) - dt.timedelta(days=7 * len(week_m))
    for i, m in enumerate(week_m):
        start = first + dt.timedelta(days=7 * i)
        shares = ((1, 0.1625), (2, 0.1625), (3, 0.1625), (5, 0.1625), (6, 0.35))
        for offset, share in shares:
            meters = Meters(float(m) * share)
            secs = Seconds(meters / 3.0)
            acts.append(
                ActivityLoad(start + dt.timedelta(days=offset), "run", secs, round(secs / 60 * run_lpm, 1), meters)
            )
        if bike_min:
            acts.append(ActivityLoad(start, "bike", Seconds(bike_min * 60), round(bike_min * 1.1, 1)))
        if swim_min:
            acts.append(
                ActivityLoad(start + dt.timedelta(days=4), "swim", Seconds(swim_min * 60), round(swim_min * 0.9, 1))
            )
    daily: Dict[dt.date, float] = {}
    for a in acts:
        daily[a.date] = daily.get(a.date, 0.0) + a.load
    garmin = []
    for back in rules["acwr"]["check_days_ago"]:
        day = today - dt.timedelta(days=int(back))
        acute = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(7))
        chronic = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(28)) / 4
        if chronic > 0:
            garmin.append(GarminLoad(day, round(acute + garmin_gap * chronic, 1), round(chronic, 1)))
    return tuple(acts), tuple(garmin)


def sample_snapshot(today: dt.date = dt.date(2027, 11, 24)) -> Snapshot:
    weeks = tuple(Meters(m) for m in (36000.0, 41000.0, 38000.0, 44000.0, 39000.0, 42000.0, 37000.0, 42000.0))
    acts, garmin = sample_loads(today, weeks)
    return Snapshot(
        today=today,
        week_m=weeks,
        week_runs=(4, 5, 4, 5, 4, 5, 4, 5),
        longest_run_8w_m=Meters(19600.0),
        lt_speed_mps=MetersPerSecond(3.55),
        prediction_s=(("marathon", 3 * 3600 + 57 * 60), ("half", 3600 + 53 * 60)),
        activity_load=acts,
        garmin_load=garmin,
    )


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
