"""get_daily_status: one answer to "how am I today?", decided by code.

Reads last night's sleep, HRV, resting heart rate, Training Readiness,
training load, yesterday's and today's activities and the Garmin calendar for
today and tomorrow, then decides flags, a level (green / yellow / red /
incomplete) and a recommendation with fixed rules (RULES_VERSION,
THRESHOLDS). Code decides every number; a chat model only words them. A
value Garmin has not produced yet is null and listed in "missing", and a
rule that needs it is skipped, never guessed. "missing" lists every null
field of recovery, load, today, today_done and tomorrow, except the ones
null by design (missing_paths(): NULL_BY_DESIGN, KEY_MODE_NULL and
COMPANION_FIELDS); fields inside list items are not listed (only a planned
workout's null "structured" is), and a thresholds_athlete value only when a
workout needed it.

Training Readiness is the morning picture. Garmin writes several rows a day
(inputContext): a realtime row just after midnight, before the night is
scored; the wake-up row; one after each workout; more realtime rows later.
readiness and readiness_level come from the newest wake-up row of the date;
before it exists, from the newest row that is not a pre-sleep realtime row
(a post-exercise row still counts); with neither they are null, and the
probe says readiness is not ready yet. The recovery clock (recovery_hours)
and the readiness acute load come from the newest row of the date, because
they move with every workout. readiness_at and recovery_hours_at say which
row each came from (local HH:MM), readiness_context which kind of row the
score is from (wake_up / post_exercise / realtime: without a wake-up row the
fallback above can be a post-workout row); readiness_latest is the newest row's score
when that is a later row with another score (null otherwise).

Everything except the adapter in build_daily_status (the Garmin calls) and
selfcheck() is a pure function over Garmin payload dicts, so the unit tests
run on fixtures without garmin_mcp installed. Upstream helpers are imported
lazily: workouts._curate_workout_details (the classifier reads upstream's
curated workout shape), health_wellness._hours_from_recovery_minutes and
training._lactate_threshold_speed_mps.

Names typed in Garmin (activity and workout names) are cleaned where they are
read (text_hygiene.name_or_none: invisible and bidi characters dropped, links
replaced, 100 characters at most), before the hard-name keyword match and the
text; the include_sources debug subtree is cleaned as a whole.
"""

from __future__ import annotations

import copy as copy
import datetime as dt  # noqa: F401 - daily_status.dt, as before the split
import asyncio as asyncio
import importlib as importlib
import logging as logging
import math as math
import re as re
import threading as threading
import time as time
from typing import Any as Any
from typing import Callable as Callable
from typing import Collection as Collection
from typing import Dict as Dict
from typing import FrozenSet as FrozenSet
from typing import Iterator as Iterator
from typing import List as List
from typing import Mapping as Mapping
from typing import NamedTuple as NamedTuple
from typing import Optional as Optional
from typing import Sequence as Sequence
from typing import Tuple as Tuple
from typing import TypeVar as TypeVar
from typing import cast as cast
from zoneinfo import ZoneInfo as ZoneInfo

import mcp2_compat as mcp2_compat
import status_common as sc  # noqa: F401 - daily_status.sc, as before the split
import text_hygiene as th  # noqa: F401 - daily_status.th, as before the split

