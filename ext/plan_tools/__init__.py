"""The training-plan tools (PLAN_TOOLS=on): plan_assess, plan_preview and plan_get. All three only read.

plan_assess and plan_preview read the athlete's numbers from Garmin (fetch_snapshot: the last 8 full weeks of
runs, the lactate threshold, Garmin's race predictions and VO2max, the calendar up to the race) and hand them
to plan_engine's fixed rules; a chat model explains the answer and changes no number. Since rules v2 they also
read every sport's recorded activities with Garmin's training load and Garmin's acute/chronic load on three
check days (the planned all-sport ACWR), and plan_preview with a course_id reads that one course (race pacing).
plan_preview also stores the preview as a draft in Postgres (plan_store; a preview with the same content stores nothing new),
so plan_get can show it again without Garmin (only the plans of the account the history index recorded in
history.meta; none while it has recorded none). Nothing is written to Garmin: the plan's workouts appear only
as the "window" text, rendered from the exact Garmin workout JSON (plan_dto) a later release would send.

register(adder, cfg, get_client, *, writes=False) is called by feature_startup like history_tools.register.
With `writes` (PLAN_WRITES=on) plan_preview also issues a commit token and plan_writes registers plan_commit
and plan_cancel (plan_writes/__init__.py says how they write).

Errors: a bad argument answers "Invalid input: <fixed detail>" (never the value); a Garmin failure of the
first call answers like the status tools ("Error: <source phrase>"); a database failure answers a fixed
"No data:" text. Nothing here logs a value from Garmin or from the caller.
"""

from __future__ import annotations

import asyncio as asyncio
import dataclasses as dataclasses
import datetime as dt
import json as json
import logging as logging
import math as math
import re as re
import threading as threading
import time as time
import weakref as weakref
from typing import Any as Any
from typing import Callable as Callable
from typing import Dict as Dict
from typing import Iterable as Iterable
from typing import List as List
from typing import Mapping as Mapping
from typing import Optional as Optional
from typing import Sequence as Sequence
from typing import Set as Set
from typing import Tuple as Tuple

import activity_feedback as af
import course_profile as course_profile
import daily_status as ds  # noqa: F401 - plan_tools.ds, as before the split
import plan_bike as pb  # noqa: F401 - plan_tools.pb, as before the split
import plan_dto as plan_dto
import plan_engine as pe
import plan_fitness as plan_fitness
import plan_sports as sp  # noqa: F401 - plan_tools.sp, as before the split
import plan_swim as plan_swim
import plan_tri as plan_tri
import plan_store as ps
import plan_tracking as plan_tracking
import status_common as sc
import tool_errors as tool_errors
import wire as wire

