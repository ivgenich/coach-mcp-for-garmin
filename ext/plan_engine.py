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
plan_engine_targets (weekly targets), plan_engine_fill (placement). This module keeps the rest (build_plan, what-if,
assess, selfcheck) and re-exports every name of the others, so plan_engine.X reaches each of them.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import hashlib
import json
import math
import re
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import plan_sports
from plan_engine_core import (
    _floor_m as _floor_m,
    _planner as _planner,
    a_an as a_an,
    ActivityLoad as ActivityLoad,
    b_race_blocks as b_race_blocks,
    B_RACE_KINDS as B_RACE_KINDS,
    b_race_runs as b_race_runs,
    B_RACE_SPORTS as B_RACE_SPORTS,
    band_text as band_text,
    BRace as BRace,
    by_distance as by_distance,
    Climb as Climb,
    Course as Course,
    DISTANCES as DISTANCES,
    easy_steps as easy_steps,
    EPS_M as EPS_M,
    FALLBACK_JOG_MPS as FALLBACK_JOG_MPS,
    FixedSession as FixedSession,
    GarminLoad as GarminLoad,
    HARD_ROLES as HARD_ROLES,
    hard_seconds as hard_seconds,
    hms as hms,
    km as km,
    long_run_weekday as long_run_weekday,
    long_steps as long_steps,
    LONG_YIELD_SHARE as LONG_YIELD_SHARE,
    make_session as make_session,
    MAX_EASY_BAND_SLOWDOWN as MAX_EASY_BAND_SLOWDOWN,
    Meters as Meters,
    MetersPerSecond as MetersPerSecond,
    monday as monday,
    mp_label as mp_label,
    multisport as multisport,
    Override as Override,
    OVERRIDE_KINDS as OVERRIDE_KINDS,
    pace_text as pace_text,
    Paces as Paces,
    PlanError as PlanError,
    PlanInputs as PlanInputs,
    PREDICTION_DISTANCES as PREDICTION_DISTANCES,
    QUALITY_ROLES as QUALITY_ROLES,
    quality_steps as quality_steps,
    quality_work as quality_work,
    RACE_DISTANCES as RACE_DISTANCES,
    REDUCE_ONLY_OVERRIDES as REDUCE_ONLY_OVERRIDES,
    ROLES as ROLES,
    RULES as RULES,
    rules_for as rules_for,
    Seconds as Seconds,
    Session as Session,
    session_key as session_key,
    session_seconds as session_seconds,
    SESSION_SLOTS as SESSION_SLOTS,
    shown_km as shown_km,
    Snapshot as Snapshot,
    spacing_group as spacing_group,
    Step as Step,
    step_distance as step_distance,
    step_seconds as step_seconds,
    strides_steps as strides_steps,
    SwimActivity as SwimActivity,
    TEXT_B_RACE_KIND as TEXT_B_RACE_KIND,
    week1_start as week1_start,
    WEEKDAYS as WEEKDAYS,
)
from plan_engine_weeks import (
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
from plan_engine_paces import (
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
from plan_engine_calendar import (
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
from plan_engine_load import (
    _acwr_floor as _acwr_floor,
    _built_m as _built_m,
    _cut_options as _cut_options,
    _easy_share_ok as _easy_share_ok,
    _fewer_reps as _fewer_reps,
    _leaves as _leaves,
    _planned as _planned,
    _ratio as _ratio,
    acwr_answer as acwr_answer,
    acwr_cap_days as acwr_cap_days,
    acwr_edited_warning as acwr_edited_warning,
    acwr_held as acwr_held,
    acwr_long_floor_m as acwr_long_floor_m,
    acwr_on as acwr_on,
    acwr_taken as acwr_taken,
    acwr_unplanned_warning as acwr_unplanned_warning,
    apply_cut as apply_cut,
    b_race_loads as b_race_loads,
    b_race_minutes as b_race_minutes,
    calendar_credit_of as calendar_credit_of,
    cap_answer as cap_answer,
    cap_built as cap_built,
    cap_cuts as cap_cuts,
    cap_may_cut as cap_may_cut,
    cap_room as cap_room,
    CapSport as CapSport,
    day_loads as day_loads,
    EASY_ROLES as EASY_ROLES,
    easy_share_over as easy_share_over,
    enforce_acwr as enforce_acwr,
    enforce_cap as enforce_cap,
    has_race as has_race,
    held_after_passes as held_after_passes,
    load_model as load_model,
    LoadModel as LoadModel,
    long_of as long_of,
    placed_of as placed_of,
    QUALITY_MIN_REPS as QUALITY_MIN_REPS,
    race_sessions_json as race_sessions_json,
    reenforce_acwr as reenforce_acwr,
    run_cap as run_cap,
    run_long_floor as run_long_floor,
    RUN_NAMES as RUN_NAMES,
    run_race_minutes as run_race_minutes,
    run_shorter_by as run_shorter_by,
    session_load as session_load,
    volume_after_passes as volume_after_passes,
)
from plan_engine_history import (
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
from plan_engine_targets import (
    assign_quality as assign_quality,
    assign_targets as assign_targets,
    hard_quality as hard_quality,
    HOLD_WARNINGS as HOLD_WARNINGS,
    quality_base as quality_base,
    quality_credit as quality_credit,
    stalled_weeks as stalled_weeks,
    week_base as week_base,
)
from plan_engine_fill import (
    _adjacent_ok as _adjacent_ok,
    _cap_at_long_run as _cap_at_long_run,
    _cap_week as _cap_week,
    _easy_run_count as _easy_run_count,
    _FALLBACK_TEXT as _FALLBACK_TEXT,
    _long_moved_text as _long_moved_text,
    _mini_days,
    _quality_displaced as _quality_displaced,
    _quality_moves as _quality_moves,
    _spread_days as _spread_days,
    b_notes as b_notes,
    blocked_run_warning as blocked_run_warning,
    BLOCKED_RUNS_NAMED as BLOCKED_RUNS_NAMED,
    EASY_STEP_M as EASY_STEP_M,
    fill_week as fill_week,
    first_long_note as first_long_note,
    long_day_options as long_day_options,
    NOTE_FIRST_LONG as NOTE_FIRST_LONG,
    NOTE_SORE as NOTE_SORE,
    place_week as place_week,
    quality_left as quality_left,
    week0 as week0,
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


def _hard_days(weeks: Sequence[Week], ctx: Context) -> Set[dt.date]:
    out = {s.date for w in weeks for s in w.sessions if s.hard_or_long}
    return out | {d for d in ctx.fixed if ctx.fixed_hard(d)}


# --- overrides (Engine v1 item 11) ----------------------------------------------------------------------------


def _find(weeks: Sequence[Week], key: str) -> Optional[Tuple[Week, Session]]:
    for w in weeks:
        for s in w.sessions:
            if s.key == key:
                return w, s
    return None


def _on(weeks: Sequence[Week], day: dt.date) -> List[Tuple[Week, Session]]:
    return [(w, s) for w in weeks for s in w.sessions if s.date == day]


def _refuse(o: Override, rule: str, value: Any = None, limit: Any = None) -> Dict[str, Any]:
    return {"edit": o.echo(), "rule": rule, "value": value, "limit": limit}


# 1.2 (live test A13): an edit that names the A race or a B race (its key, or a day holding only the race) is
# refused with this rule, not as an unknown session
RACE_SESSION_RULE = "race_session"
RACE_SESSION_LIMIT = "the A race and the B races cannot be edited"


def race_named(weeks: Sequence[Week], o: Override, by_date: bool = True) -> Optional[Session]:
    """The A race or B race session that edit `o` names by its key (or, by_date, by its day), else None."""
    for w in weeks:
        for s in w.sessions:
            if s.role not in ("race", "b_race"):
                continue
            if (o.key and s.key == o.key) or (by_date and not o.key and o.date is not None and s.date == o.date):
                return s
    return None


def race_refusal(s: Session, o: Override) -> Dict[str, Any]:
    return _refuse(o, RACE_SESSION_RULE, o.key or s.date.isoformat(), RACE_SESSION_LIMIT)


def _day_ok_for(
    s: Session, day: dt.date, w: Week, weeks: Sequence[Week], ctx: Context, ignore: Sequence[Session] = ()
) -> Optional[Tuple[str, Any, Any]]:
    """None when session `s` may move to `day`, else (rule, value, limit)."""
    if not w.start <= day <= w.end:
        return ("move_within_week", day.isoformat(), f"{w.start.isoformat()}..{w.end.isoformat()}")
    if day.weekday() in ctx.inputs.rest_days:
        return ("rest_days", WEEKDAYS[day.weekday()], "no run on a rest day")
    if day in ctx.inputs.blocked_dates:
        return ("blocked_dates", day.isoformat(), "no run on a blocked date")
    if day <= ctx.snapshot.today:
        return ("past_day", day.isoformat(), ctx.snapshot.today.isoformat())
    if day > ctx.inputs.race_date:  # rule 2: the race week has no run after the race
        return ("after_race", day.isoformat(), ctx.inputs.race_date.isoformat())
    if ctx.event_hard(day) and (day == ctx.inputs.race_date or ctx.b_race_on(day)):
        return ("race_day", day.isoformat(), "no other run on a race day")
    if ctx.fixed_run(day):
        # a plan of several sports hands its own brick runs to the run planner as fixed sessions (own=True):
        # they are the plan's, not the calendar's (owner's second live test)
        if all(f.own for f in ctx.fixed.get(day, ()) if f.sport == "run"):
            return (
                "one_run_per_day",
                day.isoformat(),
                "the plan already has a run that day (the brick run after the long ride)",
            )
        return ("one_run_per_day", day.isoformat(), "a run is already on the calendar")
    if any(o is not s and o not in ignore and o.is_run for _, o in _on(weeks, day)):
        return ("one_run_per_day", day.isoformat(), "the plan already has a run that day")
    mini_cap = float(ctx.rules["b_race"]["mini_taper_max_km"]) * 1000.0
    if day in _mini_days(ctx) and s.distance > mini_cap + EPS_M:  # rule 7: B race week runs
        return ("b_window", km(s.distance), km(mini_cap))
    if s.hard_or_long:
        if ctx.window_factor(day) is not None:
            return ("b_window", day.isoformat(), "only easy runs and strides around a B race")
        limit = late_long_limit(ctx, day, weeks, skip=s) if s.role == "long" else None
        if limit is not None and s.distance > limit + EPS_M:
            return ("peak_long_timing", km(s.distance), km(limit))
        if s.role == "long":  # rule 7: the long runs before and after a B race
            b_limit, soon = b_long_limit(ctx, day, weeks, skip=s)
            if soon is not None:
                return (
                    "b_window",
                    day.isoformat(),
                    f"no long run within {ctx.rules['b_race']['long_after_min_days'][soon.kind]} days after the B race",
                )
            if b_limit is not None and s.distance > b_limit + EPS_M:
                return ("b_window", km(s.distance), km(b_limit))
        hard = _hard_days(weeks, ctx) - {s.date} - {x.date for x in ignore if x.hard_or_long}
        if not _adjacent_ok(day, hard):
            return ("no_adjacent_hard", day.isoformat(), "no two hard-or-long days in a row")
    return None


def checkpoint(weeks: List[Week], ctx: Context) -> Callable[[], None]:
    """What one override edit may change (each week's sessions and planned-ratio fields, the cap's basis, the
    warnings), saved now; the function returned puts it back. The run and the sport override loops share it
    (1.4.1 review R14): a new Week field an edit can change is added here once."""
    saved = [copy.deepcopy(w.sessions) for w in weeks]
    saved_from = [(w.acwr_from, w.acwr_held, copy.deepcopy(w.acwr_ops), w.acwr_first) for w in weeks]
    saved_cap = (dict(ctx.cap_as), dict(ctx.cap_ghosts))
    saved_warnings = len(ctx.warnings)

    def restore() -> None:
        for w, sessions, was_w in zip(weeks, saved, saved_from):
            w.sessions = sessions
            w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = was_w
        ctx.cap_as, ctx.cap_ghosts = saved_cap
        del ctx.warnings[saved_warnings:]

    return restore


def apply_overrides(
    weeks: List[Week], ctx: Context, relaxed: bool = True
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The coach critic's overrides, one at a time and in order. Each is checked by its own rule first; then
    every invariant runs, and an edit that adds a problem the plan did not have before it (any rule, any week:
    a rule some other week already breaks never hides a new break of it; on a rebuilt plan the problems only
    the days up to today cause are not the edit's) is undone and refused with that rule.
    ([applied edits], [{edit, rule, value, limit}]). relaxed: the warning override_relaxed on the final plan
    (False: the caller warns, plan_multi after all its sports' edits)."""
    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    base = (
        relaxed_set(weeks, ctx)
        if relaxed and any(o.kind in REDUCE_ONLY_OVERRIDES for o in ctx.inputs.overrides)
        else None
    )
    reduced: List[Tuple[Override, Optional[dt.date], Set[Tuple[str, str]]]] = []
    running = set(base) if base is not None else set()  # the relaxed problems after the edits so far
    for o in ctx.inputs.overrides:
        restore = checkpoint(weeks, ctx)
        before = _open_problems(weeks, ctx)
        reduce_only = o.kind in REDUCE_ONLY_OVERRIDES
        was = {s.key: (w, s) for w in weeks for s in w.sessions}
        ok, no = _apply_one(weeks, ctx, o)
        if ok and o.kind in REDUCE_ONLY_OVERRIDES:
            # item 12: the cap keeps counting what this edit changed or removed as it was, so easing a run never
            # makes the cap cut another one (a smaller session lowers the chronic load of the days after it)
            now = {s.key: s for w in weeks for s in w.sessions}
            for key, (w, s) in was.items():
                if key not in now:
                    old = ctx.cap_as.pop(key, s)
                    ctx.cap_ghosts[key] = (w, dataclasses.replace(old, date=s.date))
                elif now[key] is not s:
                    ctx.cap_as.setdefault(key, s)
        elif ok:
            reenforce_acwr(weeks, ctx)  # a moved session can raise a later day's planned ratio
        if ok:
            after = sorted(_open_problems(weeks, ctx) - before)
            if after:
                restore()
                rule = after[0][0]
                refused.append(_refuse(o, rule, "; ".join([p for r, p in after if r == rule][:5]), "the plan's rules"))
                continue
            if base is not None:
                # owner's second live test (N3): what this edit added, so override_relaxed names its own
                cur = relaxed_set(weeks, ctx)
                if reduce_only:
                    reduced.append((o, edit_day(o, was), cur - running))
                running = cur
            elif reduce_only:
                reduced.append((o, edit_day(o, was), set()))
            ctx.applied_overrides.append(o)
        applied += ok
        refused += no
    if base is not None and reduced:
        ctx.warnings.extend(
            relaxed_warnings(reduced, weeks, base, relaxed_set(weeks, ctx), float(ctx.rules["easy_share_min"]))
        )
    if applied:
        # re-review of the owner's second live test: a week whose long run an edit removed no longer says where
        # that long run moved (long_moved stayed after a rest on the day it had moved to)
        bare = {w.start.isoformat() for w in weeks if not any(s.role == "long" for s in w.sessions)}
        ctx.warnings[:] = [
            x for x in ctx.warnings if not (x["id"] == "long_moved" and x["dates"][:1] and x["dates"][0] in bare)
        ]
    return applied, refused


def _open_problems(weeks: List[Week], ctx: Context) -> Set[Tuple[str, str]]:
    """(rule, problem) of every failing invariant of the plan as it stands; a rebuilt plan's: the ones
    merged_invariants fails it for (not the days up to today's own)."""
    chk = {"_check": {"weeks": weeks, "ctx": ctx}}
    if ctx.rebuilt:
        return {(i["id"], p) for i, new, _old in _classified(chk, ctx.rules) for p in new}
    return {
        (i["id"], p)
        for i in _invariant_problems(chk, ctx.rules)
        if not i["ok"]
        for p in (i.get("problems") or [i["detail"]])
    }


# Rules a reduce-only override never breaks (the invariants count what it changed as it was, _as_built_week):
# what it does to them on the plan as it is becomes the warning override_relaxed on the edited week.
RELAXED_BY_REDUCING = ("long_cap", "long_step", "easy_share")


def _relaxed_problems(weeks: Sequence[Week], ctx: Context) -> Dict[str, Set[str]]:
    """{rule: problems} of RELAXED_BY_REDUCING on the plan exactly as it is (no session counted as built)."""
    inv = check_invariants({"_check": {"weeks": weeks, "ctx": ctx}}, ctx.rules, as_built=False)
    return {
        i["id"]: set(filter(None, i["detail"].split("; ")))
        for i in inv
        if i["id"] in RELAXED_BY_REDUCING and not i["ok"]
    }


def over_text(value: float, limit: float, unit: str, digits: int = 0) -> str:
    """ "value unit > limit unit" for an invariant's problem, with one or two more digits while the two would read
    the same (live test B13: "385 min > 385 min")."""
    d = digits
    while d < digits + 2 and round(value, d) == round(limit, d):
        d += 1

    def text(x: float) -> str:
        return f"{x:.{d}f}" if d else str(int(round(x)))

    return f"{text(value)} {unit} > {text(limit)} {unit}"


def relaxed_set(weeks: Sequence[Week], ctx: Context) -> Set[Tuple[str, str]]:
    """(rule, problem) of RELAXED_BY_REDUCING on the plan exactly as it is."""
    return {(rule, p) for rule, problems in _relaxed_problems(weeks, ctx).items() for p in problems}


def edit_day(o: Override, was: Mapping[str, Tuple[Week, Session]]) -> Optional[dt.date]:
    """The day (or week's Monday) edit `o` names: its week_start or date, else the day of the session its key
    named before the edit (`was`)."""
    day = o.week_start or o.date
    if day is None and o.key:
        found = was.get(o.key)
        day = found[1].date if found is not None else None
    return day


# 1.2 (live test A12, B13): each rule override_relaxed names, in plain words; {pct}: the sport's easy share
RELAXED_LABELS = {
    "long_cap": "the long session over its cap",
    "long_step": "the long session's step from the last one",
    "easy_share": "under {pct}% of the week easy",
    "growth_cap": "the week's growth over its cap",
    "no_makeup": "the week after a reduced one over its cap",
    "deload_depth": "the deload week over its share",
    "a_taper": "the taper or race week over its share",
    "peak_ceiling": "over the peak week's ceiling",
    "peak_long_timing": "a long session too close to the race",
    "deload_cadence": "too many normal weeks in a row",
    "acwr_cap": "the acute:chronic ratio over its limit",
    "b_windows": "over the B race week's share",
}
_PROBLEM_WEEK = re.compile(r"week (\d+):")
_PROBLEM_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})")
_PROBLEM_WHERE = re.compile(r"^(week \d+|\d{4}-\d{2}-\d{2}):")


def _same_problem(rule: str, p: str) -> Tuple[str, str, str]:
    """(rule, where, what) of an invariant's problem with its numbers left out: the same break of the same week
    or day whatever its value and limit, so a later edit that changed its numbers did not add it."""
    m = _PROBLEM_WHERE.match(p)
    where = m.group(1) if m else ""
    return rule, where, re.sub(r"[0-9.]+", "#", p[m.end() :] if m else p)


def relaxed_warnings(
    reduced: Sequence[Tuple[Any, ...]],
    weeks: Sequence[Week],
    before: Set[Tuple[str, str]],
    now: Set[Tuple[str, str]],
    easy_share_min: float,
) -> List[Dict[str, Any]]:
    """The warnings override_relaxed of the reduce-only edits that applied (each with its day, edit_day), from the
    plan as it is once every edit applied (`now`; `before`: before the first edit): one per edited week, naming
    the problems the edits added in the weeks they touch, the edited week up to the next normal week and the next
    normal week with a long session (the weekly growth and the long session's step count from the edited week
    there). A problem of a later week only follows
    from the chain counted from the reduced week as it is, which the plan does not do (it counts the session as
    built), so it is not named. Live test A12: the warning was computed after each edit, so a later edit could
    make it untrue ("no easy run" in a week a later edit had given one); B13: weeks the edit does not touch.
    Each entry of `reduced` is (edit, its day) or (edit, its day, the problems applying it added, in order): a
    problem goes to the first edit that added it (the same break of the same week, _same_problem) whose weeks
    reach it (owner's second live test N3: it went to the
    latest edited week whose weeks reached it, so a rest took the long step a week cap made the week before, and an
    easy edit that changed no minutes the growth a rest made two weeks before); one an edit added beyond its weeks
    is not named (the chain above); one no edit added alone goes to the latest edited week that reaches it."""
    new = sorted(now - before)
    if not new:
        return []
    numbers = {w.number: n for n, w in enumerate(weeks)}

    def index_of(day: Optional[dt.date]) -> Optional[int]:
        return next((n for n, w in enumerate(weeks) if day is not None and w.start <= day <= w.end), None)

    edited: Dict[int, List[Override]] = {}
    added: List[Tuple[int, Set[Tuple[str, str]]]] = []  # (edited week, what the edit added), in edit order
    for entry in reduced:
        o, day = entry[0], entry[1]
        n = index_of(day)
        if n is not None:
            edited.setdefault(n, []).append(o)
            if len(entry) > 2:
                added.append((n, set(entry[2])))
    if not edited:
        return []

    def nxt(t: int, need_long: bool) -> int:
        return next(
            (
                n
                for n in range(t + 1, len(weeks))
                if weeks[n].kind == "normal" and (not need_long or any(s.role == "long" for s in weeks[n].sessions))
            ),
            t,
        )

    # the next normal week (growth) and the next normal week with a long session (its step: after a gap too)
    span = {t: max(nxt(t, False), nxt(t, True)) for t in edited}
    found: Dict[int, List[str]] = {}
    pct = int(round(100 * easy_share_min))
    for rule, p in new:
        m = _PROBLEM_WEEK.match(p)
        if m:
            j = numbers.get(int(m.group(1)))
        else:
            d = _PROBLEM_DAY.match(p)
            j = index_of(dt.date.fromisoformat(d.group(1))) if d else max(edited)
        causes = [t for t, adds in added if _same_problem(rule, p) in {_same_problem(*x) for x in adds}]
        if causes:
            owner = next((t for t in causes if j is not None and t <= j <= span[t]), None)
        else:
            owner = max((t for t in edited if j is not None and t <= j <= span[t]), default=None)
        if owner is not None:
            plain = (
                ""
                if rule == "easy_share" and "% easy" not in p
                else f" ({RELAXED_LABELS.get(rule, rule).format(pct=pct)})"
            )  # "no easy run" says it already
            found.setdefault(owner, []).append(f"{rule}: {p}{plain}")
    out = []
    for t in sorted(found):
        kinds = ", ".join(dict.fromkeys(o.kind for o in edited[t]))
        out.append(
            {
                "id": "override_relaxed",
                "dates": [weeks[t].start.isoformat(), weeks[t].end.isoformat()],
                "detail": f"{kinds} below the plan's rules, as the plan now is (the weeks after count the "
                f"sessions as built): " + "; ".join(found[t][:5]),
            }
        )
    return out


def _history_refusal(o: Override, weeks: Sequence[Week], ctx: Context) -> Optional[Dict[str, Any]]:
    """A rebuilt plan's days up to today are history: an edit of one of their sessions (or of a week that
    ended by today) is refused (past_day)."""
    hit: List[Session] = []
    if o.key:
        found = _find(weeks, o.key)
        hit += [found[1]] if found is not None else []
    for day in (o.date, o.date_b):
        if day is not None and o.kind != "move":
            hit += [s for _w, s in _on(weeks, day)]
    if o.kind in ("cap_week_km", "long_run_day") and o.week_start is not None:
        hit += [s for w in weeks if w.start == o.week_start and w.history for s in w.sessions]
        if o.kind == "long_run_day":
            hit += [s for w in weeks if w.start == o.week_start for s in w.sessions if s.role == "long"]
    past = next((s for s in hit if s.history), None)
    if past is None:
        return None
    return _refuse(o, "past_day", past.date.isoformat(), ctx.snapshot.today.isoformat())


def _apply_one(weeks: List[Week], ctx: Context, edit: Override) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    paces, r = ctx.paces, ctx.rules
    past = _history_refusal(edit, weeks, ctx)
    if past is not None:
        return applied, [past]
    if edit.sport not in (None, "run") or edit.minutes is not None or edit.m is not None:  # v4 (step E)
        return applied, [
            _refuse(
                edit,
                "not_for_sport",
                edit.sport or ("bike" if edit.minutes is not None else "swim"),
                "run (this plan's sport; km)",
            )
        ]
    for o in (edit,):
        if o.kind == "cap_long":
            found = _run_on(weeks, o.date) if o.date is not None else (_find(weeks, o.key) if o.key else None)
            race = race_named(weeks, o) if found is None or found[1].role in ("race", "b_race") else None
            if race is not None:
                refused.append(race_refusal(race, o))
                continue
            if found is None or found[1].role in ("race", "b_race"):
                refused.append(
                    _refuse(
                        o,
                        "unknown_session",
                        o.date.isoformat() if o.date else (o.key or None),
                        "a day with a long run (or its key) of this plan",
                    )
                )
                continue
            w, s = found
            why_long = _cap_long_refusal(o, s)
            if why_long:
                refused.append(_refuse(o, *why_long))
                continue
            assert o.km is not None
            # this long run only: the week's other sessions keep their km (no cut, no make-up)
            w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, "long", _floor_m(o.km * 1000.0), paces, r)
            applied.append(o.echo())
        elif o.kind in ("move", "easy", "cap_km"):
            found = _find(weeks, o.key) if o.key or o.kind == "move" else _run_on(weeks, o.date)
            race = (
                race_named(weeks, o, by_date=o.kind != "move")
                if found is None or found[1].role in ("race", "b_race")
                else None
            )
            if race is not None:
                refused.append(race_refusal(race, o))
                continue
            if found is None or found[1].role in ("race", "b_race"):
                refused.append(
                    _refuse(
                        o,
                        "unknown_session",
                        o.key or (o.date.isoformat() if o.date else None),
                        "a session key (or a day with a run) of this plan",
                    )
                )
                continue
            w, s = found
            if o.kind == "move":
                if o.date is None:
                    refused.append(_refuse(o, "date_required"))
                    continue
                why = _day_ok_for(s, o.date, w, weeks, ctx)
                if why:
                    refused.append(_refuse(o, *why))
                    continue
                s.date = o.date
            elif o.kind == "cap_km":
                why_cap = _cap_km_refusal(o, s)
                if why_cap:
                    refused.append(_refuse(o, *why_cap))
                    continue
                assert o.km is not None
                w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, s.role, _floor_m(o.km * 1000.0), paces, r)
            else:
                if s.role in ("easy",):
                    refused.append(_refuse(o, "already_easy", s.key))
                    continue
                cap = Meters(float(r["easy_max_km"]) * 1000.0)
                mid = paces.mid("easy")
                if mid is not None:
                    cap = Meters(min(cap, mid * float(r["easy_max_min"]) * 60.0))
                new = make_session(s.key, s.date, "easy", _floor_m(min(s.distance, cap)), paces, r)
                w.sessions[w.sessions.index(s)] = new
            applied.append(o.echo())
        elif o.kind == "swap":
            if o.date is None or o.date_b is None or o.date == o.date_b:
                refused.append(_refuse(o, "two_dates_required"))
                continue
            a = [(w, s) for w, s in _on(weeks, o.date) if s.role not in ("race", "b_race")]
            b = [(w, s) for w, s in _on(weeks, o.date_b) if s.role not in ("race", "b_race")]
            if not a and not b:
                refused.append(_refuse(o, "nothing_to_swap"))
                continue
            moving = [s for _, s in a + b]
            problem = None
            for wk, s in a:
                problem = problem or _day_ok_for(s, o.date_b, wk, weeks, ctx, ignore=moving)
            for wk, s in b:
                problem = problem or _day_ok_for(s, o.date, wk, weeks, ctx, ignore=moving)
            if problem is None:
                # adjacency once both moved: only a pair the swap creates (owner's Claude-app test, 3b: every pair
                # of the week was counted, so a swap of two easy runs failed for the hard days already beside each
                # other). A plan of several sports (ctx.layout) leaves it to the plan-wide no_adjacent_hard, with
                # D5's groups and the long pair: this planner's calendar holds the other sports' sessions with no
                # groups (a swap of two easy runs between a long swim and a quality swim was refused, while the
                # same swap of the swims alone was applied)
                pairs_before = set(_adjacent_hard_pairs(weeks, ctx))
                for _, s in a:
                    s.date = o.date_b
                for _, s in b:
                    s.date = o.date
                if ctx.layout is None and set(_adjacent_hard_pairs(weeks, ctx)) - pairs_before:
                    for _, s in a:
                        s.date = o.date
                    for _, s in b:
                        s.date = o.date_b
                    problem = (
                        "no_adjacent_hard",
                        f"{o.date.isoformat()},{o.date_b.isoformat()}",
                        "no two hard-or-long days in a row",
                    )
            if problem:
                refused.append(_refuse(o, *problem))
                continue
            applied.append(o.echo())
        elif o.kind == "rest":
            if o.date is None:
                refused.append(_refuse(o, "date_required"))
                continue
            if any(s.role in ("race", "b_race") for _w, s in _on(weeks, o.date)):
                refused.append(_refuse(o, "race_day", o.date.isoformat()))
                continue
            here = [(w, s) for w, s in _on(weeks, o.date) if s.role not in ("race", "b_race")]
            if not here:
                refused.append(_refuse(o, "no_run_that_day", o.date.isoformat()))
                continue
            for w, s in here:
                w.sessions.remove(s)
            applied.append(o.echo())
        elif o.kind == "cap_week_km":
            w2 = next((w for w in weeks if o.week_start is not None and w.start == o.week_start), None)
            if w2 is None or o.km is None:
                refused.append(
                    _refuse(
                        o, "unknown_week", o.week_start.isoformat() if o.week_start else None, "a Monday of this plan"
                    )
                )
                continue
            planned = km(sum(s.distance for s in w2.sessions if s.counts))
            if o.km > planned:
                refused.append(_refuse(o, "raises_load", o.km, planned))
                continue
            _cap_week(w2, Meters(o.km * 1000.0), ctx)
            applied.append(o.echo())
        else:  # long_run_day
            w3 = next((w for w in weeks if o.week_start is not None and w.start == o.week_start), None)
            if w3 is None or o.weekday is None:
                refused.append(
                    _refuse(
                        o, "unknown_week", o.week_start.isoformat() if o.week_start else None, "a Monday of this plan"
                    )
                )
                continue
            long_s = next((s for s in w3.sessions if s.role == "long"), None)
            if long_s is None:
                refused.append(_refuse(o, "no_long_run", o.week_start.isoformat() if o.week_start else None))
                continue
            day = w3.start + dt.timedelta(days=o.weekday)
            others = [s for _, s in _on(weeks, day) if s is not long_s and s.role in ("easy", "strides")]
            why = _day_ok_for(long_s, day, w3, weeks, ctx, ignore=others)
            if why:
                refused.append(_refuse(o, *why))
                continue
            for s in others:  # the easy run that day changes place with the long run
                s.date = long_s.date
            long_s.date = day
            applied.append(o.echo())
    for w in weeks:
        w.sessions.sort(key=lambda s: (s.date, s.key))
    return applied, refused


def _run_on(weeks: Sequence[Week], day: Optional[dt.date]) -> Optional[Tuple[Week, Session]]:
    """The plan's run on `day` (an override that names a day instead of a key), or None."""
    if day is None:
        return None
    return next(((w, s) for w, s in _on(weeks, day) if s.is_run and s.role not in ("race", "b_race")), None)


def _cap_km_refusal(o: Override, s: Session) -> Optional[Tuple[str, Any, Any]]:
    """None when cap_km may shorten session `s` to o.km, else (rule, value, limit): only easy, strides and long
    runs, never longer than planned, never under the easy minimum (a rest override drops a run)."""
    if o.km is None:
        return ("km_required", None, None)
    if s.role not in ("easy", "strides", "long"):
        return ("cap_km_role", s.role, "easy, strides or long")
    if o.km * 1000.0 > s.distance + EPS_M:
        return ("raises_load", o.km, km(s.distance))
    if o.km < float(RULES["easy_min_km"]):
        return ("easy_min_km", o.km, float(RULES["easy_min_km"]))
    return None


def _cap_long_refusal(o: Override, s: Session) -> Optional[Tuple[str, Any, Any]]:
    """None when cap_long may shorten session `s` to o.km, else (rule, value, limit): a long run only, never
    longer than planned, never under the easy minimum (the shortest run the engine plans)."""
    if o.km is None:
        return ("km_required", None, None)
    if s.role != "long":
        return ("not_long_run", s.role, "long")
    if o.km * 1000.0 > s.distance + EPS_M:
        return ("raises_load", o.km, km(s.distance))
    if o.km < float(RULES["easy_min_km"]):
        return ("easy_min_km", o.km, float(RULES["easy_min_km"]))
    return None


# --- invariants (Engine v1 item 9) ----------------------------------------------------------------------------


def _adjacent_hard_pairs(weeks: Sequence[Week], ctx: Context) -> List[Tuple[dt.date, dt.date]]:
    planned = {s.date for w in weeks for s in w.sessions if s.hard_or_long and s.role not in ("race", "b_race")}
    hard = _hard_days(weeks, ctx) | {ctx.inputs.race_date} | {w.race.date for w in ctx.windows}
    out = []
    for d in sorted(hard):
        nxt = d + dt.timedelta(days=1)
        if nxt in hard and (d in planned or nxt in planned):
            out.append((d, nxt))
    return out


def _as_built_week(w: Week, ctx: Context) -> Week:
    """Week `w` as rules 3 and 4 count it after reduce-only overrides (easy, cap_km, cap_long, rest,
    cap_week_km): a session such an override changed counts as it was before it, and a run it removed counts
    too, as the ratio cap counts them (_cap_sessions). So a long run reduced or removed by an override never
    becomes the step reference, and such an override never breaks the step, the long-run cap or 80% easy (it
    warns override_relaxed instead, apply_overrides)."""
    if not ctx.cap_as and not ctx.cap_ghosts:
        return w
    sessions = [dataclasses.replace(ctx.cap_as[s.key], date=s.date) if s.key in ctx.cap_as else s for s in w.sessions]
    sessions += [g for gw, g in ctx.cap_ghosts.values() if gw.start == w.start]
    sessions.sort(key=lambda s: (s.date, s.key))
    return dataclasses.replace(w, sessions=sessions)


def check_invariants(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES, *, as_built: bool = True
) -> List[Dict[str, Any]]:
    """Every rule checked on a finished plan dict (build_plan's answer): [{id, ok, detail}] in a fixed order.
    The plan carries what the checks need ("_check" is internal and never part of the answer). as_built: the
    long-run step and cap and 80% easy count the sessions reduce-only overrides changed or removed as they were
    (_as_built_week); False checks the plan exactly as it is (apply_overrides' warnings)."""
    return [
        {k: v for k, v in i.items() if k != "problems"} for i in _invariant_problems(plan, rules, as_built=as_built)
    ]


def _invariant_problems(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES, *, as_built: bool = True
) -> List[Dict[str, Any]]:
    """check_invariants with every problem of each rule ("problems"; the detail shows the first five)."""
    chk = plan["_check"]
    if chk.get("invariants") is not None:  # v4: a plan of another sport checks its own rules (plan_multi)
        own: List[Dict[str, Any]] = chk["invariants"](plan, rules, as_built)
        return own
    weeks: List[Week] = chk["weeks"]
    ctx: Context = chk["ctx"]
    rules = rules_for(rules, ctx.inputs)
    paces = ctx.paces
    out: List[Dict[str, Any]] = []

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    def planned(w: Week) -> float:
        return sum(s.distance for s in w.sessions if s.counts)

    growth = 1 + float(rules["growth_max"])
    ceiling, _biggest = plan_ceiling(ctx, rules)
    step = float(rules["long_step_m"])
    days_late = int(rules["late_long_days"])
    t_cap = long_time_cap(paces, rules, ctx.inputs.easy_band_slowdown)
    # Recomputed here, not taken from the engine's own bookkeeping: the km the weeks grow from (min of the
    # target and what was placed plus the blocked days' share), and the long run the 2 km step counts from.
    last_normal = float(ctx.km0)
    peak = 0.0
    run_long = float(long_step_start(ctx))
    easy_min_m = float(rules["easy_min_km"]) * 1000.0
    gap = False  # rule 3: a gap week since the last normal week's long run (long_gap): the next one, no step
    peak_long = 0.0
    probs: Dict[str, List[str]] = {
        k: []
        for k in (
            "growth_cap",
            "deload_depth",
            "no_makeup",
            "b_windows",
            "a_taper",
            "long_cap",
            "long_step",
            "easy_share",
            "peak_ceiling",
        )
    }
    prev_reduced = False
    # the last normal week as placed (an ACWR cut and rule 7's cut not counted, as rule 2 counts it) and its
    # 100 m rounding allowance; None when its calendar items, closed days or overrides make it no measure
    prev_got: Optional[Tuple[float, float]] = None
    long_wd = long_run_weekday(ctx.inputs)
    early_normal = early_long = early_clean = 0  # normal weeks 21+ days out: all, with a long run, clean
    for w_now in weeks:
        if w_now.kind == "week0":
            continue
        p = planned(w_now)
        # rules 3 and 4 below on the week as built (reduce-only overrides counted as they were), the rest on it now
        w = _as_built_week(w_now, ctx) if as_built else w_now
        long_s = [s for s in w.sessions if s.role == "long"]
        lmax = max((s.distance for s in long_s), default=0.0)
        step_ref = run_long
        w_step = 0.0 if gap else step
        if max(p, float(w.target)) > ceiling + EPS_M:
            probs["peak_ceiling"].append(f"week {w.number}: {km(max(p, float(w.target)))} km > {km(ceiling)} km")
        if not w.history:
            # the weekly km never collapse (rule 2) and no long run is under the easy minimum (rule 3)
            if w.kind == "normal" and w.number > 1 and float(w.target) <= 0 and ctx.km0 > 0:
                probs["growth_cap"].append(f"week {w.number}: a 0 km target (the weekly km collapsed)")
            for s in long_s:
                if s.distance < easy_min_m - EPS_M:
                    probs["long_cap"].append(
                        f"week {w.number}: long {km(s.distance)} km under the easy minimum {km(easy_min_m)} km"
                    )
        if w.kind == "normal":
            if p > last_normal * growth + EPS_M:
                probs["no_makeup" if prev_reduced else "growth_cap"].append(
                    f"week {w.number}: {km(p)} km > {km(last_normal * growth)} km"
                )
            limit = (
                min(
                    [long_room(ctx, w.target), step_ref + w_step, max_long_m(ctx)]
                    + ([float(t_cap)] if t_cap is not None else [])
                )
                + EPS_M
            )
            if lmax > limit:
                probs["long_cap"].append(
                    f"week {w.number}: long {km(lmax)} km > {km(limit)} km"
                    + (" (the first normal week after a gap: no step)" if gap else "")
                )
            if lmax > step_ref + w_step + EPS_M:
                probs["long_step"].append(
                    f"week {w.number}: long {km(lmax)} km > {km(step_ref)} km"
                    + (" (the first normal week after a gap: no step)" if gap else " + 2 km")
                )
            # the engine's base may only be lower than the target it could have had; before any override it
            # is at most what was placed plus the blocked days' share
            target = min(last_normal * growth, float(ceiling))
            # (what rule 7 took off a long run around a B race is no shortfall either)
            got = w.acwr_from if w.acwr_from[0] > p else (p, sum(1 for s in w_now.sessions if s.counts))
            allowed = (
                week_base(float(w.target), got[0] + w.b_cut + w.q_credit + w.review_cut, got[1], None) - w.review_cut
            )
            if w.review_cut <= 0:
                allowed = max(allowed, min(float(w.target), base_floor(ctx)))
            if (
                not ctx.inputs.overrides
                and not calendar_week(w, ctx)
                and not closed_days(w, ctx)
                and not w.history
                and w.base > allowed + EPS_M
            ):
                probs["growth_cap"].append(f"week {w.number}: grows from {km(w.base)} km, placed {km(p)} km")
            last_normal = min(target, float(w.base))
            peak = max(peak, last_normal)
            prev_got = (
                None
                if ctx.inputs.overrides or calendar_week(w, ctx) or closed_days(w, ctx) or w.history
                else (got[0] + w.b_cut, 100.0 * max(1, got[1]))
            )
            if long_s and (ctx.inputs.race_date - long_s[0].date).days >= days_late:
                # the last normal week's long run as placed, not the longest so far (rule 3; rule 7's holds
                # around a B race leave it)
                if step_counts(dataclasses.replace(ctx, rules=rules), long_s[0], weeks):
                    run_long = lmax
                peak_long = max(peak_long, lmax)
            if (ctx.inputs.race_date - (w.start + dt.timedelta(days=long_wd))).days >= days_late:
                early_normal += 1
                early_long += bool(long_s)
                # clean: a long run was due (a target), its day is still open (not today or earlier: a plan
                # built on the long-run day plans nothing on it), and no blocked date, fixed session or B
                # window took it, nor rule 7 (under 10 days after a full-distance triathlon: an easy run), nor a
                # fixed hard session or race next to every day it may go on (one the day before the week too),
                # nor rule 7's cap holding it under the easy minimum (no long run is planned under it) or under
                # the week's easy runs (1.2.0 final review: the held run is an easy run then, so a week rule 7
                # holds and that has no long run is no missing long run)
                events = {
                    d
                    for d in w.days() + [w.start - dt.timedelta(days=1), w.end + dt.timedelta(days=1)]
                    if ctx.event_hard(d)
                }
                b_cap, soon = b_long_limit(
                    dataclasses.replace(ctx, rules=rules), w.start + dt.timedelta(days=long_wd), weeks
                )
                # nor the long run's yield (_long_run_yields) taking it whole: the km the week keeps for its long
                # run and easy runs beside its quality and strides runs hold no long run and one easy run of the
                # minimum, and the rest beside the long run is over LONG_YIELD_SHARE of the week (a 10 km week
                # of seven run days with a 5 km quality run: its 4 km long run left 1.1 km, so easy runs instead;
                # long_run_dropped). Found when the calendar's weeks (D-cal) left only such weeks
                room = (
                    float(w.target)
                    - w.b_cut
                    - math.fsum(float(s.distance) for s in w.sessions if s.counts and s.role not in ("long", "easy"))
                )
                yielded = (
                    not long_s
                    and w.kind in ("normal", "deload")
                    and room < 2 * easy_min_m - EPS_M
                    and room - float(w.long_target) > LONG_YIELD_SHARE * float(w.target)
                )
                early_clean += (
                    w.long_target > 0
                    and not calendar_week(w, ctx)
                    and not yielded
                    and ctx.runnable(w.start + dt.timedelta(days=long_wd))
                    and any(ctx.runnable(d) for d in w.days())
                    and all(ctx.window_factor(d) is None for d in w.days())
                    and any(
                        w.start <= d <= w.end and ctx.runnable(d) and _adjacent_ok(d, events)
                        for d in long_day_options(w, ctx)
                    )
                    and soon is None
                    and (b_cap is None or (_floor_m(b_cap) >= easy_min_m and bool(long_s)))
                )
            prev_reduced = False
        else:
            prev_reduced = True
            if w.kind == "deload" and p > last_normal * float(rules["deload_factor"]) + EPS_M:
                probs["deload_depth"].append(
                    f"week {w.number}: "
                    + over_text(p / 1000.0, last_normal * float(rules["deload_factor"]) / 1000.0, "km", 1)
                )
            if (
                w.kind in ("deload", "taper")
                and prev_got is not None
                and not w.history
                and not calendar_week(w, ctx)
                and p > prev_got[0] + prev_got[1] + EPS_M
            ):
                # rule 2: a reduced week scales the normal weeks as placed: never above the one before it
                probs["deload_depth" if w.kind == "deload" else "a_taper"].append(
                    f"week {w.number}: {km(p)} km > the last normal week's {km(prev_got[0])} km as placed"
                )
            if w.kind == "b_race" and p > last_normal * w.factor + EPS_M:
                probs["b_windows"].append(
                    f"week {w.number}: " + over_text(p / 1000.0, last_normal * w.factor / 1000.0, "km", 1)
                )
            if w.kind in ("taper", "race"):
                f = float(rules["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if p > (peak or last_normal) * f + EPS_M:
                    probs["a_taper"].append(f"week {w.number}: {km(p)} km > {km((peak or last_normal) * f)} km")
            ref = peak_long if peak_long > 0 else float(long_cap(ctx, Meters(last_normal), Meters(step_ref)))
            if lmax > ref + EPS_M:
                probs["long_step"].append(f"week {w.number}: long {km(lmax)} km in a reduced week")
        # rule 3's gap, from the plan as it is: after a week without a long run (long_gap), the first normal
        # week's long run gets no step; deload and B-race long runs between them change nothing
        if long_s and w.kind == "normal":
            gap = False
        elif not long_s and long_gap(w, ctx):
            gap = True
        hard = sum(hard_seconds(s, paces)[0] for s in w.sessions if s.counts)
        total = sum(hard_seconds(s, paces)[1] for s in w.sessions if s.counts)
        if easy_share_over(hard, total, float(rules["easy_share_min"])):
            probs["easy_share"].append(f"week {w.number}: {round(100 * (1 - hard / total))}% easy")
        # and an easy run in every week with a quality session or a long run, a run day left for one and room in
        # its target for one beside them
        used = {s.date for s in w.sessions}
        fixed_m = sum(_built_m(w, s) for s in w.sessions if s.role in QUALITY_ROLES + ("long",))  # before cuts
        room = w.target - w.b_cut  # plan_review's accepted cap of the week holds it too
        room = min(room, w.review_cap) if w.review_cap is not None else room
        if (
            fixed_m > 0
            and not any(s.role in EASY_ROLES for s in w.sessions)
            and not calendar_week(w, ctx)
            and room - fixed_m >= float(rules["easy_min_km"]) * 1000.0
            and any(ctx.runnable(d) and d not in used and ctx.window_factor(d) is None for d in w.days())
        ):
            probs["easy_share"].append(f"week {w.number}: no easy run")
    if early_clean and not early_long:
        # rule 3: a plan needs long runs (a 5K's and 10K's too: the v4 table gives them long runs and feasibility
        # a longest long run); their fallbacks may drop some, never every one (days_late: the distance's
        # late_long_days, 21 for a marathon or half, 14 for a 5K or 10K)
        probs["long_cap"].append(
            f"no long run in any normal week {days_late} or more days before the race ({early_normal} weeks)"
        )
    for k in ("growth_cap", "no_makeup"):
        add(k, probs[k])
    # deload cadence: at most 3 normal weeks in a row, 4 when a B week or the taper follows
    cad: List[str] = []
    run = 0
    real = [w for w in weeks if w.kind != "week0"]
    for i, w in enumerate(real):
        run = run + 1 if w.kind == "normal" else 0
        nxt = real[i + 1].kind if i + 1 < len(real) else None
        allowed = int(rules["normal_weeks_before_deload"]) + (1 if nxt in NO_DELOAD_BEFORE else 0)
        if run > allowed and w.phase not in ("taper", "race"):
            cad.append(f"week {w.number}: {run} normal weeks in a row")
    add("deload_cadence", cad)
    add("deload_depth", probs["deload_depth"])
    add(
        "deload_lower",
        deload_lower_problems(
            weeks,
            ctx,
            "run",
            lambda x: float(planned(x)),
            lambda x: x.cal_credit + x.b_cut + acwr_taken(x),
            lambda x: 100.0 * max(1, sum(1 for s in x.sessions if s.counts)),
            lambda v: f"{km(v)} km",
        ),
    )
    add("long_cap", probs["long_cap"])
    add("long_step", probs["long_step"])
    # peak long run >= 21 days before the A race and outside the B windows
    days_out = int(rules["late_long_days"])
    late: List[str] = []
    for w in real:
        for s in w.sessions:
            if s.role != "long":
                continue
            cap = late_long_limit(dataclasses.replace(ctx, rules=rules), s.date, weeks)
            if cap is not None and s.distance > cap + EPS_M:
                late.append(f"{s.date.isoformat()}: {km(s.distance)} km within {days_out} days of the race")
            if ctx.window_factor(s.date) is not None:
                late.append(f"{s.date.isoformat()}: a long run inside a B window")
    add("peak_long_timing", late)
    add("easy_share", probs["easy_share"])
    add("peak_ceiling", probs["peak_ceiling"])
    pairs = _adjacent_hard_pairs(weeks, ctx)
    add("no_adjacent_hard", [f"{a.isoformat()} and {b.isoformat()}" for a, b in pairs])
    bands: List[str] = []
    lo_lim, hi_lim = (float(x) for x in rules["speed_limits_mps"])
    for w in weeks:
        for s in w.sessions:
            for st in _leaves(s.steps):
                band = paces.raw_band(st.band) if st.band else None
                if (
                    band is not None
                    and not (lo_lim <= band[0] <= band[1] <= hi_lim)
                    and f"pace_targets.{st.band}" not in ctx.missing
                ):
                    # outside the speed limits the step has no pace target: only with it listed as missing
                    bands.append(
                        f"{s.key}: {st.band} band {round(band[0], 3)}-{round(band[1], 3)} m/s outside "
                        f"the speed limits, not reported"
                    )
                if st.band in ("easy", "long") and band is not None and paces.mp:
                    # rule 5: easy and long fast ends well slower than marathon pace
                    gap_s = float(rules["pace_anchors"][f"{st.band}_min_s_slower_than_mp"])
                    if 1000.0 / band[1] < 1000.0 / paces.mp + gap_s - 0.5:
                        bands.append(
                            f"{s.key}: {st.band} fast end {pace_text(band[1])}/km within {int(gap_s)} s/km "
                            f"of marathon pace {pace_text(paces.mp)}/km"
                        )
                if st.band and s.role in ("easy", "long") and st.band not in ("easy", "long"):
                    bands.append(f"{s.key}: {st.band} step in {a_an(s.role)} run")
                if s.role in QUALITY_ROLES and st.kind == "interval" and st.band != s.role:
                    bands.append(f"{s.key}: {st.band} work in {a_an(s.role)} session")
    add("bands_match_roles", bands)
    bw: List[str] = []
    mini_cap = float(rules["b_race"]["mini_taper_max_km"]) * 1000.0
    for w in weeks:
        for s in w.sessions:
            wf = ctx.window_factor(s.date)
            if wf is None or s.role in ("b_race", "race"):  # a B recovery may reach the A race day
                continue
            mini = s.date in _mini_days(ctx)
            if s.role not in (("strides", "easy") if mini else ("easy",)):
                bw.append(f"{s.date.isoformat()}: {s.role} in a B window")
            if mini and s.distance > mini_cap + EPS_M:
                bw.append(f"{s.date.isoformat()}: {km(s.distance)} km in a B race week > {km(mini_cap)} km")
    # rule 7: the long run 5-13 days before a B race and the first one after it
    b_ctx = dataclasses.replace(ctx, rules=rules)
    for w in real:
        for s in w.sessions:
            if s.role != "long":
                continue
            b_limit, soon = b_long_limit(b_ctx, s.date, weeks, skip=s)
            if soon is not None:
                bw.append(f"{s.date.isoformat()}: a long run {(s.date - soon.date).days} days after {a_an(soon.kind)}")
            if b_limit is not None and s.distance > b_limit + EPS_M:
                bw.append(f"{s.date.isoformat()}: long {km(s.distance)} km around a B race > {km(b_limit)} km")
    add("b_windows", bw + probs["b_windows"])
    add("a_taper", probs["a_taper"])
    lq: List[str] = []
    quals = [s for w in weeks for s in w.sessions if s.role in QUALITY_ROLES]
    for s in quals:
        if 0 <= (ctx.inputs.race_date - s.date).days < int(rules["last_quality_days_before_race"]):
            lq.append(f"{s.date.isoformat()}: quality {(ctx.inputs.race_date - s.date).days} days before the race")
    add("last_quality", lq)
    rd: List[str] = []
    days_seen: Dict[dt.date, int] = {}
    for w in weeks:
        for s in w.sessions:
            if s.role in ("b_race", "race"):  # a race on the calendar may be the race itself
                continue
            days_seen[s.date] = days_seen.get(s.date, 0) + 1
            if s.date.weekday() in ctx.inputs.rest_days or s.date in ctx.inputs.blocked_dates:
                rd.append(f"{s.date.isoformat()}: a run on a rest day or blocked date")
    add("rest_days", rd)
    keys_seen: Dict[str, int] = {}
    for w in weeks:
        for s in w.sessions:
            keys_seen[s.key] = keys_seen.get(s.key, 0) + 1
    add(
        "one_run_per_day",
        [f"{d.isoformat()}: {n} runs" for d, n in sorted(days_seen.items()) if n > 1 or (n >= 1 and ctx.fixed_run(d))]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys_seen.items()) if n > 1],
    )  # session_key is per day
    if ctx.load is None or not ctx.load.enforced:  # v2
        reason = ctx.load.reason if ctx.load is not None else None
        out.append({"id": "acwr_cap", "ok": True, "not_enforced": True, "detail": f"not enforced: {reason}"})
    else:
        held, bad = acwr_held(weeks, ctx)
        add("acwr_cap", bad)
        if held:  # allowed (nothing left to cut for them), but listed: ok is never read as "all under the cap"
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r, _o in held]
    # D-cal (1.2.0 app test 1.5): a long calendar run is the week's long run
    add(
        "calendar_counted",
        calendar_counted_problems(
            [w for w in weeks if w.kind != "week0"],
            (f for fs in ctx.fixed.values() for f in fs),
            lambda w, _s: float(w.long_target),
        ),
    )
    out.append(
        long_said(
            weeks,
            plan.get("warnings") or ctx.warnings,
            "run",
            small=lambda w: long_rule_small(w, "run", float(rules["easy_min_km"]) * 1000.0),
            exempt=lambda w: _long_exempt(w, ctx, "run"),
        )
    )
    return out


# --- long_said (owner's Claude-app test, 5.6 and 5.1): a week of a sport with long sessions holds one or says why --

# the warnings that say why a normal or deload week of a sport has no long session (says_long_gone)
LONG_GONE_WARNINGS: Dict[str, FrozenSet[str]] = {
    "run": frozenset(
        {
            "long_dropped",
            "long_run_dropped",
            "b_race_capped",
            "b_race_long_recovery",
            "long_run_acwr_cut",
            "calendar_long",
            "calendar_volume",
        }
    ),
    "bike": frozenset({"long_dropped", "long_ride_dropped", "b_race_capped", "calendar_long", "calendar_volume"}),
    "swim": frozenset({"long_dropped", "long_swim_dropped", "volume_capped", "calendar_long", "calendar_volume"}),
}
LONG_NOUN = {"run": "long run", "bike": "long ride", "swim": "long swim"}


def says_long_gone(x: Mapping[str, Any], sport: str) -> bool:
    """Warning x says why a week has no long `sport` session: the load cap's cut (acwr_cut), the sport's own ids
    (LONG_GONE_WARNINGS); a long_dropped only when it names the sport (a plan of several sports: "long bike
    session"; a planner's own: "long run", "long ride"), a swim's volume_capped only for a week with no swim, a
    calendar_long of the sport (D-cal: a calendar session at least 0.8 x the week's long target, though
    get_daily_status does not call it long, stands in for the week's long session; or the week's days for one are
    within 2 days of another week's long calendar session)."""
    wid, detail = str(x.get("id")), str(x.get("detail"))
    if wid == "acwr_cut":
        return acwr_cut_names_long(detail, sport)
    if wid not in LONG_GONE_WARNINGS[sport]:
        return False
    if wid == "calendar_long":
        return f"long {CALENDAR_NOUN[sport]}" in detail
    if wid == "calendar_volume":  # C1: the calendar's sessions leave the week too small for a long session
        return f"no long {CALENDAR_NOUN[sport]} of the plan" in detail
    if wid == "long_dropped":
        return f"long {sport} " in detail or LONG_NOUN[sport] in detail
    if wid == "volume_capped":
        return "no swim this week" in detail
    return True


# the start of each one-sport planner's acwr_cut detail ("run km cut from ...", "ride time cut ...", "swim metres ...")
_ACWR_CUT_HEAD = {"run": "run km cut", "bike": "ride time cut", "swim": "swim metres cut"}


def acwr_cut_names_long(detail: str, sport: str) -> bool:
    """An acwr_cut detail cuts `sport`'s long session (verifier of final7, V2-F7: any acwr_cut excused any sport's
    missing long session in long_said): a plan of several sports names "<sport> long <date>"; a one-sport
    planner's own cut ("run km cut ...", "ride time cut ...", "swim metres cut ...") names "long run", "long
    ride" or a swim's "long <date>"."""
    if f"{sport} long " in detail:
        return True
    if not detail.startswith(_ACWR_CUT_HEAD[sport]):
        return False
    return LONG_NOUN[sport] in detail or re.search(r"[(,] ?long \d{4}-", detail) is not None


def _long_exempt(w: Week, ctx: Context, sport: str) -> bool:
    """A week long_said does not ask a long session of: a B race in it or its day book's long or hard calendar
    session of the sport on its days or the day before or after (the calendar's own long session, the hard-day
    spacing), a run's rule 7 (an easy run for the long run soon after a B race), a blocked date, or an edit of the
    athlete's there."""
    days = w.days()
    if any(ctx.b_race_on(d) is not None for d in days) or any(d in ctx.inputs.blocked_dates for d in days):
        return True
    near = [w.start - dt.timedelta(days=1)] + days + [w.end + dt.timedelta(days=1)]  # the spacing's neighbours
    if any(f.sport == sport and (f.long or f.hard) and not f.own for d in near for f in ctx.fixed.get(d, ())):
        return True
    if sport == "run" and ctx.windows and any(b_long_limit(ctx, d)[1] is not None for d in days):
        return True  # rule 7: the first days after a B race hold an easy run for the long run
    return edited_week(w, ctx.inputs.overrides, sport)


def edited_week(w: Week, overrides: Iterable[Override], sport: str) -> bool:
    """An edit of the athlete's (given, applied or not: the edit itself is checked against the plan's rules) of
    `sport` (or of no sport) touches week w: long_said asks the week for no long session then (the edit says
    why)."""
    days = w.days()
    for o in overrides:
        day = o.date
        if day is None and len(o.key) >= 8 and o.key[:8].isdigit():
            day = dt.date(int(o.key[:4]), int(o.key[4:6]), int(o.key[6:8]))
        if o.sport in (None, sport) and (
            day in days or o.date_b in days or o.week_start == w.start or o.kind == "long_run_day"
        ):
            return True
    return False


def long_rule_small(w: Week, sport: str, low: float) -> bool:
    """long_said's small(week) of a sport's own week w: a normal week whose long target is under `low` (the
    shortest long session its planner places), a deload whose long_ref (the long session it scales) is."""
    if sport == "run":
        ref = float(w.long_target if w.kind == "normal" else w.long_ref)
    else:
        sw = w.volumes.get(sport) or SportWeek()
        ref = float(sw.long_target if w.kind == "normal" else sw.long_ref)
    return ref < low - 1e-6


def long_said(
    weeks: Sequence[Week],
    warnings: Sequence[Mapping[str, Any]],
    sport: str,
    *,
    kind_of: Optional[Callable[[Week], str]] = None,
    small: Optional[Callable[[Week], bool]] = None,
    exempt: Optional[Callable[[Week], bool]] = None,
    rule: str = "long_said",
) -> Dict[str, Any]:
    """The plan-wide check long_said (owner's Claude-app test, 5.6): every normal or deload week of a sport the plan
    gives long sessions to holds a long session of it, or a warning dated in the week says why (says_long_gone).
    A deload week's long swim the deload factor took under the 1500 m minimum went with no word, and so did a
    layout's long ride slot the planner left unused. kind_of(week): the week's kind on the sport's own grid
    (its B weeks); small(week): a week with no long session by the sport's own rule 3, which needs no word (a
    normal week's long target under the shortest long session the planner places; a deload's long_ref, the long
    session it scales, under it: no long session before it); exempt(week): a week whose calendar, B race,
    blocked dates or the athlete's edits say why."""
    problems: List[str] = []
    mine = [s for w in weeks for s in w.sessions if (s.sport or "run") == sport]
    if not any(s.role == "long" for s in mine):
        return {"id": rule, "ok": True, "detail": "", "problems": []}
    said = {d for x in warnings if says_long_gone(x, sport) for d in x.get("dates") or []}
    for w in weeks:
        kind = kind_of(w) if kind_of is not None else w.kind
        if w.history or kind not in ("normal", "deload"):
            continue
        if any(s.role == "long" and (s.sport or "run") == sport for s in w.sessions):
            continue
        if any(d.isoformat() in said for d in w.days()):
            continue
        if (small is not None and small(w)) or (exempt is not None and exempt(w)):
            continue
        problems.append(f"week {w.number} ({kind}): no {LONG_NOUN[sport]} and no warning says why")
    return {"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def deload_lower_problems(
    weeks: Sequence[Week],
    ctx: Context,
    sport: str,
    amount: Callable[[Week], float],
    credit: Callable[[Week], float],
    slack: Callable[[Week], float],
    unit: Callable[[float], str],
) -> List[str]:
    """The invariant deload_lower (L1, 1.2.0 decision): a deload week of `sport` places no more than the normal
    week right before it as placed (amount) with what that week counts besides (credit: its calendar's share,
    rule 7's cut; the load cap's cut, which can come after the deload was placed: a later pass, or a plan of
    several sports' combined cap),
    within slack(deload) of rounding. Not for a week kept as stored, nor a pair the athlete's edits, a blocked date
    or a B race touches (they say why themselves)."""
    out: List[str] = []
    real = [w for w in weeks if w.kind != "week0"]
    for prev, w in zip(real, real[1:]):
        if prev.kind != "normal" or w.kind != "deload" or w.history or prev.history:
            continue
        days = prev.days() + w.days()
        if (
            any(d in ctx.inputs.blocked_dates or ctx.b_race_on(d) is not None for d in days)
            or edited_week(prev, ctx.inputs.overrides, sport)
            or edited_week(w, ctx.inputs.overrides, sport)
        ):
            continue
        # a plan of several sports routes the edits to the planners, whose own inputs hold none: the applied ones
        # and the sessions an edit changed or removed
        edits = list(ctx.applied_overrides)
        edited = set(ctx.cap_as) | set(ctx.cap_ghosts)
        if (
            edited_week(prev, edits, sport)
            or edited_week(w, edits, sport)
            or any(s.key in edited for s in prev.sessions + w.sessions)
        ):
            continue
        have, ref = amount(w), amount(prev) + credit(prev)
        if have > ref + slack(w) + 1e-6:
            out.append(
                f"week {w.number}: the deload places {unit(have)}, more than the normal week before it ({unit(ref)})"
            )
    return out


# --- feasibility (Engine v1 item 8) ---------------------------------------------------------------------------


def feasibility(
    inputs: PlanInputs,
    snap: Snapshot,
    weeks_to_race: Optional[int],
    peak_km: Optional[float],
    longest_planned_km: Optional[float],
    km0_km: Optional[float],
    rules: Mapping[str, Any] = RULES,
) -> Dict[str, Any]:
    """Checks that warn or fail; never changes the plan. verdict: feasible | ambitious | unrealistic."""
    f = rules["feasibility"][inputs.rules_distance]
    dist = inputs.race_m
    lt = snap.lt_speed_mps
    pred = race_prediction(inputs, snap)
    goal = inputs.goal_time_s
    checks: List[Dict[str, Any]] = []
    missing: List[str] = []

    def check(cid: str, level: str, failed: bool, value: Any, limit: Any) -> None:
        checks.append({"id": cid, "level": level, "ok": not failed, "value": value, "limit": limit})

    if weeks_to_race is not None:
        check("weeks", "fail", weeks_to_race < int(f["min_weeks"]), weeks_to_race, int(f["min_weeks"]))
    if km0_km is not None:
        check("base_km", "warn", km0_km < float(f["min_km0"]), km0_km, float(f["min_km0"]))
    if peak_km is not None:
        check("peak_km", "warn", peak_km < float(f["min_peak_km"]), peak_km, float(f["min_peak_km"]))
    if longest_planned_km is not None:  # None: unknown (no plan); 0: the plan has no long run, not feasible
        check(
            "long_run_km",
            "warn" if longest_planned_km > 0 else "fail",
            longest_planned_km < float(f["min_long_km"]),
            longest_planned_km,
            float(f["min_long_km"]),
        )
    if goal:
        if lt is not None:
            ratio = round((dist / goal) / lt, 3)
            check("goal_vs_threshold", "fail", ratio > float(f["max_goal_of_lt"]), ratio, float(f["max_goal_of_lt"]))
        else:
            missing.append("goal_vs_threshold")
        if pred:
            pct = round(100.0 * (pred - goal) / pred, 1)
            fr = rules["feasibility"]
            check("goal_vs_prediction", "warn", pct > float(fr["ambitious_pct"]), pct, float(fr["ambitious_pct"]))
            check("goal_unrealistic", "fail", pct > float(fr["unrealistic_pct"]), pct, float(fr["unrealistic_pct"]))
        else:
            missing.append("goal_vs_prediction")
    corrected = corrected_goal_s(inputs, snap, rules)  # marathon_pace() uses it too
    failed = [c for c in checks if not c["ok"]]
    verdict = "unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible"
    return {
        "verdict": verdict,
        "checks": checks,
        "corrected_goal_s": corrected,
        "corrected_goal": hms(corrected) if corrected else None,
        "missing": missing,
    }


# --- the answer -----------------------------------------------------------------------------------------------


def step_json(st: Step, paces: Paces) -> Dict[str, Any]:
    if st.kind == "repeat":
        return {"type": "repeat", "times": st.times, "steps": [step_json(c, paces) for c in st.children]}
    out: Dict[str, Any] = {"type": st.kind}
    if st.end == "distance":
        out["distance_m"] = int(round(st.value))
    else:
        out["time_s"] = int(round(st.value))
    band = paces.band(st.band)
    if band is not None:
        out["speed_mps"] = [band[0], band[1]]
        out["pace"] = band_text(band)
    elif st.band:
        out["target"] = st.band
    return out


# a run that is not the A race (release review RL-3): the "mp" band named by the standalone race whose pace it is
LEG_PACE_LABELS = (
    ("marathon", "standalone marathon pace"),
    ("half", "half-marathon pace"),
    ("10k", "10K pace"),
    ("5k", "5K pace"),
)


def leg_pace_label(inputs: PlanInputs) -> str:
    """How the structure text names the "mp" band of a run planner whose race is not the A race: a triathlon's
    run leg or a supporting sport's runs (plan_multi.RunPlanner). The band is the standalone race's pace at that
    distance (Garmin's prediction, by Riegel for another length), not the pace of the race the plan is for (a
    70.3's run off the bike is slower than a standalone half), so it is named by that distance: "standalone
    marathon pace" (1.2.0 live test: a full's taper said "mp", the race's own marathon pace, at the standalone
    marathon's band), "half-marathon pace", "10K pace", "5K pace" (within 1%: a 70.3's 21.1 km leg is the half),
    else "standalone race pace". Before, mp_label called a 70.3's half-marathon band "race pace", about 1 min/km
    faster than the plan's own race_estimate."""
    for name, label in LEG_PACE_LABELS:
        if abs(float(inputs.race_m) - float(DISTANCES[name])) <= 0.01 * float(DISTANCES[name]):
            return label
    return "standalone race pace"


def structure_text(s: Session, paces: Paces) -> str:
    def one(st: Step) -> str:
        if st.kind == "repeat":
            return f"{st.times} x (" + ", ".join(one(c) for c in st.children) + ")"
        # C13: a time step of whole minutes, 10 min or more (a brick run's 45 min), in minutes, not seconds
        size = (
            f"{km(st.value)} km"
            if st.end == "distance" and st.value >= 1000
            else (
                f"{int(st.value)} m"
                if st.end == "distance"
                else f"{int(st.value) // 60} min"
                if st.value >= 600 and int(st.value) % 60 == 0
                else f"{int(st.value)} s"
            )
        )
        band = paces.mp_label if st.band == "mp" else st.band
        what = {"warmup": "warm-up", "cooldown": "cool-down", "recovery": "jog"}.get(st.kind, band or "run")
        pace = band_text(paces.band(st.band))
        return f"{size} {what}" + (f" at {pace}/km" if pace and st.kind != "recovery" else "")

    return ", ".join(one(st) for st in s.steps)


def invariants_answer(inv: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """A plan answer's "invariants" block from the checked invariants: ok, failed, checked, not_enforced and held,
    in that order. Every planner builds it here (1.4.1 review R6: five copies before)."""
    return {
        "ok": all(i["ok"] for i in inv),
        "failed": [i for i in inv if not i["ok"]],
        "checked": [i["id"] for i in inv if not i.get("not_enforced")],
        "not_enforced": [{"id": i["id"], "detail": i["detail"]} for i in inv if i.get("not_enforced")],
        "held": [
            {
                "id": i["id"],
                "days": len(i["held"]),
                "detail": "above the limit with nothing left to cut: " + "; ".join(i["held"][:5]),
            }
            for i in inv
            if i.get("held")
        ],
    }


def note_missing_load(load: Optional["LoadModel"], missing: List[str]) -> None:
    """The planned-load model's gaps in the answer's missing: training_load without a per-minute load (lpm),
    else garmin_load without Garmin's own load to check it against (shared by every planner, review R6)."""
    if load is not None and not load.lpm:
        missing.append("training_load")
    elif load is not None and not load.checks:
        missing.append("garmin_load")


def b_race_json(s: Session) -> Dict[str, Any]:
    """A B race of any sport as the swim, ride and multisport plans show it (its kind as the structure)."""
    return {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "km": 0.0,
        "minutes": None,
        "pace": None,
        "hard_or_long": True,
        "structure": s.note,
        "steps": [],
    }


def session_json(s: Session, paces: Paces) -> Dict[str, Any]:
    if s.raw is not None:  # a rebuilt plan's day up to today: as stored
        return copy.deepcopy(s.raw)
    secs = session_seconds(s, paces)
    main = next((st for st in _leaves(s.steps) if st.kind == "interval"), None)
    out = {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "km": km(s.distance),
        "minutes": int(round(secs / 60)) if secs is not None and s.role != "b_race" else None,
        "pace": band_text(paces.band(main.band)) if main is not None else None,
        "hard_or_long": s.hard_or_long,
        "structure": structure_text(s, paces) if s.steps else s.note,
        "steps": [step_json(st, paces) for st in s.steps],
    }
    if s.advice:  # only on the sessions that carry one (rule 7's notes), so other plans keep their bytes
        out["note"] = s.advice
    if s.sport != "run":  # v4: only on the sessions of another sport, so run plans keep their bytes
        out["sport"] = s.sport
    return out


def week_json(w: Week, paces: Paces) -> Dict[str, Any]:
    if w.raw is not None:  # a rebuilt plan's week that ended by today: as stored
        return copy.deepcopy(w.raw)
    longs = [s.distance for s in w.sessions if s.role == "long"]
    return {
        "week": w.number,
        "start": w.start.isoformat(),
        "end": w.end.isoformat(),
        "phase": w.phase,
        "kind": w.kind,
        "target_km": km(w.target),
        "planned_km": shown_km(s for s in w.sessions if s.counts),
        "long_km": km(max(longs)) if longs else None,
        "sessions": [session_json(s, paces) for s in w.sessions],
    }


# --- the plan rules on a stored plan (plan_review) ---------------------------------------------------------------
#
# plan_review patches a stored plan (its session JSON; no Week objects) and checks the patch against the three plan
# rules a shortening can break: the long-session step (rule 3), the shortest session and 80% easy. These are the
# planners' own checks on that JSON: the same step chain as the invariants (long_step_chain: the reference is the
# last normal week's long session that counts, rule 7's holds around a B race and the last late_long_days before
# the race left out, no step after a gap week, a reduced week's long session at most the peak one), the same hard
# seconds (hard_seconds on the stored steps, plan_bike.quality_seconds, plan_swim.week_hard_m) and the same limits,
# so the review and the engine cannot read one plan differently (review 1.2.4: the review's own copies refused or
# cut what the engine allows on 6 of the 19 golden plans). Each problem is keyed by its week's start (a short
# session by its date), so a patch is checked week by week.


@dataclasses.dataclass(frozen=True)
class LongWeek:
    """One week of a stored plan for rule 3's long-session step, in the sport's unit: its start (ISO), kind, its
    longest long session (None without one); counts: that session is a step reference (late_long_days or more
    before the race, and rule 7 does not hold it); peak: it may be the peak one (late_long_days or more before the
    race); gap: rule 3's gap week (the next normal week's long session gets no step)."""

    start: str
    kind: str
    long: Optional[float]
    counts: bool = False
    peak: bool = False
    gap: bool = False


def long_step_chain(
    weeks: Sequence[LongWeek], step: float, start: Optional[float], eps: float, floor: float = 0.0
) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-session step over a plan's weeks, as the invariants check it: a normal week's long session at
    most the reference + `step` (+ 0 after a gap week), the reference the last normal week's long session that
    counts (at least `floor`; from `start`, or unknown until the first such session when None), and a reduced
    week's long session at most the peak one. (problems {week start: (long, limit)}, limits {normal week start: the
    most its long session may be, where the reference is known})."""
    problems: Dict[str, Tuple[float, float]] = {}
    limits: Dict[str, float] = {}
    ref = start
    peak = 0.0
    gap = False
    for w in weeks:
        if w.kind == "week0":
            continue
        if w.kind == "normal":
            if ref is not None:
                limit = max(ref, floor) + (0.0 if gap else step)
                limits[w.start] = limit
                if w.long is not None and w.long > limit + eps:
                    problems[w.start] = (w.long, limit)
            if w.long is not None and w.counts:
                ref = w.long
            if w.long is not None and w.peak:
                peak = max(peak, w.long)
        elif w.long is not None and peak > 0 and w.long > peak + eps:
            problems[w.start] = (w.long, peak)
        if w.long is not None and w.kind == "normal":
            gap = False
        elif w.long is None and w.gap:
            gap = True
    return problems, limits


def b_windows_of_answer(items: Any) -> List[BWindow]:
    """The B windows of a plan answer's "b_races" (b_races_answer: each planned-around B race, its mini-taper and
    recovery days); an item that is not one is left out."""

    def days(pair: Any) -> Tuple[dt.date, ...]:
        if not isinstance(pair, list) or len(pair) != 2:
            return ()
        first, last = dt.date.fromisoformat(str(pair[0])), dt.date.fromisoformat(str(pair[1]))
        return tuple(first + dt.timedelta(days=i) for i in range((last - first).days + 1))

    out: List[BWindow] = []
    for b in items if isinstance(items, list) else []:
        try:
            out.append(
                BWindow(
                    BRace(dt.date.fromisoformat(str(b["date"])), str(b["kind"])),
                    days(b.get("mini_taper")),
                    days(b.get("recovery")),
                )
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def stored_sessions(week: Mapping[str, Any], sport: str) -> List[Dict[str, Any]]:
    """A stored week's sessions of `sport` (its "sport", else run), the races left out."""
    return [
        s
        for s in week.get("sessions") or []
        if isinstance(s, dict)
        and s.get("role") not in ("race", "b_race")
        and plan_sports.session_sport(s, by_slot=False) == sport
    ]


def stored_weeks(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    weeks = plan.get("weeks")
    return [w for w in weeks if isinstance(w, dict)] if isinstance(weeks, list) else []


def stored_race_day(plan: Mapping[str, Any]) -> Optional[dt.date]:
    """The A race's day of a stored plan (a fitness plan: its last day), None when it has none."""
    for raw in (
        (plan.get("race") or {}).get("date") if isinstance(plan.get("race"), dict) else None,
        (plan.get("fitness") or {}).get("end_date") if isinstance(plan.get("fitness"), dict) else None,
    ):
        if raw:
            try:
                return dt.date.fromisoformat(str(raw))
            except ValueError:
                continue
    return None


def stored_steps(raw: Any, band_of: Callable[[Mapping[str, Any]], Optional[str]]) -> Tuple[Step, ...]:
    """The Step tuple of a stored session's "steps" (step_json's inverse: a repeat with its children, a distance or
    a timed step); band_of names each leaf's band."""
    out: List[Step] = []
    for st in raw if isinstance(raw, list) else []:
        if not isinstance(st, dict):
            continue
        if st.get("type") == "repeat":
            out.append(Step("repeat", times=int(st.get("times") or 1), children=stored_steps(st.get("steps"), band_of)))
        elif "time_s" in st:
            out.append(Step(str(st.get("type")), "time", float(st.get("time_s") or 0.0), band_of(st)))
        else:
            out.append(Step(str(st.get("type")), "distance", float(st.get("distance_m") or 0.0), band_of(st)))
    return tuple(out)


class _StoredStepPaces(Paces):
    """The pace bands a stored plan's run steps carry (step_json wrote each as Paces.band gave it), by the band
    name history_session gives the step: hard_seconds then times each step as the plan did. No LT speed when the
    week is counted in metres (a plan built without one, or a week with a step whose pace the plan does not
    store)."""

    def __init__(self, bands: Mapping[str, Tuple[float, float]], timed: bool, rules: Mapping[str, Any]) -> None:
        super().__init__(MetersPerSecond(1.0) if timed else None, None, rules)
        self._stored = dict(bands)

    def raw_band(self, name: Optional[str]) -> Optional[Tuple[float, float]]:
        if name is None or self.lt is None:
            return None
        return self._stored.get(name)


def _stored_bands(raw: Any, steps: Sequence[Step], out: Dict[str, Tuple[float, float]]) -> None:
    """The speeds of each band among a stored session's steps (`raw`) read as `steps` (history_session)."""
    entries = [r for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []
    for st, r in zip(steps, entries):
        if st.kind == "repeat":
            _stored_bands(r.get("steps"), st.children, out)
            continue
        speed = r.get("speed_mps")
        if st.band and isinstance(speed, list) and len(speed) == 2:
            out.setdefault(st.band, (float(speed[0]), float(speed[1])))


def stored_run_hard(
    runs: Sequence[Mapping[str, Any]],
    plan_bands: Mapping[str, Tuple[float, float]],
    timed: bool,
    rules: Mapping[str, Any],
) -> Tuple[float, float]:
    """(quality, all) of a stored week's runs by hard_seconds, each run read by history_session (its steps' bands,
    as a rebuild reads a stored week) and timed at the speeds its own steps carry (a band it has no step of, at the
    plan's: `plan_bands`). A work step whose pace the plan does not store (race-pace work without a marathon pace:
    the planner timed it at its race estimate, which the stored plan does not carry) leaves the week in metres."""
    sessions: List[Tuple[Session, Dict[str, Tuple[float, float]]]] = []
    for raw in runs:
        s = history_session(raw)
        if s is None or not s.counts:
            continue
        own: Dict[str, Tuple[float, float]] = {}
        _stored_bands(raw.get("steps"), s.steps, own)
        sessions.append((s, own))
    timed = timed and all(
        st.end == "time" or st.band is None or st.band in {**plan_bands, **own}
        for s, own in sessions
        for st in _leaves(s.steps)
    )
    hard = total = 0.0
    for s, own in sessions:
        h, t = hard_seconds(s, _StoredStepPaces({**plan_bands, **own}, timed, rules))
        hard, total = hard + h, total + t
    return hard, total


def _stored_gap(w: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], inputs: Optional[PlanInputs]) -> bool:
    """long_gap on a stored week: a normal or deload week without a long run that has no run, or a blocked run
    day (the calendar's long run standing in is not in the stored plan: the week counts as a gap then too)."""
    if w.get("kind") not in ("normal", "deload") or any(s.get("role") == "long" for s in runs):
        return False
    if not runs:
        return True
    if inputs is None:
        return False
    run_days = set(inputs.run_days) - set(inputs.rest_days)
    start = dt.date.fromisoformat(str(w.get("start")))
    return any(
        start + dt.timedelta(days=i) in inputs.blocked_dates and (start + dt.timedelta(days=i)).weekday() in run_days
        for i in range(7)
    )


def stored_run_steps(
    plan: Mapping[str, Any], inputs: Optional[PlanInputs]
) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-run step on a stored plan's runs (long_step_chain in metres, from the longest run of the last
    8 weeks, never under the easy minimum; rule 7's holds from the answer's "b_races"): (problems, limits) by week
    start. `inputs` (the stored echo's) give the distance's rules, the long-run day and the blocked days (None:
    the general rules)."""
    rules = rules_for(RULES, inputs) if inputs is not None else RULES
    long_wd = long_run_weekday(inputs) if inputs is not None else 6
    race_day = stored_race_day(plan)
    windows = b_windows_of_answer(plan.get("b_races"))
    late = int(rules["late_long_days"])
    chain: List[LongWeek] = []
    for w in stored_weeks(plan):
        runs = stored_sessions(w, "run")
        longs = [s for s in runs if s.get("role") == "long"]
        lmax = max((float(s.get("km") or 0.0) * 1000.0 for s in longs), default=None)
        counts = peak = False
        if longs:
            day = dt.date.fromisoformat(str(longs[0].get("date")))
            peak = race_day is None or (race_day - day).days >= late
            counts = peak and all(b_window_side(rules, bw, day, long_wd) is None for bw in windows)
        chain.append(
            LongWeek(str(w.get("start")), str(w.get("kind")), lmax, counts, peak, _stored_gap(w, runs, inputs))
        )
    raw = plan.get("start")
    longest = raw.get("longest_run_8w_km") if isinstance(raw, dict) else None
    first = (
        max(float(longest) * 1000.0, float(rules["easy_min_km"]) * 1000.0)
        if isinstance(longest, (int, float)) and not isinstance(longest, bool)
        else None
    )
    return long_step_chain(chain, float(rules["long_step_m"]), first, EPS_M)


def stored_run_problems(plan: Mapping[str, Any], inputs: Optional[PlanInputs]) -> Dict[str, Dict[str, str]]:
    """Rules 3, 4 and 9 on a stored plan's runs, as _invariant_problems checks them: long_step (stored_run_steps),
    easy_min_km (a long run under the easy minimum: the part of long_cap a shortening can break) and easy_share
    (hard_seconds of each week's runs). {rule: {week start, or a long run's date: detail}}."""
    rules = rules_for(RULES, inputs) if inputs is not None else RULES
    easy_min = float(rules["easy_min_km"]) * 1000.0
    weeks = stored_weeks(plan)
    plan_bands: Dict[str, Tuple[float, float]] = {}
    for w in weeks:
        for raw in stored_sessions(w, "run"):
            read = history_session(raw)
            if read is not None:
                _stored_bands(raw.get("steps"), read.steps, plan_bands)
    out: Dict[str, Dict[str, str]] = {"long_step": {}, "easy_min_km": {}, "easy_share": {}}
    for w in weeks:
        if w.get("kind") == "week0":
            continue
        runs = stored_sessions(w, "run")
        for s in runs:
            if s.get("role") == "long" and float(s.get("km") or 0.0) * 1000.0 < easy_min - EPS_M:
                out["easy_min_km"][str(s.get("date"))] = f"{s.get('date')}: long run {s.get('km')} km"
        hard, total = stored_run_hard(runs, plan_bands, bool(plan_bands), rules)
        if easy_share_over(hard, total, float(rules["easy_share_min"])):
            out["easy_share"][str(w.get("start"))] = (
                f"week of {w.get('start')}: {round(100 * (1 - hard / total))}% easy"
            )
    for start, (long, limit) in stored_run_steps(plan, inputs)[0].items():
        out["long_step"][start] = f"week of {start}: long {km(long)} km > {km(limit)} km"
    return out


def content_hash(rules_version: int, inputs: Mapping[str, Any], weeks: Any) -> str:
    text = json.dumps(
        {"rules_version": rules_version, "inputs": inputs, "weeks": weeks},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def summary(weeks: Sequence[Week]) -> Dict[str, Optional[float]]:
    real = [w for w in weeks if w.kind != "week0"]
    longs = [s.distance for w in real for s in w.sessions if s.role == "long"]
    return {
        "peak_km": max((shown_km(s for s in w.sessions if s.counts) for w in real), default=0.0),  # rule 8
        "peak_long_km": km(max(longs)) if longs else None,
        "weeks": float(len(real)),
    }


def race_block(inputs: PlanInputs, paces: Optional[Paces] = None) -> Dict[str, Any]:
    """The answer's "race": its date, distance and goal, and in a plan the race pace: marathon_pace (its v3 name)
    for the marathon and the half, race_pace for every other distance (app test 8b: a 5K, 10K or custom race
    answered marathon_pace too, beside race_pace). v4: a custom distance adds distance_km."""
    out: Dict[str, Any] = {"date": inputs.race_date.isoformat(), "distance": inputs.race_distance}
    if inputs.race_distance == "custom":
        out["distance_km"] = round(float(inputs.race_m) / 1000.0, 3)
    out["goal_time"] = hms(inputs.goal_time_s) if inputs.goal_time_s else None
    if paces is not None:
        pace = pace_text(paces.mp) if paces.mp else None
        out["marathon_pace" if inputs.race_distance in ("marathon", "half") else "race_pace"] = pace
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


def _classified(plan: Mapping[str, Any], rules: Mapping[str, Any]) -> List[Tuple[Dict[str, Any], List[str], List[str]]]:
    """merged_invariants' split: (_invariant_problems' entry, its new problems, its history problems)."""
    weeks: List[Week] = plan["_check"]["weeks"]
    ctx: Context = plan["_check"]["ctx"]
    today = ctx.snapshot.today
    cut = [
        dataclasses.replace(w, sessions=[s for s in w.sessions if s.date <= today]) for w in weeks if w.start <= today
    ]
    before = {
        i["id"]: set(i.get("problems") or [])
        for i in _invariant_problems({"_check": {"weeks": cut, "ctx": ctx}}, rules)
    }
    added_quality = {w.number for w in weeks for s in w.sessions if s.date > today and s.role in QUALITY_ROLES}

    def old(rule: str, problem: str) -> bool:
        if problem in before.get(rule, set()):
            return True
        if rule != "easy_share" or not problem.startswith("week ") or ":" not in problem:
            return False
        subject = problem.split(":", 1)[0]
        number = subject.split(" ", 1)[1]
        return (
            number.isdigit()
            and int(number) not in added_quality
            and any(p.split(":", 1)[0] == subject for p in before.get(rule, set()))
        )

    out: List[Tuple[Dict[str, Any], List[str], List[str]]] = []
    for i in _invariant_problems(plan, rules):
        problems = list(i.get("problems") or [])
        history = [p for p in problems if old(i["id"], p)]
        out.append((i, [p for p in problems if p not in history], history))
    return out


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