from daily_status.consts import (
    ACTIVITY_PAGE as ACTIVITY_PAGE,
    ACTIVITY_PAGES as ACTIVITY_PAGES,
    ACWR_SPIKE_STATUSES as ACWR_SPIKE_STATUSES,
    ATHLETE_FIELDS as ATHLETE_FIELDS,
    CALL_TIMEOUT_S as CALL_TIMEOUT_S,
    CAP_ADVICE_FEEL_EN as CAP_ADVICE_FEEL_EN,
    CAP_ADVICE_NOSE_THROAT_EN as CAP_ADVICE_NOSE_THROAT_EN,
    CAP_ADVICE_REST_EN as CAP_ADVICE_REST_EN,
    CAP_KINDS as CAP_KINDS,
    CAP_NO_HARD as CAP_NO_HARD,
    CAP_REST as CAP_REST,
    CAP_SHORTEN as CAP_SHORTEN,
    CAP_SOURCE_FEEL as CAP_SOURCE_FEEL,
    CAP_SOURCE_OF_PAIN as CAP_SOURCE_OF_PAIN,
    CAP_SOURCE_SYMPTOMS as CAP_SOURCE_SYMPTOMS,
    CHECKIN_KEYS as CHECKIN_KEYS,
    CHECKIN_LEGS as CHECKIN_LEGS,
    CHECKIN_SYMPTOMS as CHECKIN_SYMPTOMS,
    COMPANION_FIELDS as COMPANION_FIELDS,
    DEADLINE_S as DEADLINE_S,
    DONE_TODAY_PLURAL_EN as DONE_TODAY_PLURAL_EN,
    FEEL_LOW as FEEL_LOW,
    FLAG_LEVELS as FLAG_LEVELS,
    KEY_MODE_NULL as KEY_MODE_NULL,
    LEVEL_EN as LEVEL_EN,
    MAX_WORDS as MAX_WORDS,
    MAX_WORKOUT_DETAILS as MAX_WORKOUT_DETAILS,
    MISSING_SECTIONS as MISSING_SECTIONS,
    NO_VALUE as NO_VALUE,
    NULL_BY_DESIGN as NULL_BY_DESIGN,
    PAIN_BY_DATE as PAIN_BY_DATE,
    PAIN_CAP_ADVICE as PAIN_CAP_ADVICE,
    PAIN_CAP_ADVICE_BY_DATE_EN as PAIN_CAP_ADVICE_BY_DATE_EN,
    PAIN_CAP_ADVICE_CHECKIN_EN as PAIN_CAP_ADVICE_CHECKIN_EN,
    PAIN_CAP_ADVICE_EN as PAIN_CAP_ADVICE_EN,
    PAIN_CAP_KEEPS as PAIN_CAP_KEEPS,
    PAIN_CAP_THRESHOLD as PAIN_CAP_THRESHOLD,
    PAIN_FROM_CHECKIN as PAIN_FROM_CHECKIN,
    PAIN_FROM_PLAN as PAIN_FROM_PLAN,
    PAIN_NOTE_EN as PAIN_NOTE_EN,
    PLAN_SWAP_CAPS as PLAN_SWAP_CAPS,
    PLAN_TIMEOUT_S as PLAN_TIMEOUT_S,
    RACE_NOTE_DAYS as RACE_NOTE_DAYS,
    RACE_NOTE_EN as RACE_NOTE_EN,
    RECOMMENDATION_EN as RECOMMENDATION_EN,
    MISSING_MARKS as MISSING_MARKS,
    RED_FLAG_DAY_EN as RED_FLAG_DAY_EN,
    RED_FLAG_GONE as RED_FLAG_GONE,
    UNCHECKED_NOTE_EN as UNCHECKED_NOTE_EN,
    RED_FLAG_HELD as RED_FLAG_HELD,
    RED_FLAG_LOG as RED_FLAG_LOG,
    RED_FLAG_LOGGED as RED_FLAG_LOGGED,
    RED_FLAG_NOTE as RED_FLAG_NOTE,
    RED_FLAG_RECOMMENDATION_EN as RED_FLAG_RECOMMENDATION_EN,
    RED_FLAG_REFERRAL_EN as RED_FLAG_REFERRAL_EN,
    RED_FLAG_STORED as RED_FLAG_STORED,
    RED_FLAG_STORED_SYMPTOMS as RED_FLAG_STORED_SYMPTOMS,
    RULES_VERSION as RULES_VERSION,
    SHORTEN_CAP_FROM as SHORTEN_CAP_FROM,
    SYMPTOM_NOTE_DAYS as SYMPTOM_NOTE_DAYS,
    SYMPTOM_NOTE_EN as SYMPTOM_NOTE_EN,
    SYMPTOMS_ABOVE as SYMPTOMS_ABOVE,
    SYMPTOMS_BELOW as SYMPTOMS_BELOW,
    SYMPTOMS_NONE as SYMPTOMS_NONE,
    TEXT_FIELDS as TEXT_FIELDS,
    TEXT_FORMATS as TEXT_FORMATS,
    THRESHOLDS as THRESHOLDS,
    _ACWR_STATUS_EN as _ACWR_STATUS_EN,
    _EASY_STEP_TYPES as _EASY_STEP_TYPES,
    _HARD_NAME_RE as _HARD_NAME_RE,
    _HARD_ZONE as _HARD_ZONE,
    _ID_SEGMENT_RE as _ID_SEGMENT_RE,
    _LT_SPEED_MPS_BAND as _LT_SPEED_MPS_BAND,
    _OTHER_TYPE_EN as _OTHER_TYPE_EN,
    _PAIN_KEYS as _PAIN_KEYS,
    _PAIN_LOCATION_RE as _PAIN_LOCATION_RE,
    _RACE_WORD_RE as _RACE_WORD_RE,
    _RANGE_RULES as _RANGE_RULES,
    _READINESS_LEVEL_EN as _READINESS_LEVEL_EN,
    _SHAKEOUT_RE as _SHAKEOUT_RE,
    _SOFT_NAME_RE as _SOFT_NAME_RE,
    _SPORT_EN as _SPORT_EN,
    _TARGET_KINDS as _TARGET_KINDS,
    log as log,
)