from plan_tools.texts import (
    _ARGS as _ARGS,
    _CRITIC as _CRITIC,
    _INTAKE as _INTAKE,
    ACCEPT_NOTE as ACCEPT_NOTE,
    ACTIVITY_ALONE_DETAIL as ACTIVITY_ALONE_DETAIL,
    ACTIVITY_CLEAR_DETAIL as ACTIVITY_CLEAR_DETAIL,
    ACTIVITY_DAYS_DETAIL as ACTIVITY_DAYS_DETAIL,
    ACTIVITY_DESCRIPTION as ACTIVITY_DESCRIPTION,
    ACTIVITY_LIMIT as ACTIVITY_LIMIT,
    ACTIVITY_ONLY_DETAIL as ACTIVITY_ONLY_DETAIL,
    ACTIVITY_PAIN_DETAIL as ACTIVITY_PAIN_DETAIL,
    ACTIVITY_SWIM_DETAIL as ACTIVITY_SWIM_DETAIL,
    ACTIVITY_UNKNOWN_DETAIL as ACTIVITY_UNKNOWN_DETAIL,
    ASSESS_DESCRIPTION as ASSESS_DESCRIPTION,
    CLEAR_ONLY_DETAIL as CLEAR_ONLY_DETAIL,
    FEEDBACK_DESCRIPTION as FEEDBACK_DESCRIPTION,
    GET_DESCRIPTION as GET_DESCRIPTION,
    HISTORY_WEEKS as HISTORY_WEEKS,
    HOLD_PAIN as HOLD_PAIN,
    log as log,
    MAX_B_RACES as MAX_B_RACES,
    MAX_BLOCKED as MAX_BLOCKED,
    MAX_OVERRIDES as MAX_OVERRIDES,
    MAX_PLAN_DAYS as MAX_PLAN_DAYS,
    MIN_PLAN_DAYS as MIN_PLAN_DAYS,
    no_account_text as no_account_text,
    NOTE as NOTE,
    NOTE_ACCEPT as NOTE_ACCEPT,
    NOTE_ACTIVITY as NOTE_ACTIVITY,
    NOTE_ACTIVITY_CLEARED as NOTE_ACTIVITY_CLEARED,
    NOTE_ACTIVITY_HELD as NOTE_ACTIVITY_HELD,
    NOTE_ACTIVITY_NOTHING as NOTE_ACTIVITY_NOTHING,
    NOTE_CARRIED as NOTE_CARRIED,
    NOTE_CARRIED_NO_CHANGE as NOTE_CARRIED_NO_CHANGE,
    NOTE_CONTINUED as NOTE_CONTINUED,
    NOTE_DAY as NOTE_DAY,
    NOTE_DAY_CLEARED as NOTE_DAY_CLEARED,
    NOTE_DAY_NOTHING as NOTE_DAY_NOTHING,
    NOTE_DAY_PAIN as NOTE_DAY_PAIN,
    NOTE_DAY_PLAN as NOTE_DAY_PLAN,
    NOTE_DAY_HELD as NOTE_DAY_HELD,
    NOTE_DAY_SHARP as NOTE_DAY_SHARP,
    NOTE_DRAFT as NOTE_DRAFT,
    NOTE_EDITS_STAY as NOTE_EDITS_STAY,
    NOTE_FEEDBACK as NOTE_FEEDBACK,
    NOTE_HOLD as NOTE_HOLD,
    NOTE_HELD as NOTE_HELD,
    NOTE_HOLD_SHARP as NOTE_HOLD_SHARP,
    NOTE_KEEP_PAIN as NOTE_KEEP_PAIN,
    NOTE_KEEP_PAIN_CHECKIN as NOTE_KEEP_PAIN_CHECKIN,
    NOTE_LINKS as NOTE_LINKS,
    NOTE_NEWER as NOTE_NEWER,
    NOTE_NO_CHANGE as NOTE_NO_CHANGE,
    NOTE_NO_OVERRIDE as NOTE_NO_OVERRIDE,
    NOTE_NOT_SAVED as NOTE_NOT_SAVED,
    NOTE_PROPOSED as NOTE_PROPOSED,
    NOTE_RED_FLAG_TODAY as NOTE_RED_FLAG_TODAY,
    NOTE_RULES as NOTE_RULES,
    NOTE_STORED as NOTE_STORED,
    OWN_PREFIX as OWN_PREFIX,
    PREVIEW_DESCRIPTION as PREVIEW_DESCRIPTION,
    TEXT_ACTIVITY_GARMIN as TEXT_ACTIVITY_GARMIN,
    TEXT_ACTIVITY_INCOMPLETE as TEXT_ACTIVITY_INCOMPLETE,
    TEXT_DB as TEXT_DB,
    TEXT_DRAFT as TEXT_DRAFT,
    TEXT_GOAL_CHANGED as TEXT_GOAL_CHANGED,
    TEXT_NO_ACCOUNT as TEXT_NO_ACCOUNT,
    TEXT_NO_ACCOUNT_LOCAL as TEXT_NO_ACCOUNT_LOCAL,
    TEXT_NO_OPEN_SESSION as TEXT_NO_OPEN_SESSION,
    TEXT_NO_OPEN_SESSION_SHARP as TEXT_NO_OPEN_SESSION_SHARP,
    TEXT_NO_PLAN as TEXT_NO_PLAN,
    TEXT_NOT_FOUND as TEXT_NOT_FOUND,
    TEXT_STARTING as TEXT_STARTING,
    TOOL_NAMES as TOOL_NAMES,
    TRAINING_ONLY as TRAINING_ONLY,
    WHY_FITNESS_OVER as WHY_FITNESS_OVER,
    WINDOW_DAYS as WINDOW_DAYS,
)
from plan_tools.parse import (
    _commit_days as _commit_days,
    _COURSE_ID_RE as _COURSE_ID_RE,
    _DATE_RE as _DATE_RE,
    _GOAL_RE as _GOAL_RE,
    _items as _items,
    _optional_number as _optional_number,
    _OVERRIDE_FIELDS as _OVERRIDE_FIELDS,
    _override_number as _override_number,
    _SPORT_NAMES as _SPORT_NAMES,
    _WEEKDAY_NAMES as _WEEKDAY_NAMES,
    BadInput as BadInput,
    parse_b_races as parse_b_races,
    parse_bike_km as parse_bike_km,
    parse_blocked as parse_blocked,
    parse_course_id as parse_course_id,
    parse_date as parse_date,
    parse_days as parse_days,
    parse_distance_km as parse_distance_km,
    parse_goal as parse_goal,
    parse_overrides as parse_overrides,
    parse_plan_id as parse_plan_id,
    parse_plan_sports as parse_plan_sports,
    parse_sport as parse_sport,
    parse_weekday as parse_weekday,
    SPORTS as SPORTS,
)
from plan_tools.inputs import (
    _activity_day as _activity_day,
    _days_text as _days_text,
    _race_distance as _race_distance,
    _run_limits as _run_limits,
    _SWIM_DISTANCE_RE as _SWIM_DISTANCE_RE,
    _SWIM_PACE_RE as _SWIM_PACE_RE,
    _with_quality_given as _with_quality_given,
    check_days_left as check_days_left,
    DAY_NOUNS as DAY_NOUNS,
    fitness_inputs as fitness_inputs,
    parse_pool_length as parse_pool_length,
    parse_sport_hours as parse_sport_hours,
    parse_swim_distance as parse_swim_distance,
    parse_swim_threshold as parse_swim_threshold,
    plan_inputs as plan_inputs,
    POOL_LENGTHS as POOL_LENGTHS,
    stored_day as stored_day,
    swim_activities as swim_activities,
    SWIM_ARGS as SWIM_ARGS,
    swim_fields as swim_fields,
    swim_inputs as swim_inputs,
    tri_fields as tri_fields,
)
from plan_tools.snapshot import (
    _entry_day as _entry_day,
    _garmin_id as _garmin_id,
    _HISTORY_VOLUME as _HISTORY_VOLUME,
    _own_entry as _own_entry,
    activity_loads as activity_loads,
    bike_thresholds as bike_thresholds,
    CALENDAR_DETAIL_DAYS as CALENDAR_DETAIL_DAYS,
    calendar_details as calendar_details,
    course_of as course_of,
    COURSE_PATH as COURSE_PATH,
    fetch_snapshot as fetch_snapshot,
    fixed_sessions as fixed_sessions,
    garmin_loads as garmin_loads,
    HR_ZONES_PATH as HR_ZONES_PATH,
    load_call_name as load_call_name,
    MAX_CALENDAR_DETAILS as MAX_CALENDAR_DETAILS,
    own_workout_ids as own_workout_ids,
    predictions as predictions,
    run_history as run_history,
    snapshot_calls as snapshot_calls,
    sport_history as sport_history,
    vo2max as vo2max,
)
from plan_tools.answers import (
    _all_sessions as _all_sessions,
    _carried_answer as _carried_answer,
    _edit_last_day as _edit_last_day,
    _not_owner as _not_owner,
    _slim as _slim,
    _sources as _sources,
    _store_error_text as _store_error_text,
    _without_overrides as _without_overrides,
    build_rebuilt as build_rebuilt,
    calendar_window as calendar_window,
    CARRIED_REASON as CARRIED_REASON,
    check_final_days as check_final_days,
    GOAL_CHECKS as GOAL_CHECKS,
    goal_feasibility as goal_feasibility,
    local_day as local_day,
    plan_born as plan_born,
    RUN_ONLY_INPUTS as RUN_ONLY_INPUTS,
    shown_inputs as shown_inputs,
    stored_edits as stored_edits,
    window as window,
    with_dto_checks as with_dto_checks,
)
from plan_tools.build_queue import (
    _BUILD_QUEUES as _BUILD_QUEUES,
    _BuildQueue as _BuildQueue,
    build_queue_full as build_queue_full,
    BUILD_QUEUE_MAX as BUILD_QUEUE_MAX,
    Busy as Busy,
    off_loop as off_loop,
    TEXT_BUSY as TEXT_BUSY,
    WHAT_IF_SKIPPED as WHAT_IF_SKIPPED,
)
from plan_tools.feedback import (
    activity_answer as activity_answer,
    activity_args as activity_args,
    activity_facts as activity_facts,
    ActivityFeedback as ActivityFeedback,
    ActivityIncomplete as ActivityIncomplete,
    DATE_FORMAT_DETAIL as DATE_FORMAT_DETAIL,
    DATE_RANGE_DETAIL as DATE_RANGE_DETAIL,
    feedback_args as feedback_args,
    feedback_day as feedback_day,
    feedback_values as feedback_values,
    NO_SESSION_DETAIL as NO_SESSION_DETAIL,
    refused_feedback as refused_feedback,
)
from plan_tools.service import (
    PlanService as PlanService,
)


