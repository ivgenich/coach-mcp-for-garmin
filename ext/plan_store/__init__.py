"""Training plans in Postgres (schema "history", migration 003) or in memory.

PlanStore is the interface; MemoryPlanStore backs the unit tests and the evals, PgPlanStore(dsn) is the real
one (psycopg 3, imported only when it is created). Like history_store: one short connection per call, or the
caller's `conn`; every psycopg error becomes StoreError with a fixed text, raised `from None`, so no row value
ever reaches an app log (the error keeps, and one log line says, only the SQLSTATE and the driver's class name). Every value is checked in Python before any SQL runs (Postgres writes a failing
row's values to its own server log), and the statuses and enums are checked here, not by CHECK constraints.

Stage 1 stores previews: a plan (draft) and its versions (rules version, inputs, the engine's answer and its
content hash). A preview with the same content as the plan's current version stores nothing new. A preview of
an active plan (save_preview(..., adopt=False)) is stored as a proposed version: current_version stays, so
tracking and the reports follow the version the user agreed to, until adopt_version (plan_activate "start", a
commit token for that version, or plan_apply_changes' apply token) makes a version current. Since 1.2.0 a
plan_preview(accept_changes) version is a proposal like any other preview of the active plan (security review
B-2): no plan tool passes adopt=True for an active plan. get_plan gives latest_version beside current_version. The tables
for Garmin writes, tokens, feedback and changes exist (migration 003). Stage 3 (PLAN_TRACKING=on, plan_tracking)
stores each tracked session's link in plan_workouts (a `local` row when Garmin has no workout for it; a later
Garmin write takes the row over through put_workout and keeps its link) and log_feedback's numbers in
plan_feedback. Stage 4 (plan_review_week) stores each week's proposed changes in plan_changes (save_changes:
proposed, approved by plan_preview(accept_changes) or plan_apply_changes, applied once on Garmin); the
machine form of a change (the plan edits it stands for) is kept in its to_value next to the value shown.

The account is history_store's fingerprint (HMAC of the Garmin profile id with the salt in history.meta):
plan_assess and plan_preview read the profile id from their own Garmin answers; plan_get reads only the plans
of the account the history index recorded in history.meta (history_account()), and none while that is unset
or flagged as a different account. Plan ids are 128 random bits. install_tag() is a per-install tag kept in history.meta, so two
installs that share one Garmin calendar never take each other's workouts for their own (Stage 2).

An active plan becomes `finished` once its A race's date (race_date) has passed: finish_past(today), run by
history_jobs.sweep and by move_plan(..., today=) before a plan_commit activates another plan, so a finished
plan never blocks the next one.

Effort and pain by date (1.2.5, migration 005): log_feedback's date form stores rpe, pain, pain_location and
sharp for a session that is not one of the plan's own (a coach's workout on the Garmin calendar, another calendar
workout, an unplanned session) in day_feedback, one record per account and local date, with the same checks and
merge rules as a plan session's feedback (merge_feedback). It needs no plan; clear_day_feedback removes one day.

Feedback per activity (1.4.0, migration 007, ACTIVITY_FEEDBACK=on): log_feedback's activity form stores rpe, the
swim equipment and lengths_override (activity_feedback.py checks and merges them) and Garmin's facts of the activity
(day, sport, band, moving time) in activity_feedback, one record per account and Garmin activity;
clear_activity_feedback removes one, activity_rpe_history reads one sport and band.

Retention (history_jobs.sweep): drafts untouched for 30 days, cancelled or finished plans 392 days after
they ended (with their versions, workouts, feedback and changes), tokens 7 days after they expired, feedback by
date 392 days after its day, activity feedback 392 days after the activity's day. HISTORY_FORGET drops the schema
with all of them.
"""

from __future__ import annotations

import base64 as base64
import copy as copy
import datetime as dt  # noqa: F401 - plan_store.dt, as before the split
import hashlib as hashlib
import hmac as hmac
import json as json
import logging as logging
import re as re
import secrets as secrets
import threading as threading
from typing import Any as Any
from typing import Callable as Callable
from typing import Dict as Dict
from typing import Iterator as Iterator
from typing import List as List
from typing import Mapping as Mapping
from typing import Optional as Optional
from typing import Protocol as Protocol
from typing import Set as Set
from typing import Tuple as Tuple

import pg_store as pg_store
import wire as wire

