"""get_weekly_status: a deterministic weekly training review (English text).

The week is end_date-6 .. end_date (default end_date: yesterday, local time),
compared with the 7 days before it. One parallel fetch round reads everything
that needs no other answer; two short chains then run side by side: gear
(the profile number comes from the first round) and the long session's
decoupling (the activity comes from the first round). Every number, flag and
the level are computed here; a model only words the result, and
render_text() gives the fixed English text.

Decisions worth knowing:
- HRV: avg_7d is Garmin's own 7-day average (hrvSummary.weeklyAvg) on
  end_date. avg_28d is the mean of the weekly averages on end_date and 7, 14
  and 21 days before it (four 7-day blocks = 28 days; at least two needed).
  balanced_low / balanced_upper are Garmin's baseline on end_date.
- Sleep: the 7 nights filed under the week's dates (Garmin files a night
  under its wake-up date). A night counts only when its DTO carries that
  calendarDate and sleepTimeSeconds > 0: before a sync Garmin returns an
  empty shell.
- Volume: activities are split by their LOCAL start date (startTimeLocal),
  so a session that starts at 23:59 belongs to that day. Hours come from
  "duration", km from "distance".
- Load: Garmin's acuteTrainingLoadDTO on end_date, from the device upstream's
  get_training_status would pick (training._select_training_device);
  chronic_7d_ago comes from end_date-7. When the record belongs to a device
  other than the primary tracker, the load is left null, as upstream does.
- Plan: scheduled = workouts on Garmin's calendar in the week (rest days
  excluded). Garmin rarely links a finished activity to its workout
  (associatedActivityId stays null) and people move sessions inside a week,
  so completed comes from status_common.match_completion_pairs over THIS
  week's activities only, up to min(end_date, today): linked by Garmin, or an
  activity of the same sport group (for "other", of the same type) on the
  planned day, else at most 1 day earlier or 2 days later (rules v2; v1 took
  any day of the week); one activity per workout. on_planned_day counts the
  first two, moved the rest; "linked" keeps Garmin's own count. A workout
  dated after min(end_date, today) is "upcoming": not due, never matched to
  an activity; one Garmin already linked counts as done_early, not completed
  (rules v3), and completion_pct is completed / due. The schedule summary
  carries no created date, so "not before the workout existed" is
  approximated by the 1-day early limit. Without the activity list,
  completed, on_planned_day and moved are null unless every due workout is
  linked.
- Long session: the week's longest bike or run of at least 60 minutes. Its
  decoupling comes from upstream's FIT analysis (_parse_fit ->
  session.hr_drift: power:HR, first half vs second half); when that cannot be
  used (no FIT, no fitparse, no power), from the activity's details chart
  (power:HR, else speed:HR). The sign is upstream's: (second-half ratio -
  first-half ratio) / first-half ratio x 100, so NEGATIVE = heart rate rose
  relative to output (drift) and positive = output rose relative to heart
  rate (not drift). |x| < 5 stable, 5-10 moderate drift, > 10 large drift.
  Rules v2: the halves comparison only means something for an even effort,
  so long_session.steady says whether it was (effort_steady: indoor, or a
  ride's variability index <= 1.10 and climbing below 300 m/h, a run's below
  100 m/h); when false the number is kept but interpretation_code is
  "not_applicable". null = the data could not tell; read as before.
- Weight: the latest weigh-in up to end_date within 90 days, with its date.
  weight_change_kg only when that weigh-in falls inside the week: the change
  against the latest weigh-in before the week (same 90 days).
- Gear: active shoes and bikes (device_last_used -> get_gear ->
  get_gear_stats), km against the gear's maximumMeters when one is set.
  Gear uuids, the profile number and device ids are used for the calls only
  and never leave this module (not in the result, the sources or the text).
- Check-ins (1.3.2, CHECKIN=on): "checkins" holds the week's stored morning
  check-ins as stored (checkin.checkins_between), their counts, and the caps
  each record sets under daily rules v5 (record_caps, the caps log_checkin
  lists; not what changed that day's advice). It
  feeds no flag and no level; with the switch off, or when the read fails or
  is slower than PLAN_TIMEOUT_S, there is no "checkins" key.
- Names typed in Garmin (the long session's activity name, gear names) are
  cleaned where they are read (text_hygiene.name_or_none); the include_sources
  debug subtree is cleaned as a whole. A failed source carries a fixed phrase
  (status_common.fetch_sync), never Garmin's error text.

Pure parts (rules, render_text) import nothing from upstream, so tests run
without it; upstream helpers are imported inside functions, and selfcheck()
checks them at Docker build time.
"""

from __future__ import annotations

import asyncio as asyncio
import datetime as dt  # noqa: F401 - weekly_status.dt, as before the split
import importlib as importlib
import re as re
import threading as threading
import time as time
from collections import OrderedDict as OrderedDict
from typing import Any as Any
from typing import Callable as Callable
from typing import Dict as Dict
from typing import FrozenSet as FrozenSet
from typing import List as List
from typing import Mapping as Mapping
from typing import Optional as Optional
from typing import Tuple as Tuple
from typing import cast as cast

import daily_status as ds  # noqa: F401 - weekly_status.ds, as before the split
import mcp2_compat as mcp2_compat
import status_common as sc  # noqa: F401 - weekly_status.sc, as before the split
import text_hygiene as th  # noqa: F401 - weekly_status.th, as before the split

