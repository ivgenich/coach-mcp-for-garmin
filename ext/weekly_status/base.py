"""The weekly status rules' numbers (RULES_VERSION, THRESHOLDS, the budgets), the English label tables, and the
small helpers every part of the report uses."""

from __future__ import annotations

import datetime as dt
import re
import time
from typing import Any, Dict, Mapping, Optional

import daily_status as ds
import status_common as sc


RULES_VERSION = 3

# Weekly rules v3 (v2 + plan completion over due workouts only, below): starting values, to calibrate
# after a few weeks of use.
THRESHOLDS: Dict[str, Any] = {
    "hrv_drop_ms": 5,  # hrv_down: avg_7d <= avg_28d - 5 (or avg_7d < balanced_low)
    "sleep_h": 6,  # a night shorter than this is a short night
    "short_nights": 3,  # short_nights: at least this many short nights
    "volume_jump_ratio": 1.3,  # volume_jump: total_hours >= 1.3 x prev_total_hours ...
    "volume_min_prev_h": 3,  # ... when prev_total_hours >= 3
    "load_high_status": ["HIGH", "VERY_HIGH"],  # load_high: Garmin's acwrStatus
    "completion_pct": 70,  # low_completion: completion_pct < 70 ...
    "completion_min_scheduled": 3,  # ... with at least 3 workouts scheduled
    "gear_pct": 90,  # gear_near_limit: pct_of_max >= 90
    "long_session_min": 60,  # decoupling: the longest bike/run of at least 60 min
    "decoupling_stable_pct": 5,  # |decoupling_pct| < 5: stable
    "decoupling_large_pct": 10,  # |decoupling_pct| > 10: large drift
}

LEVEL_EN = {"green": "Green", "yellow": "Yellow", "red": "Red", "incomplete": "Incomplete data"}
TEXT_FORMATS = ("", "markdown")
MAX_WORDS = 300

# Whole-report budget (Garmin calls of every round); see status_common.fetch_all.
DEADLINE_S = 60.0
CALL_TIMEOUT_S = 30.0
# The training-plan counts (PLAN_TRACKING=on) get this long after the Garmin calls; slower: no training_plan.
PLAN_TIMEOUT_S = 3.0
_PLAN_COUNT_KEYS = ("planned", "done", "partial", "missed", "replaced", "moved", "open")
# v4: training_plan.by_sport's names in the text (a multisport plan).
_PLAN_SPORT_EN = {"swim": "swim", "bike": "bike", "run": "run", "tri": "triathlon"}
# FIT download + parse of a long ride: fitparse is slow on a 3-4 h file.
FIT_TIMEOUT_S = 45.0
# Finished drift results, newest last: decoding a long FIT file costs seconds
# of CPU, and Garmin's ORIGINAL file of a finished activity does not change.
DRIFT_CACHE_SIZE = 16
# 14 days of activities in one call; a triathlete's fortnight is far below it. A full page counts as an
# incomplete volume comparison (_activities_cut).
ACTIVITY_LIMIT = 100
WEIGHT_LOOKBACK_DAYS = 90
# v2: a planned workout counts when done on its day, at most 1 day earlier or 2 days later (v1: any day of the
# week, which credited sessions done before the workout was even planned). Never after end_date or today.
PLAN_EARLY_DAYS = 1
PLAN_LATE_DAYS = 2
# v3: completed and completion_pct count only workouts already due (dated up to min(end_date, today)); a
# workout still ahead that Garmin already linked is done_early, so the pct never passes 100. One set of week
# edges for both sides: workouts dated start..end, activities started start 00:00 .. min(end_date, today).
# Also v3 (unreleased with it): of the matchings completing the most workouts, the one with the most same-day
# matches (status_common.match_completion_pairs).
# v2 steadiness check for the long session's decoupling: a halves comparison means something only when the
# effort was even. Indoor sessions are steady; outdoors a ride needs a variability index (normalized / average
# power) of at most STEADY_MAX_VI and both sports less climbing per hour than their limit, else the hills (or
# coasting) move output and heart rate apart and the drift number is terrain, not fatigue.
# 1.10, not the textbook 1.05: an outdoor ride with stops and coasting on flat roads sits near 1.05-1.10
# and still gives a meaningful drift; the hilly rides this rule targets sit well above (or fail the climb limit).
STEADY_MAX_VI = 1.10
STEADY_MAX_ASCENT_M_PER_H = {"bike": 300.0, "run": 100.0}
# Activity types / FIT sub-sports done indoors (substrings, lower-case).
INDOOR_MARKERS = ("indoor", "virtual", "treadmill", "trainer", "spin")
# Elevation steps smaller than this are noise when the details chart's ascent is summed.
ELEVATION_NOISE_M = 3.0
# get_gear_stats calls per report (gear with a distance limit first).
GEAR_STATS_MAX = 8
# Days before end_date whose hrvSummary.weeklyAvg feeds avg_7d / avg_28d.
HRV_WEEKS = (0, 7, 14, 21)
# get_activity_details chart size; no polyline (GPS) is requested.
DETAILS_MAX_CHART = 2000
DETAILS_MIN_SAMPLES = 60