from plan_store.base import (
    _account_or_none as _account_or_none,
    _fp as _fp,
    _json as _json,
    _profile as _profile,
    _small_version as _small_version,
    _utcnow as _utcnow,
    _version_args as _version_args,
    _version_race as _version_race,
    ACTIVITY_FEEDBACK_DAYS as ACTIVITY_FEEDBACK_DAYS,
    ACTIVITY_LOCK_CLASS as ACTIVITY_LOCK_CLASS,
    check_plan_id as check_plan_id,
    CLEANUP_STATES as CLEANUP_STATES,
    DAY_FEEDBACK_DAYS as DAY_FEEDBACK_DAYS,
    DRAFT_DAYS as DRAFT_DAYS,
    ENDED_DAYS as ENDED_DAYS,
    FP_RE as FP_RE,
    HASH_RE as HASH_RE,
    LIVE_STATES as LIVE_STATES,
    LOG as LOG,
    MAX_JSON_BYTES as MAX_JSON_BYTES,
    META_ACCOUNT as META_ACCOUNT,
    META_INSTALL_TAG as META_INSTALL_TAG,
    META_MISMATCH as META_MISMATCH,
    META_SALT as META_SALT,
    new_plan_id as new_plan_id,
    OPEN_STATUSES as OPEN_STATUSES,
    PLAN_ID_RE as PLAN_ID_RE,
    PlanNotFound as PlanNotFound,
    PlanStore as PlanStore,
    SCHEMA as SCHEMA,
    STATUSES as STATUSES,
    StoreError as StoreError,
    TOKEN_DAYS as TOKEN_DAYS,
    WORKOUT_STATES as WORKOUT_STATES,
)
from plan_store.checks import (
    _active_only as _active_only,
    _activity_args as _activity_args,
    _activity_cutoff as _activity_cutoff,
    _activity_given as _activity_given,
    _activity_id as _activity_id,
    _activity_row as _activity_row,
    _body_sessions as _body_sessions,
    _change_ids as _change_ids,
    _change_status as _change_status,
    _check_given as _check_given,
    _checked_changes as _checked_changes,
    _date_arg as _date_arg,
    _day_args as _day_args,
    _day_cutoff as _day_cutoff,
    _garmin_id as _garmin_id,
    _plan_status as _plan_status,
    _REASON_RE as _REASON_RE,
    _small_int as _small_int,
    _small_json as _small_json,
    _token_args as _token_args,
    _token_checked as _token_checked,
    _token_status as _token_status,
    _workout_args as _workout_args,
    CHANGE_ID_RE as CHANGE_ID_RE,
    CHANGE_KINDS as CHANGE_KINDS,
    CHANGE_STATUSES as CHANGE_STATUSES,
    check_change as check_change,
    check_change_id as check_change_id,
    check_day_sessions as check_day_sessions,
    check_feedback as check_feedback,
    check_link as check_link,
    check_token as check_token,
    check_workout_key as check_workout_key,
    CLAIMABLE as CLAIMABLE,
    DAY_FEEDBACK_KEYS as DAY_FEEDBACK_KEYS,
    day_session_problems as day_session_problems,
    FeedbackError as FeedbackError,
    fingerprint as fingerprint,
    key_ok as key_ok,
    LINK_STATUSES as LINK_STATUSES,
    LOCAL_STATE as LOCAL_STATE,
    MAX_CHANGE_JSON_BYTES as MAX_CHANGE_JSON_BYTES,
    MAX_CHANGES as MAX_CHANGES,
    MAX_GARMIN_ID as MAX_GARMIN_ID,
    MAX_SESSIONS_PER_DAY as MAX_SESSIONS_PER_DAY,
    merge_feedback as merge_feedback,
    new_token as new_token,
    ops_digest as ops_digest,
    PAIN_LOCATIONS as PAIN_LOCATIONS,
    PlanConflict as PlanConflict,
    ROLE_RE as ROLE_RE,
    RUN_SLOTS as RUN_SLOTS,
    SESSION_KEY_RE as SESSION_KEY_RE,
    TOKEN_FIRST_USE as TOKEN_FIRST_USE,
    token_hash as token_hash,
    TOKEN_PREFIXES as TOKEN_PREFIXES,
    TOKEN_RE as TOKEN_RE,
    TOKEN_RESUME as TOKEN_RESUME,
    TOKEN_STATUSES as TOKEN_STATUSES,
    TokenRefused as TokenRefused,
    WORKOUT_KEY_RE as WORKOUT_KEY_RE,
)
from plan_store.memory import (
    MemoryPlanStore as MemoryPlanStore,
)
from plan_store.pg import (
    _loads as _loads,
    _psycopg as _psycopg,
    for_history_store as for_history_store,
    PgPlanStore as PgPlanStore,
)