from weekly_status.base import (
    ACTIVITY_LIMIT as ACTIVITY_LIMIT,
    ACWR_STATUS_EN as ACWR_STATUS_EN,
    CALL_TIMEOUT_S as CALL_TIMEOUT_S,
    CHECKIN_LEGS as CHECKIN_LEGS,
    CHECKIN_SYMPTOMS as CHECKIN_SYMPTOMS,
    DEADLINE_S as DEADLINE_S,
    DETAILS_MAX_CHART as DETAILS_MAX_CHART,
    DETAILS_MIN_SAMPLES as DETAILS_MIN_SAMPLES,
    DRIFT_CACHE_SIZE as DRIFT_CACHE_SIZE,
    ELEVATION_NOISE_M as ELEVATION_NOISE_M,
    FIT_TIMEOUT_S as FIT_TIMEOUT_S,
    GEAR_EN as GEAR_EN,
    GEAR_STATS_MAX as GEAR_STATS_MAX,
    HRV_STATUS_EN as HRV_STATUS_EN,
    HRV_WEEKS as HRV_WEEKS,
    INDOOR_MARKERS as INDOOR_MARKERS,
    IN_PROGRESS_EN as IN_PROGRESS_EN,
    LEVEL_EN as LEVEL_EN,
    MAX_WORDS as MAX_WORDS,
    NO_DATA as NO_DATA,
    PLAN_EARLY_DAYS as PLAN_EARLY_DAYS,
    PLAN_LATE_DAYS as PLAN_LATE_DAYS,
    PLAN_TIMEOUT_S as PLAN_TIMEOUT_S,
    RULES_VERSION as RULES_VERSION,
    SCHEDULE_QUERY as SCHEDULE_QUERY,
    SPORTS as SPORTS,
    SPORT_EN as SPORT_EN,
    STEADY_MAX_ASCENT_M_PER_H as STEADY_MAX_ASCENT_M_PER_H,
    STEADY_MAX_VI as STEADY_MAX_VI,
    TEXT_FORMATS as TEXT_FORMATS,
    THRESHOLDS as THRESHOLDS,
    TRAINING_BALANCE_EN as TRAINING_BALANCE_EN,
    TRAINING_STATUS_EN as TRAINING_STATUS_EN,
    WEIGHT_LOOKBACK_DAYS as WEIGHT_LOOKBACK_DAYS,
    _CAP_EN as _CAP_EN,
    _ID_KEY_RE as _ID_KEY_RE,
    _PLAN_COUNT_KEYS as _PLAN_COUNT_KEYS,
    _PLAN_SPORT_EN as _PLAN_SPORT_EN,
    _SYMPTOMS_EN as _SYMPTOMS_EN,
    _first_num as _first_num,
    _ge as _ge,
    _iso_day as _iso_day,
    _label_map as _label_map,
    _left as _left,
    _mask_keys as _mask_keys,
    _phrase_key as _phrase_key,
    _skip as _skip,
    _str as _str,
    _utc_stamp as _utc_stamp,
)

from weekly_status.parse import (
    _balance_record as _balance_record,
    _gear_kind as _gear_kind,
    _pos as _pos,
    _select_device as _select_device,
    _select_device_fallback as _select_device_fallback,
    parse_activities as parse_activities,
    parse_gear as parse_gear,
    parse_hrv as parse_hrv,
    parse_schedule as parse_schedule,
    parse_sleep as parse_sleep,
    parse_training_status as parse_training_status,
    parse_weigh_ins as parse_weigh_ins,
)

from weekly_status.sections import (
    _details_ascent as _details_ascent,
    _flag as _flag,
    _is_indoor as _is_indoor,
    body_section as body_section,
    compute_level as compute_level,
    decoupling_from_details as decoupling_from_details,
    effort_steady as effort_steady,
    evaluate_flags as evaluate_flags,
    fitness_section as fitness_section,
    gear_section as gear_section,
    hrv_section as hrv_section,
    interpret_decoupling as interpret_decoupling,
    load_section as load_section,
    long_session_section as long_session_section,
    pick_long_session as pick_long_session,
    plan_section as plan_section,
    sleep_section as sleep_section,
    volume_section as volume_section,
)

from weekly_status.fetch import (
    _cached_drift as _cached_drift,
    _decoupling_chain as _decoupling_chain,
    _drift_cache as _drift_cache,
    _drift_lock as _drift_lock,
    _fit_drift as _fit_drift,
    _gear_chain as _gear_chain,
    _load_fit_helpers as _load_fit_helpers,
    _round1_calls as _round1_calls,
    _store_drift as _store_drift,
    key_mode_round1_skips as key_mode_round1_skips,
)

from weekly_status.text import (
    Segment as Segment,
    _checkin_day_txt as _checkin_day_txt,
    _checkin_lines as _checkin_lines,
    _count as _count,
    _feedback_by_date_txt as _feedback_by_date_txt,
    _format as _format,
    _hm as _hm,
    _lines as _lines,
    _plan_lines_txt as _plan_lines_txt,
    _short as _short,
    _signed as _signed,
    _sleep_txt as _sleep_txt,
    _training_plan_txt as _training_plan_txt,
    render_text as render_text,
)

from weekly_status.report import (
    _CLIENT_METHODS as _CLIENT_METHODS,
    _activities_cut as _activities_cut,
    _activity_items as _activity_items,
    _end_date as _end_date,
    _missing as _missing,
    _with_checkins as _with_checkins,
    _with_plan_sections as _with_plan_sections,
    _with_store_sections as _with_store_sections,
    build_weekly_status as build_weekly_status,
    checkins_section as checkins_section,
    checkins_week as checkins_week,
    feedback_by_date as feedback_by_date,
    plan_counts as plan_counts,
    plan_counts_out as plan_counts_out,
    register_tools as register_tools,
    selfcheck as selfcheck,
    week_profile_id as week_profile_id,
)