# --- registration --------------------------------------------------------------------------------------------

_STORE: Dict[str, Any] = {}
_STORE_LOCK = threading.Lock()


def store_from_config(cfg: Any) -> Any:
    """The app's PgPlanStore, or with LOCAL_DB the local file's (local_db), built once, on the first call that
    needs it."""
    with _STORE_LOCK:
        if "store" not in _STORE:
            path = getattr(cfg, "local_db", None)
            if path:
                import local_db

                _STORE["store"] = local_db.store("plan", path)
            else:
                _STORE["store"] = ps.PgPlanStore(getattr(cfg, "database_url", None) or "")
        return _STORE["store"]


def _today() -> dt.date:
    return sc.today_local(sc.zone())


# Every argument a plan tool passes on: plan_inputs' own (the swim ones come in **swim), and preview's
_TOOL_ARGS = (
    frozenset(plan_inputs.__code__.co_varnames[1 : plan_inputs.__code__.co_argcount])
    | frozenset(SWIM_ARGS)
    | {"plan_id", "commit_days", "accept_changes"}
)


def _given(scope: Mapping[str, Any]) -> Dict[str, Any]:
    """A plan tool's arguments from its locals() (1.4.1 review R10: each list was typed twice, as the signature
    and again as the call): every name the service's plan_inputs or preview takes. A closure's locals() also
    hold its free variables (svc), so they are left out by name."""
    return {k: v for k, v in scope.items() if k in _TOOL_ARGS}