SCHEDULE_QUERY = 'query{{workoutScheduleSummariesScalar(startDate:"{start}", endDate:"{end}")}}'

SPORTS = ("run", "bike", "swim", "other")
SPORT_EN = {"run": "run", "bike": "bike", "swim": "swim", "other": "other"}
HRV_STATUS_EN = {"BALANCED": "balanced", "UNBALANCED": "unbalanced", "LOW": "low", "POOR": "poor", "NONE": "no status"}
ACWR_STATUS_EN = {"LOW": "low", "OPTIMAL": "optimal", "HIGH": "high", "VERY_HIGH": "very high", "NONE": "none"}
# Garmin's trainingStatusFeedbackPhrase without its variant suffix (RECOVERY_1 -> RECOVERY).
TRAINING_STATUS_EN = {
    "PRODUCTIVE": "productive",
    "MAINTAINING": "maintaining",
    "RECOVERY": "recovery",
    "PEAKING": "peaking",
    "UNPRODUCTIVE": "unproductive",
    "DETRAINING": "detraining",
    "OVERREACHING": "overreaching",
    "STRAINED": "strained",
    "NO_STATUS": "no status",
    "PAUSED": "paused",
}
TRAINING_BALANCE_EN = {
    "BALANCED": "balanced",
    "AEROBIC_LOW_SHORTAGE": "low aerobic shortage",
    "AEROBIC_HIGH_SHORTAGE": "high aerobic shortage",
    "ANAEROBIC_SHORTAGE": "anaerobic shortage",
    "AEROBIC_LOW_FOCUS": "low aerobic focus",
    "AEROBIC_HIGH_FOCUS": "high aerobic focus",
    "ANAEROBIC_FOCUS": "anaerobic focus",
    "NO_DATA": "no data",
}
GEAR_EN = {"shoes": "shoes", "bike": "bike"}

NO_DATA = "no data"
# The fixed sentence of "week_in_progress" (1.4.5): the report's last day is today or later.
IN_PROGRESS_EN = "This week is not over: its totals, averages and changes are of the days so far, so its changes do not compare like with like."


# --- small helpers ------------------------------------------------------------


def _str(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _first_num(obj: Any, *keys: str) -> Optional[float]:
    if not isinstance(obj, dict):
        return None
    for key in keys:
        value = sc.num(obj.get(key))
        if value is not None and abs(value) <= sc.INT_MAX:
            return value
    return None


def _ge(a: float, b: float) -> bool:
    """a >= b, tolerant of float noise (1.3 * 10 is 13.000000000000002)."""
    return a >= b - 1e-9


def _iso_day(value: Any) -> Optional[dt.date]:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _phrase_key(phrase: Optional[str]) -> Optional[str]:
    return re.sub(r"_\d+$", "", phrase) if phrase else None


def _label_map(table: Mapping[Any, str], code: Optional[str]) -> Optional[str]:
    """English for a Garmin code; the raw code when the table does not know it."""
    if code is None:
        return None
    return table.get(_phrase_key(code), code)


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _skip(reason: str) -> Dict[str, Any]:
    return {"ok": False, "error": f"skipped: {reason}", "fetched_at": _utc_stamp(), "ms": 0}


def _left(started: float) -> float:
    """Seconds left of the whole-report deadline."""
    return DEADLINE_S - (time.monotonic() - started)


# Dict keys that are identifiers (device-keyed maps such as latestTrainingStatusData).
_ID_KEY_RE = re.compile(r"^(\d{4,}|[0-9a-fA-F]{32}|[0-9a-fA-F-]{36})$")


def _mask_keys(obj: Any) -> Any:
    """Copy of a payload whose identifier-like keys read "<id>" (for key_paths)."""
    if isinstance(obj, dict):
        return {("<id>" if _ID_KEY_RE.match(str(k)) else k): _mask_keys(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mask_keys(v) for v in obj[:1]]
    return obj


# 1.3.2: the week's morning check-ins (CHECKIN=on). The same fields and values as the daily status' "checkin"
# (daily_status.checkin_out), the answers counted as given; no rule reads them here.
CHECKIN_LEGS = ("fresh", "normal", "heavy", "sore")
CHECKIN_SYMPTOMS = (ds.SYMPTOMS_NONE, ds.SYMPTOMS_ABOVE, ds.SYMPTOMS_BELOW)
_SYMPTOMS_EN = {
    ds.SYMPTOMS_NONE: "none",
    ds.SYMPTOMS_ABOVE: "nose and throat",
    ds.SYMPTOMS_BELOW: "chest, fever or aches",
}
_CAP_EN = {ds.CAP_REST: "rest", ds.CAP_NO_HARD: "no hard session", ds.CAP_SHORTEN: "shorten"}