from daily_status.extract import (
    POST_EXERCISE_CONTEXT as POST_EXERCISE_CONTEXT,
    READINESS_CONTEXTS as READINESS_CONTEXTS,
    REALTIME_CONTEXT as REALTIME_CONTEXT,
    WAKEUP_CONTEXT as WAKEUP_CONTEXT,
    _READINESS_CONTEXT_EN as _READINESS_CONTEXT_EN,
    _clock as _clock,
    _first_positive as _first_positive,
    _fmt_threshold as _fmt_threshold,
    _hours_from_minutes_fallback as _hours_from_minutes_fallback,
    _hours_from_recovery_minutes as _hours_from_recovery_minutes,
    _km as _km,
    _lt_speed_fallback as _lt_speed_fallback,
    _minutes as _minutes,
    _nonneg_int as _nonneg_int,
    _pos_int as _pos_int,
    _pre_sleep_row as _pre_sleep_row,
    _snapshot_clock as _snapshot_clock,
    _status_code as _status_code,
    _text as _text,
    _upstream as _upstream,
    athlete_out as athlete_out,
    athlete_thresholds as athlete_thresholds,
    completion_activities as completion_activities,
    extract_hrv as extract_hrv,
    extract_load as extract_load,
    extract_readiness as extract_readiness,
    extract_sessions as extract_sessions,
    unread_sessions as unread_sessions,
    extract_sleep as extract_sleep,
    extract_stats as extract_stats,
    hrv_trend_point as hrv_trend_point,
    lt_speed_mps as lt_speed_mps,
    morning_snapshot as morning_snapshot,
    night as night,
    pace_min_km as pace_min_km,
    pick_training_device as pick_training_device,
    primary_device_id as primary_device_id,
    readiness_snapshots as readiness_snapshots,
    scalar as scalar,
    sleep_end_local as sleep_end_local,
    sleep_hours as sleep_hours,
    snapshot_time as snapshot_time,
    thresholds_read as thresholds_read,
)

from daily_status.workouts import (
    MAX_EXECUTED_STEPS as MAX_EXECUTED_STEPS,
    _counted_steps as _counted_steps,
    _has_valueless_target as _has_valueless_target,
    _repeat_count as _repeat_count,
    _sum_distance_m as _sum_distance_m,
    _target_kind as _target_kind,
    _total_seconds as _total_seconds,
    classify_workout as classify_workout,
    executed_steps as executed_steps,
    hard_from_name as hard_from_name,
    hard_from_steps as hard_from_steps,
    leaf_steps as leaf_steps,
    long_check as long_check,
    mark_completed as mark_completed,
    range_reference as range_reference,
    schedule_entries as schedule_entries,
    schedule_query as schedule_query,
    step_index_maps as step_index_maps,
    step_range_bounds as step_range_bounds,
    step_ranges as step_ranges,
    thresholds_needed as thresholds_needed,
    workout_sport as workout_sport,
)

from daily_status.rules import (
    _flag as _flag,
    _flag_ids as _flag_ids,
    _has_hard_or_long as _has_hard_or_long,
    _not_done as _not_done,
    _put_after as _put_after,
    _small_int as _small_int,
    apply_caps as apply_caps,
    apply_pain_cap as apply_pain_cap,
    apply_red_flag as apply_red_flag,
    caps_for as caps_for,
    checkin_out as checkin_out,
    checkin_pain_out as checkin_pain_out,
    day_pain_out as day_pain_out,
    evaluate_rules as evaluate_rules,
    flag_label as flag_label,
    level_and_reason as level_and_reason,
    rules_checked as rules_checked,
    level_of as level_of,
    pain_cap_out as pain_cap_out,
    pain_capped as pain_capped,
    recommend as recommend,
    recommendation_en as recommendation_en,
    stronger_pain as stronger_pain,
    strongest_cap as strongest_cap,
    strongest_pain as strongest_pain,
)

from daily_status.explain import (
    EXPLAIN_INPUTS as EXPLAIN_INPUTS,
    NO_CLEAR_GARMIN_STATUS as NO_CLEAR_GARMIN_STATUS,
    _EXPLAINERS as _EXPLAINERS,
    _HELD as _HELD,
    _Rule as _Rule,
    _Trend as _Trend,
    _days as _days,
    _entry as _entry,
    _hrv_rule as _hrv_rule,
    _margin as _margin,
    _num_en as _num_en,
    _on_step as _on_step,
    _ratio_rule as _ratio_rule,
    _readiness_rule as _readiness_rule,
    _recovery_rule as _recovery_rule,
    _rhr_rule as _rhr_rule,
    _sleep_rule as _sleep_rule,
    _status_entry as _status_entry,
    _trend_rule as _trend_rule,
    at_least as at_least,
    at_most as at_most,
    explain_rules as explain_rules,
)