def _consent_first(description: str, *notes: str) -> str:
    """`description` with `notes`, the texts that hold a consent rule, right after its first paragraph (which holds
    the first one): a client that cuts a long description keeps its start (Claude Code: 4,096 characters)."""
    first, _, rest = description.partition("\n\n")
    return "\n\n".join((first, *notes, rest))


def register(
    adder: Callable[..., Any],
    cfg: Any,
    get_client: Callable[[], Any],
    *,
    writes: bool = False,
    store: Any = None,
    today: Optional[Callable[[], dt.date]] = None,
    write_options: Optional[Dict[str, Any]] = None,
    review_options: Optional[Dict[str, Any]] = None,
    guard: Optional[Callable[[], Any]] = None,
) -> None:
    """Register plan_assess, plan_preview and plan_get. adder(fn, name=..., description=...) is launch.py's;
    cfg its FeatureConfig; get_client gives upstream's Garmin client at call time. With `writes`
    (PLAN_WRITES=on) plan_preview also takes commit_days and answers a commit token, and plan_writes registers
    plan_commit and plan_cancel (write_options: plan_writes.register's may_write and confirm, for tests and
    evals). store and today replace the Postgres store and the clock (tests, evals). guard gives launch.py's call
    guard: log_feedback's activity form (ACTIVITY_FEEDBACK=on) sends its one Garmin read through it, since
    launch.py's own guard skips log_feedback."""
    import mcp2_compat

    store_fn = (lambda: store) if store is not None else (lambda: store_from_config(cfg))
    svc = PlanService(get_client, store_fn, today or _today)
    tracking = bool(getattr(cfg, "plan_tracking", False))
    plan_tracking.configure(store_fn if tracking else None)

    @mcp2_compat.server_loop
    async def plan_assess(
        race_date: str = "",
        race_distance: str = "marathon",
        goal_time: str = "",
        b_races: str = "",
        run_days: str = "",
        rest_days: str = "",
        long_run_day: str = "sun",
        quality_per_week: Optional[int] = None,
        max_long_km: float = 32,
        blocked_dates: str = "",
        distance_km: str = "",
        sport: str = "run",
        plan_sports: str = "",
        bike_days: str = "",
        long_ride_day: str = "",
        bike_quality: Optional[int] = None,
        max_long_ride_min: Optional[float] = None,
        swim_days: str = "",
        long_swim_day: str = "",
        swim_quality: str = "",
        max_long_swim_m: str = "",
        swim_threshold: str = "",
        pool_length: str = "",
        tri_preset: str = "",
        legs: str = "",
        brick_day: str = "",
        goal: str = "",
        target_hours: Optional[float] = None,
        sport_hours: str = "",
        weeks: Optional[int] = None,
    ) -> str:
        return await svc.assess(**_given(locals()))

    @mcp2_compat.server_loop
    async def plan_preview(
        race_date: str = "",
        race_distance: str = "marathon",
        goal_time: str = "",
        b_races: str = "",
        run_days: str = "",
        rest_days: str = "",
        long_run_day: str = "sun",
        quality_per_week: Optional[int] = None,
        max_long_km: float = 32,
        blocked_dates: str = "",
        overrides: str = "",
        plan_id: str = "",
        course_id: str = "",
        accept_changes: str = "",
        distance_km: str = "",
        sport: str = "run",
        plan_sports: str = "",
        bike_days: str = "",
        long_ride_day: str = "",
        bike_quality: Optional[int] = None,
        max_long_ride_min: Optional[float] = None,
        swim_days: str = "",
        long_swim_day: str = "",
        swim_quality: str = "",
        max_long_swim_m: str = "",
        swim_threshold: str = "",
        pool_length: str = "",
        tri_preset: str = "",
        legs: str = "",
        brick_day: str = "",
        goal: str = "",
        target_hours: Optional[float] = None,
        sport_hours: str = "",
        weeks: Optional[int] = None,
    ) -> str:
        return await svc.preview(**_given(locals()))

    @mcp2_compat.server_loop
    async def plan_get(plan_id: str = "") -> str:
        return await asyncio.to_thread(svc.get, plan_id)

    adder(plan_assess, name="plan_assess", description=ASSESS_DESCRIPTION)
    if writes:
        import plan_writes

        svc.commit_hook = plan_writes.commit_section

        @mcp2_compat.server_loop
        async def plan_preview_w(
            race_date: str = "",
            race_distance: str = "marathon",
            goal_time: str = "",
            b_races: str = "",
            run_days: str = "",
            rest_days: str = "",
            long_run_day: str = "sun",
            quality_per_week: Optional[int] = None,
            max_long_km: float = 32,
            blocked_dates: str = "",
            overrides: str = "",
            plan_id: str = "",
            commit_days: int = plan_writes.COMMIT_DAYS_DEFAULT,
            course_id: str = "",
            accept_changes: str = "",
            distance_km: str = "",
            sport: str = "run",
            plan_sports: str = "",
            bike_days: str = "",
            long_ride_day: str = "",
            bike_quality: Optional[int] = None,
            max_long_ride_min: Optional[float] = None,
            swim_days: str = "",
            long_swim_day: str = "",
            swim_quality: str = "",
            max_long_swim_m: str = "",
            swim_threshold: str = "",
            pool_length: str = "",
            tri_preset: str = "",
            legs: str = "",
            brick_day: str = "",
            goal: str = "",
            target_hours: Optional[float] = None,
            sport_hours: str = "",
            weeks: Optional[int] = None,
        ) -> str:
            return await svc.preview(**_given(locals()))

        adder(
            plan_preview_w,
            name="plan_preview",
            description=_consent_first(PREVIEW_DESCRIPTION, plan_writes.PREVIEW_COMMIT_NOTE, ACCEPT_NOTE),
        )
    else:
        adder(plan_preview, name="plan_preview", description=_consent_first(PREVIEW_DESCRIPTION, ACCEPT_NOTE))
    adder(plan_get, name="plan_get", description=GET_DESCRIPTION)
    if writes:
        plan_writes.register(adder, get_client, svc._store, svc._today, apply=tracking, **(write_options or {}))
    if tracking:
        import tool_answers  # here: the lab bundle has the plan files only

        tool_answers.REFUSED_LOG["log_feedback"] = svc.refused_call

        @mcp2_compat.server_loop
        async def log_feedback(
            workout_key: str = "",
            rpe: Optional[int] = None,
            pain: Optional[int] = None,
            pain_location: Optional[str] = None,
            sharp: Optional[bool] = None,
            plan_id: str = "",
            date: str = "",
            clear: bool = False,
        ) -> str:
            return await asyncio.to_thread(
                svc.feedback, workout_key, rpe, pain, pain_location, sharp, plan_id, date, clear
            )

        if getattr(cfg, "activity_feedback", False):
            activity = ActivityFeedback(get_client, store_fn, today or _today, guard)
            af.configure(store_fn)

            @mcp2_compat.server_loop
            async def log_feedback_activity(
                workout_key: str = "",
                rpe: Optional[int] = None,
                pain: Optional[int] = None,
                pain_location: Optional[str] = None,
                sharp: Optional[bool] = None,
                plan_id: str = "",
                date: str = "",
                clear: bool = False,
                activity_id: Optional[int] = None,
                equipment: Optional[List[str]] = None,
                lengths_override: Optional[List[Dict[str, Any]]] = None,
            ) -> str:
                if activity_id is None:
                    if equipment is not None or lengths_override is not None:
                        return tool_errors.bad_input_text(ACTIVITY_ONLY_DETAIL)
                    return await asyncio.to_thread(
                        svc.feedback, workout_key, rpe, pain, pain_location, sharp, plan_id, date, clear
                    )
                return await activity.log(
                    activity_id,
                    rpe=rpe,
                    pain=pain,
                    pain_location=pain_location,
                    sharp=sharp,
                    workout_key=workout_key,
                    plan_id=plan_id,
                    date=date,
                    clear=clear,
                    equipment=equipment,
                    lengths_override=lengths_override,
                )

            log_feedback_activity.__name__ = log_feedback_activity.__qualname__ = "log_feedback"  # the schema's title
            adder(log_feedback_activity, name="log_feedback", description=ACTIVITY_DESCRIPTION)
        else:
            af.configure(None)
            adder(log_feedback, name="log_feedback", description=FEEDBACK_DESCRIPTION)
        import plan_activate

        plan_activate.register(adder, svc._store, svc._today)
        import plan_review_tools

        plan_review_tools.register(adder, get_client, svc._store, svc._today, writes=writes, **(review_options or {}))


def selfcheck() -> None:
    """The engine's and the DTOs' own checks (Docker build, HISTORY=1)."""
    pe.selfcheck()
    plan_dto.selfcheck()
