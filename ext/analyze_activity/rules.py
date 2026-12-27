"""analyze_activity's rules and limits: ANALYSIS_RULES_VERSION, RULES, the call and FIT-file
limits and the fixed texts."""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Dict, List


LOG = logging.getLogger("garmin_ext.analyze")

ANALYSIS_RULES_VERSION = 3
# A planned workout done on another day is looked for from this many days after it to this many before it, as
# get_weekly_status counts a moved session (its PLAN_EARLY_DAYS and PLAN_LATE_DAYS).
MOVED_EARLY_DAYS = 1
MOVED_LATE_DAYS = 2
# workout.source when the planned workout came from the server's own copy (workout_copies.py), and the longest wait.
SAVED_COPY = "server_saved_copy"
COPY_TIMEOUT_S = 4.0
# The legs of a multisport activity read, one Garmin call each: a triathlon has 5 with its transitions.
LEGS_MAX = 10
# Zwift names the activity of a workout "Zwift - <the workout's name>"; the calendar has the name alone. Only this
# prefix is left out of the comparison: another app's is added when a real activity shows it.
APP_NAME_PREFIX = re.compile(r"\A\s*Zwift\s+-\s+")

RULES: Dict[str, Any] = {
    "band_near_pct": 5.0,
    "min_lap_s": 10.0,
    "unlinked_split_ratio": 1.25,
    "similar_rep_pct": 10.0,
    "step_order_tolerance_pct": 15.0,
    "step_order_tolerance_s": 5.0,
    "step_order_min_share": 0.8,
    "step_order_tail_lap_max_s": 60.0,
    # A ride whose laps all have about the same share of their power targets, hard and easy laps alike: the targets
    # were set for another FTP than the trainer app used (scaled_share).
    "scaled_min_laps": 8,
    "scaled_min_target_ratio": 1.5,
    "scaled_tolerance_pct": 10.0,
    "scaled_min_share": 0.8,
    "scaled_min_outside_share": 0.5,
    "swim_set_rest_max_s": 180.0,
    "median_min_lengths": 8,
    "kick_strokes_max": 2,
    "fins_speed_ratio": 1.3,
    "fins_strokes_ratio": 0.70,
    "fins_set_strokes_ratio": 0.75,
    "fins_set_min_strict": 2,
    "length_error_fast_ratio": 1.9,
    "length_error_slow_ratio": 0.55,
    "length_error_strokes_ratio": 1.6,
    "concise_sets_max": 12,
    "detailed_rows_max": 300,
    # How it felt (ACTIVITY_FEEDBACK=on): the usual-effort check.
    "felt_harder_days": 180,
    "felt_harder_records_max": 50,
    "felt_harder_min_records": 5,
    "felt_harder_rpe_over_median": 2,
}
# The rules each kind of answer reports in thresholds_used.
_RULES_INTERVALS = ("band_near_pct", "min_lap_s", "unlinked_split_ratio", "similar_rep_pct")
_RULES_SCALED = (
    "scaled_min_laps",
    "scaled_min_target_ratio",
    "scaled_tolerance_pct",
    "scaled_min_share",
    "scaled_min_outside_share",
)
_RULES_SWIM = (
    "swim_set_rest_max_s",
    "median_min_lengths",
    "kick_strokes_max",
    "fins_speed_ratio",
    "fins_strokes_ratio",
    "fins_set_strokes_ratio",
    "fins_set_min_strict",
    "length_error_fast_ratio",
    "length_error_slow_ratio",
    "length_error_strokes_ratio",
)
_RULES_FEEL = ("felt_harder_days", "felt_harder_records_max", "felt_harder_min_records", "felt_harder_rpe_over_median")
_RULES_STEP_ORDER = (
    "step_order_tolerance_pct",
    "step_order_tolerance_s",
    "step_order_min_share",
    "step_order_tail_lap_max_s",
)
FORMATS = ("concise", "detailed")
# A concise answer stays under this many tokens (the tests count len(json) / CHARS_PER_TOKEN).
CONCISE_MAX_TOKENS = 1500
CHARS_PER_TOKEN = 3.0
CALL_TIMEOUT_S = 30.0
DEADLINE_S = 45.0
SWIM_HISTORY_WEEKS = 8
# Key mode: the activity's FIT file is read in a worker thread (never on the server's event loop), for at most
# FIT_PARSE_S seconds (analyze_fit stops itself then), and at most FIT_PARSES_MAX files at a time; a call past
# that answers without laps (security review M2).
FIT_PARSE_S = 20.0
FIT_PARSES_MAX = 2
_FIT_SLOTS = threading.BoundedSemaphore(FIT_PARSES_MAX)
# The history worker (store_only) waits up to FIT_SLOT_WAIT_S for a slot, checking every FIT_SLOT_POLL_S; still
# none, the job goes back to the queue for FIT_BUSY_DEFER_S without using an attempt (jobqueue.Defer, group
# FIT_BUSY_GROUP): busy slots say nothing about the activity, so they never fail it for good.
FIT_SLOT_WAIT_S = FIT_PARSE_S + 5.0
FIT_SLOT_POLL_S = 0.25
FIT_BUSY_DEFER_S = 60.0
FIT_BUSY_GROUP = "fit_busy"
FIT_BUSY_TEXT = "other activity files are being read; try again in a minute"
# Garmin has no activity with that id: the fixed "No data:" answer (no id, no Garmin text). tool_errors reads it as
# no_data too, and the history worker fails such a job for good (analysis_jobs: sc.NoData).
NO_ACTIVITY_TEXT = (
    "No data: Garmin has no activity with this id. Check the id (ids come from get_activities or "
    "get_activities_by_date); repeating the same call will not help."
)
# No verdict on a ride's reps (reps.scaled_share); the server cannot tell which of the two it was.
SCALED_TEXT = (
    "the laps, hard and easy alike, are at about {share}% of their power targets: most likely the "
    "targets were set for another FTP, or the intensity was changed in a trainer app, so no rep is judged by them"
)
# The most laps and pool lengths read from Garmin's splits, as analyze_fit reads from the file (MAX_LAPS,
# MAX_LENGTHS there): no real activity has more, and the answer says when some were left out.
LAPS_MAX = 1000
LENGTHS_MAX = 5000
_EASY = frozenset(("warmup", "cooldown", "recovery", "recover", "rest"))
_GARMIN_EASY_INTENSITY = frozenset(("warmup", "cooldown", "recovery", "rest"))
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TYPE_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,59}")
_STROKES = frozenset(("freestyle", "backstroke", "breaststroke", "butterfly", "drill", "mixed", "im"))
BEST_DISTANCES_M = (25, 50, 100)
# The swim best efforts get_metric_trend keeps (analysis_trend.EFFORTS["swim"]), by best_normal_s.
TREND_SWIM_EFFORTS_M = (100, 400)
# The swim block lists at most this many fins_suspected lengths (lengths.fins_suspected counts them all).
FINS_LISTED = 10

Missing = List[Dict[str, str]]