from daily_status.assemble import (
    _SLIM_ACTIVITIES as _SLIM_ACTIVITIES,
    _SLIM_DEVICE as _SLIM_DEVICE,
    _SLIM_HRV as _SLIM_HRV,
    _SLIM_SLEEP as _SLIM_SLEEP,
    _SLIM_SPECS as _SLIM_SPECS,
    _WORKOUT_DROP_KEYS as _WORKOUT_DROP_KEYS,
    _debug_entry as _debug_entry,
    _drop_keys as _drop_keys,
    _null_paths as _null_paths,
    _path_value as _path_value,
    _slim as _slim,
    daily_status_from as daily_status_from,
    missing_paths as missing_paths,
    safe_key_paths as safe_key_paths,
)

from daily_status.plan import (
    PlanFacts as PlanFacts,
    SwapCheck as SwapCheck,
    _CONTEXT_KEYS as _CONTEXT_KEYS,
    _LOOKUP_LOGS as _LOOKUP_LOGS,
    _PLAN_SESSION_KEYS as _PLAN_SESSION_KEYS,
    _T as _T,
    _TODAY_PLAN_KEYS as _TODAY_PLAN_KEYS,
    _daily_plan_lookup as _daily_plan_lookup,
    a8_swappable as a8_swappable,
    add_plan as add_plan,
    dict_items as dict_items,
    plan_activities as plan_activities,
    plan_call as plan_call,
    plan_context_out as plan_context_out,
    plan_hard_key as plan_hard_key,
    plan_planned as plan_planned,
    plan_swap_key as plan_swap_key,
    plan_tracking_store as plan_tracking_store,
    profile_id as profile_id,
    today_plan_out as today_plan_out,
)

from daily_status.notes import (
    NOTE_KEYS as NOTE_KEYS,
    note_text as note_text,
    put_notes as put_notes,
    race_note as race_note,
    red_flag_kinds as red_flag_kinds,
    red_flag_told as red_flag_told,
    cleared_note as cleared_note,
    symptom_note as symptom_note,
)
from daily_status.finish import (
    CheckinReader as CheckinReader,
    SHADOW_DATES_MAX as SHADOW_DATES_MAX,
    SHADOW_LOG as SHADOW_LOG,
    SHADOW_LOG_DEBUG as SHADOW_LOG_DEBUG,
    SHADOW_TIMEOUT_S as SHADOW_TIMEOUT_S,
    _SHADOW_LOCK as _SHADOW_LOCK,
    _SHADOW_LOGGED as _SHADOW_LOGGED,
    _checkin_and_earlier as _checkin_and_earlier,
    _first_shadow_of as _first_shadow_of,
    _no_plan as _no_plan,
    _read_checkin as _read_checkin,
    _read_earlier as _read_earlier,
    checkin_expected as checkin_expected,
    checkin_lookup as checkin_lookup,
    checkin_reader as checkin_reader,
    finish_status as finish_status,
    log_shadow as log_shadow,
    earlier_checkins as earlier_checkins,
    shadow_v6 as shadow_v6,
)

from daily_status.v6 import (
    CARRIED_EN as CARRIED_EN,
    MISSING_EARLIER as MISSING_EARLIER,
    RACE_DAY as RACE_DAY,
    RACE_DAY_FROM as RACE_DAY_FROM,
    RULES_VERSION_V6 as RULES_VERSION_V6,
    apply_v6 as apply_v6,
    carry as carry,
)
from daily_status.text import (
    _CAP_EN as _CAP_EN,
    _Fmt as _Fmt,
    _LINK_STATUS_EN as _LINK_STATUS_EN,
    _NAME_MAX_CHARS as _NAME_MAX_CHARS,
    _SYMPTOMS_EN as _SYMPTOMS_EN,
    _block_ends_txt as _block_ends_txt,
    _checkin_txt as _checkin_txt,
    _class_txt as _class_txt,
    _daily_lines as _daily_lines,
    _done_txt as _done_txt,
    _metric_vs_avg as _metric_vs_avg,
    _pain_txt as _pain_txt,
    _plan_session_txt as _plan_session_txt,
    _plan_txt as _plan_txt,
    _probe_lines as _probe_lines,
    _session_txt as _session_txt,
    _short_name as _short_name,
    _sport_txt as _sport_txt,
    _title_date as _title_date,
    _workout_txt as _workout_txt,
    _workouts_txt as _workouts_txt,
    render_text as render_text,
)

from daily_status.report import (
    KEY_MODE_SKIPS_FULL as KEY_MODE_SKIPS_FULL,
    KEY_MODE_SKIPS_PROBE as KEY_MODE_SKIPS_PROBE,
    _Report as _Report,
    _day_activities_call as _day_activities_call,
    _full as _full,
    _probe as _probe,
    _report_day as _report_day,
    _workout_call as _workout_call,
    _zone as _zone,
    build_daily_status as build_daily_status,
    register_tools as register_tools,
    selfcheck as selfcheck,
)
