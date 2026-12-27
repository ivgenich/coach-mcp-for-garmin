"""Shared helpers for the status tools in ext/ (daily_status, weekly_status).

Standard library only, so the unit tests run without garmin_mcp installed.

The Garmin client upstream hands us (garmin_mcp's _GarminProxy) is synchronous
and bounds each call with its own 90 s timeout. fetch_all() runs many such
calls in worker threads, a few at a time, under a shorter per-call budget, and
turns every failure into a recorded source with ok=False instead of an
exception: one missing Garmin endpoint never sinks a whole report, and missing
data is reported as missing, never guessed.

A failed source carries a fixed phrase from tool_errors (for example "Garmin
rate limit" or "internal error (ref 1a2b3c4d)"), never the exception text: the
original text goes to the server log once, redacted, on the "garmin_ext.status"
logger. When the serial first call of a report fails in a way every other call
would share (login, rate limit, network, stall), the report raises
SystemicFailure instead of answering an all-missing status.
"""

from __future__ import annotations

import asyncio as asyncio
import contextvars as contextvars
import datetime as dt  # noqa: F401 - status_common.dt, as before the split
import json as json
import logging as logging
import math as math
import os as os
import re as re
import time as time
import weakref as weakref
from typing import Any as Any
from typing import Callable as Callable
from typing import Dict as Dict
from typing import Iterable as Iterable
from typing import List as List
from typing import Mapping as Mapping
from typing import Optional as Optional
from typing import Set as Set
from typing import Tuple as Tuple
from typing import cast as cast
from zoneinfo import ZoneInfo as ZoneInfo
from zoneinfo import ZoneInfoNotFoundError as ZoneInfoNotFoundError

import tool_errors as tool_errors

from status_common.base import (
    BadArgument as BadArgument,
    DEFAULT_CALL_TIMEOUT_S as DEFAULT_CALL_TIMEOUT_S,
    DEFAULT_CONCURRENCY as DEFAULT_CONCURRENCY,
    DEFAULT_DEADLINE_S as DEFAULT_DEADLINE_S,
    INT_MAX as INT_MAX,
    KEY_MODE_NOTE as KEY_MODE_NOTE,
    MULTISPORT_NOTE_EN as MULTISPORT_NOTE_EN,
    MONTHS as MONTHS,
    NOT_WITH_KEY as NOT_WITH_KEY,
    NoData as NoData,
    PROCESS_CONCURRENCY as PROCESS_CONCURRENCY,
    REPORT_DATE_MAX as REPORT_DATE_MAX,
    REPORT_DATE_MIN as REPORT_DATE_MIN,
    SystemicFailure as SystemicFailure,
    TZ_ENV as TZ_ENV,
    TZ_EXAMPLE as TZ_EXAMPLE,
    WEEKDAYS as WEEKDAYS,
    _ERROR_MAX as _ERROR_MAX,
    _LOG_LEVELS as _LOG_LEVELS,
    _SYSTEMIC_MARKERS as _SYSTEMIC_MARKERS,
    _SYSTEMIC_PHRASES as _SYSTEMIC_PHRASES,
    _TIMEOUT_PREFIX as _TIMEOUT_PREFIX,
    _TZ_SHOWN_MAX as _TZ_SHOWN_MAX,
    _UPSTREAM_HINTS as _UPSTREAM_HINTS,
    acwr_ratio as acwr_ratio,
    compact_json as compact_json,
    dig as dig,
    key_paths as key_paths,
    log as log,
    num as num,
    rnd as rnd,
)

from status_common.clock import (
    NO_VALUE as NO_VALUE,
    _ISO_DAY as _ISO_DAY,
    _MD_SPECIAL_RE as _MD_SPECIAL_RE,
    _RTL_RE as _RTL_RE,
    _load_zone as _load_zone,
    _tz_unset_error as _tz_unset_error,
    check_report_tz as check_report_tz,
    en_date as en_date,
    en_weekday as en_weekday,
    failure_place as failure_place,
    hours_to_hmm as hours_to_hmm,
    isolate as isolate,
    local_now as local_now,
    log_soft_failure as log_soft_failure,
    md_escape as md_escape,
    now_local as now_local,
    num_txt as num_txt,
    parse_date as parse_date,
    report_date as report_date,
    sleep_hours as sleep_hours,
    strict_date as strict_date,
    text_format as text_format,
    today_local as today_local,
    tz_name as tz_name,
    word_count as word_count,
    zone as zone,
)

from status_common.garmin import (
    Pair as Pair,
    _TS_RE as _TS_RE,
    _best_matching as _best_matching,
    _iso_date as _iso_date,
    _moment as _moment,
    _signed_day_gap as _signed_day_gap,
    activity_times as activity_times,
    completion_sport as completion_sport,
    match_completion_pairs as match_completion_pairs,
    match_completion_shifts as match_completion_shifts,
    match_completions as match_completions,
    parse_garmin_time as parse_garmin_time,
    is_multisport_type as is_multisport_type,
    sport_group as sport_group,
    step_distance_m as step_distance_m,
)

from status_common.completion import (
    DONE_BY_SIZE_ENV as DONE_BY_SIZE_ENV,
    DONE_BY_SIZE_INFO_ON as DONE_BY_SIZE_INFO_ON,
    DONE_BY_SIZE_LOG as DONE_BY_SIZE_LOG,
    DONE_BY_SIZE_WARN_BAD as DONE_BY_SIZE_WARN_BAD,
    DONE_SHARE as DONE_SHARE,
    done_by_size as done_by_size,
    log_size_difference as log_size_difference,
    match_sized_completions as match_sized_completions,
    size_misfit as size_misfit,
)

from status_common.fetch import (
    ACTIVITIES_PATH as ACTIVITIES_PATH,
    Call as Call,
    _COOLDOWN_GROUPS as _COOLDOWN_GROUPS,
    _DIGITS_RE as _DIGITS_RE,
    _LOOP_SEMAPHORES as _LOOP_SEMAPHORES,
    _OUTCOMES as _OUTCOMES,
    _UUID_HEX_RE as _UUID_HEX_RE,
    _UUID_RE as _UUID_RE,
    _log_failure as _log_failure,
    _note_group as _note_group,
    _process_semaphore as _process_semaphore,
    _skipped as _skipped,
    _utc_stamp as _utc_stamp,
    activities_call as activities_call,
    call as call,
    capture_outcomes as capture_outcomes,
    client_method as client_method,
    data_of as data_of,
    end_capture as end_capture,
    fetch_all as fetch_all,
    fetch_sync as fetch_sync,
    guard_group as guard_group,
    is_systemic_error as is_systemic_error,
    path_int_id as path_int_id,
    path_uuid as path_uuid,
    source_meta as source_meta,
    systemic_failure as systemic_failure,
    unusable_answer as unusable_answer,
)
