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

import copy
import datetime as dt
import asyncio
import importlib
import logging
import math
import re
import threading
import time
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
    cast,
)
from zoneinfo import ZoneInfo

import mcp2_compat
import status_common as sc
import text_hygiene as th

# v2 (1.2.0): the plan's sessions not on the calendar count as planned workouts (plan_planned).
# v3 (1.2.1): the pain cap (apply_pain_cap) on the recommendation; flags, levels and thresholds as in v1.
# v4 (1.2.5): the pain cap also reads the pain logged by date (log_feedback's date form, plan_tracking.recent_day_pain),
# with or without an active plan; pain_cap.source says which. Without such a record every answer is v3's.
# v5 (1.3.0): one cap stage (apply_caps) in both modes: the morning check-in (CHECKIN=on) as a third pain source and
# its symptoms and feel; the new code "rest"; caps, recommendation_uncapped, plan_swap and level_reason in the answer.
RULES_VERSION = 5

log = logging.getLogger("garmin_ext.plans")

THRESHOLDS: Dict[str, Any] = {
    "hrv_drop_ms": 10,
    "hrv_trend_days": 3,
    "rhr_rise_bpm": 5,
    "sleep_h": 6,
    "readiness": 40,
    "acwr_yellow": 1.3,
    "acwr_red": 1.5,
    "recovery_h": 6,
    "long_min": {"run": 75, "bike": 150, "swim": 75, "other": 90},
    "long_km": {"run": 15, "bike": 70, "swim": 3.5},
    # A range target is hard from these fractions of the athlete's own
    # thresholds. Power: Coggan's zone 4 starts at 91% of FTP. Heart rate: 95%
    # of the lactate-threshold heart rate. Pace: 90% of Garmin's
    # lactate-threshold speed, on purpose below the textbook ~95% (Friel's
    # zone 4 starts near 105% of threshold pace time): checked against real
    # coach-written plans, over/under and interval main sets sit at 93-94% of
    # Garmin's estimate (the coach's threshold is slower than Garmin's), while
    # easy running stays below ~88%.
    "hard_pace_of_lt_speed": 0.90,
    "hard_power_of_ftp": 0.91,
    "hard_hr_of_lthr": 0.95,
    # The hard steps of a workout must add up to this much work, in seconds
    # or in metres: a few strides do not make a run hard.
    "hard_min_work_s": 300,
    "hard_min_work_m": 1000,
}

# Budgets in seconds (module globals so the tests can shrink them).
CALL_TIMEOUT_S = sc.DEFAULT_CALL_TIMEOUT_S
DEADLINE_S = sc.DEFAULT_DEADLINE_S
# Scheduled workouts of today and tomorrow whose steps are fetched, at most.
MAX_WORKOUT_DETAILS = 4
# The training-plan lookup (PLAN_TRACKING=on) gets this long, after the Garmin calls; slower: no plan section.
PLAN_TIMEOUT_S = 3.0
# The activity search of one day reads pages of ACTIVITY_PAGE, at most ACTIVITY_PAGES of them.
ACTIVITY_PAGE = 20
ACTIVITY_PAGES = 5
# Daily text budget (principle 3: readable on a phone in under a minute).
MAX_WORDS = 150
TEXT_FORMATS = ("markdown",)
NO_VALUE = "no data"

LEVEL_EN: Dict[Any, str] = {"green": "Green", "yellow": "Yellow", "red": "Red", "incomplete": "Incomplete data"}

RECOMMENDATION_EN: Dict[Any, str] = {
    "as_planned": "Train as planned.",
    "as_planned_may_stop": "Train as planned; stop if it doesn't feel right.",
    "zone2_or_shorten": "Turn the session into Zone 2 or shorten it.",
    "short_zone2_or_rest": "Short Zone 2 or rest.",
    "shorten": "Shorten the session.",
    "no_planned_workout": "No workout planned today.",
    "no_recovery_data": "No sleep or readiness data; decide by feel.",
    "done_today": "Today's workout is already done.",
    # rules v5: only the check-in's chest, fever or aches cap gives it (apply_caps)
    "rest": "Rest today.",
}
# done_today when more than one workout was planned (and all were done).
DONE_TODAY_PLURAL_EN = "Today's workouts are already done."
# The pain cap (rules v3, PLAN_TRACKING=on; apply_pain_cap): the codes it leaves as they are (already Zone 2 or
# less), and its advice, in the words of log_feedback's progression_hold and the weekly review's A6. Rules v4: the
# pain's source (pain_cap.source) and the advice for pain logged by date, which names no plan session.
# Rules v5: "rest" stays too, and the check-in's pain is a third source.
PAIN_CAP_KEEPS = frozenset({"zone2_or_shorten", "short_zone2_or_rest", "rest"})
PAIN_FROM_PLAN = "plan_session"
PAIN_BY_DATE = "logged_by_date"
PAIN_FROM_CHECKIN = "checkin"
PAIN_CAP_ADVICE_EN = (
    "Pain of 4 or more, or sharp pain, after a recent plan session: no hard session today. If "
    "it persists or is sharp, see a physiotherapist or doctor. Training guidance, not medical "
    "advice."
)
PAIN_CAP_ADVICE_BY_DATE_EN = (
    "Pain of 4 or more, or sharp pain, logged for yesterday or today: no hard session today, and tell "
    "the coach who sets the sessions. If it persists or is sharp, see a physiotherapist or doctor. "
    "Training guidance, not medical advice."
)
PAIN_CAP_ADVICE_CHECKIN_EN = (
    "Pain of 4 or more, or sharp pain, in the check-in: no hard session today, and tell the coach who sets the "
    "sessions. If it persists or is sharp, see a physiotherapist or doctor. Training guidance, not medical advice."
)
PAIN_CAP_ADVICE: Dict[str, str] = {
    PAIN_FROM_PLAN: PAIN_CAP_ADVICE_EN,
    PAIN_BY_DATE: PAIN_CAP_ADVICE_BY_DATE_EN,
    PAIN_FROM_CHECKIN: PAIN_CAP_ADVICE_CHECKIN_EN,
}
# Red flags, stop and refer: the fixed referral sentence (it names no condition) and the short rule that starts
# the descriptions of get_daily_status, log_feedback and log_checkin (1.3.1: first, so a client that shows only
# the start still shows it), so Claude reads it where no Project or server instructions arrive. The server
# instructions (server_instructions.py, first paragraph) and the coach Project (recipes/coach-project/
# instructions.md, ## Health) hold the same sentence; tests check them all. No rule of the server reads it: the
# athlete's words never reach a level or a recommendation.
RED_FLAG_REFERRAL_EN = (
    "That symptom needs a doctor's check before any training: skip training today, and if "
    "it is severe or getting worse, call your local emergency number now."
)
RED_FLAG_NOTE = (
    "Red flags: if the athlete reports in this chat chest pain or pressure, fainting or near-fainting, "
    "palpitations, fever, shortness of breath at rest, or sharp or worsening pain, give no training advice, store "
    'nothing they did not give, name no cause and say word for word: "' + RED_FLAG_REFERRAL_EN + '" '
    "Logged pain is not a red flag: pass on pain_cap's advice."
)
# 1.4.1 (review D5): the tools that store pain (log_feedback, log_checkin) start their own text with this, so pain
# the athlete calls sharp while logging it gets the red-flag sentence first; pain_cap's advice is for pain logged
# before. get_daily_status has no room for it, and stores nothing.
RED_FLAG_LOG = "Sharp or worsening pain reported now is a red flag even if they ask to log it: say the sentence first."

# Rules v5 (1.3.0), the morning check-in (CHECKIN=on, ext/checkin.py). The fields of a record (null: not answered)
# and the values each may hold; anything else reads as not answered. The two symptom groups are the IOC 2022
# consensus' "above the neck" and "below the neck or systemic" groups; the names say groups, not conditions.
CHECKIN_KEYS = ("feel", "legs", "symptoms", "pain", "pain_location", "sharp")
CHECKIN_LEGS = frozenset({"fresh", "normal", "heavy", "sore"})
SYMPTOMS_NONE = "none"
SYMPTOMS_ABOVE = "nose_throat"
SYMPTOMS_BELOW = "chest_fever_aches"
CHECKIN_SYMPTOMS = frozenset({SYMPTOMS_NONE, SYMPTOMS_ABOVE, SYMPTOMS_BELOW})
_PAIN_LOCATION_RE = re.compile(r"[a-z][a-z_]{0,39}")
# The caps (apply_caps), strongest first, and where each comes from (caps[].source).
CAP_REST = "rest"
CAP_NO_HARD = "no_hard"
CAP_SHORTEN = "shorten"
CAP_KINDS = (CAP_REST, CAP_NO_HARD, CAP_SHORTEN)
CAP_SOURCE_SYMPTOMS = "checkin_symptoms"
CAP_SOURCE_FEEL = "checkin_feel"
CAP_SOURCE_OF_PAIN = {PAIN_FROM_PLAN: PAIN_FROM_PLAN, PAIN_BY_DATE: PAIN_BY_DATE, PAIN_FROM_CHECKIN: "checkin_pain"}
# Feel 1 or 2 of 5 with a flag: these codes become "shorten"; every other code stays.
FEEL_LOW = (1, 2)
SHORTEN_CAP_FROM = frozenset({"as_planned", "as_planned_may_stop", "no_recovery_data"})
CAP_ADVICE_REST_EN = RED_FLAG_REFERRAL_EN + " Training guidance, not medical advice."
CAP_ADVICE_NOSE_THROAT_EN = (
    "Nose and throat symptoms only: easy only today, no hard session. If symptoms spread below the neck (chest, "
    "fever, aches) or get worse, rest and see a doctor. If a coach sets your sessions, tell them. Training "
    "guidance, not medical advice."
)
CAP_ADVICE_FEEL_EN = (
    "Feel 1 or 2 of 5 in the check-in, and a rule flagged your recovery: shorten today's session. Training "
    "guidance, not medical advice."
)
# The A8 pointer (plan_swap): the weekly review proposes the swap; get_daily_status changes nothing.
PLAN_SWAP_CAPS = frozenset({CAP_REST, CAP_NO_HARD})

FLAG_LEVELS = {
    "low_hrv": "yellow",
    "hrv_low_trend": "red",
    "high_rhr": "yellow",
    "short_sleep": "yellow",
    "sleep_debt": "red",
    "low_readiness": "yellow",
    "load_spike": "red",
    "load_rising": "yellow",
    "recovery_incomplete": "yellow",
}

# Fields the daily text prints, listed first in "missing" when null (the order
# "missing" has always had); every other null field follows (missing_paths()).
TEXT_FIELDS = (
    "recovery.sleep_hours",
    "recovery.sleep_score",
    "recovery.hrv",
    "recovery.hrv_7d",
    "recovery.rhr",
    "recovery.rhr_7d",
    "recovery.readiness",
    "recovery.recovery_hours",
    "load.acwr",
    "load.acwr_status",
    "load.yesterday",
    "today",
    "tomorrow",
)

# Data sections whose null fields "missing" lists, in answer order.
MISSING_SECTIONS = ("recovery", "load", "today", "today_done", "tomorrow")
# Null by design, never listed: readiness_latest is null whenever the newest
# reading is the morning one or has the same score.
NULL_BY_DESIGN = frozenset({"recovery.readiness_latest"})
# Key mode: null because Garmin's Personal API does not serve them (never
# listed then). The ones the text prints (TEXT_FIELDS) are still listed.
KEY_MODE_NULL = frozenset(
    {
        "recovery.readiness_level",
        "load.acute",
        "load.chronic",
        "load.acwr_percent",
        "load.readiness_acute_load",
    }
)
# A timestamp is listed only when the value it times is there.
COMPANION_FIELDS = {
    "recovery.readiness_at": "recovery.readiness",
    "recovery.readiness_context": "recovery.readiness",
    "recovery.recovery_hours_at": "recovery.recovery_hours",
}

ACWR_SPIKE_STATUSES = ("HIGH", "VERY_HIGH")

# Workout classification. A step other than warmup, cooldown, recovery or
# rest is hard when
#   a) a primary or secondary heart-rate / power / pace zone target is >= 4;
#   b) a pace/speed range's midpoint speed is >= hard_pace_of_lt_speed x the
#      running lactate-threshold speed (runs);
#   c) a power range's midpoint is >= hard_power_of_ftp x cycling FTP (rides;
#      a range written in % FTP is compared as it is, any sport);
#   d) a heart-rate bpm range's midpoint is >= hard_hr_of_lthr x the
#      lactate-threshold heart rate;
#   e) when the threshold a range needs is unknown (always for swim pace):
#      only an interval step inside a repeat of >= 2 iterations counts.
# The steps that qualify must also add up to hard_min_work_s seconds or
# hard_min_work_m metres. A range is custom low/high values without a zone
# number. Workouts synced from TrainingPeaks put pace ranges on easy
# single-step runs, which is why a bare range does not make a workout hard.
_HARD_ZONE = 4
# Intensity target types -> what they measure. The lap / 3 s / 10 s / 30 s
# keys only change the averaging window (TrainingPeaks rides arrive as
# power.3s with watt ranges). Cadence, grade, resistance and swim-stroke
# targets say nothing about intensity and are left out.
_TARGET_KINDS = {
    "heart.rate.zone": "HR",
    "heart.rate.lap": "HR",
    "pace.zone": "pace",
    "speed.zone": "pace",
    "speed.lap": "pace",
    "power.zone": "power",
    "power.between": "power",
    "power.lap": "power",
    "power.3s": "power",
    "power.10s": "power",
    "power.30s": "power",
}
_EASY_STEP_TYPES = ("warmup", "cooldown", "recovery", "recover", "rest")
# Athlete thresholds the range rules use (internal key, key in "thresholds_athlete").
ATHLETE_FIELDS = (("lt_speed_mps", "lt_pace_min_km"), ("lt_hr", "lt_hr"), ("ftp_w", "ftp_w"))
_RANGE_RULES = {  # reference -> (THRESHOLDS factor, words in the reason)
    "lt_speed_mps": ("hard_pace_of_lt_speed", "threshold speed"),
    "lt_hr": ("hard_hr_of_lthr", "threshold HR"),
    "ftp_w": ("hard_power_of_ftp", "FTP"),
    "percent_ftp": ("hard_power_of_ftp", "FTP"),
}
# Plausible running threshold speeds in m/s (8:20 to 2:23 min/km). Garmin's
# raw unit is unusual (cm/ms); a value outside this band means it changed, and
# the threshold is treated as unknown instead of silently misjudging ranges.
_LT_SPEED_MPS_BAND = (2.0, 7.0)
# Unstructured workouts (no steps) are hard only by name, on English keywords. Rules version 2 (1.2.0 app test):
# "fartlek" and "progression" too (a speed-play run and a run that builds to a hard finish are quality sessions).
_HARD_NAME_RE = re.compile(
    r"\binterval|\btempo|\bthreshold|\bvo2|\brac(?:e|es|ing)\b|\bhard\b|\bbrick|\bfartlek|\bprogression",
    re.IGNORECASE,
)
# Phrases whose keyword says the opposite, removed before the keyword match: "pre-race" / "post-race" (the run
# before or after a race), "not hard" / "no hard" / "non-hard", and a keyword negated with "-free"
# ("tempo-free"). Other keywords in the name still count: "Intervals with recovery jogs" stays hard.
_SOFT_NAME_RE = re.compile(
    r"\b(?:pre|post)[- ]?rac(?:e|es|ing)\b|\b(?:not|no|non)[- ]hard\b|\b[a-z0-9]+-free\b",
    re.IGNORECASE,
)
# A shakeout is the easy jog around a race: in its name, "race" names the race, not the workout.
_SHAKEOUT_RE = re.compile(r"\bshake[- ]?out", re.IGNORECASE)
_RACE_WORD_RE = re.compile(r"\brac(?:e|es|ing)\b", re.IGNORECASE)

_SPORT_EN = {"run": "run", "bike": "bike", "swim": "swim", "other": "other", "tri": "triathlon"}
_OTHER_TYPE_EN = {
    "strength_training": "strength",
    "yoga": "yoga",
    "pilates": "pilates",
    "walking": "walk",
    "hiking": "hike",
    "multi_sport": "multisport",
    "mobility": "mobility",
}
_READINESS_LEVEL_EN = {
    "PRIME": "prime",
    "HIGH": "high",
    "MODERATE": "moderate",
    "LOW": "low",
    "POOR": "poor",
}
_ACWR_STATUS_EN = {"LOW": "low", "OPTIMAL": "optimal", "HIGH": "high", "VERY_HIGH": "very high"}

_ID_SEGMENT_RE = re.compile(r"^(?:\d{3,}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{8,})$")


# --- small helpers ------------------------------------------------------------


def _text(value: Any) -> Optional[str]:
    """A non-empty stripped string, else None."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _status_code(value: Any) -> Optional[str]:
    text = _text(value)
    return text.upper() if text else None


def _pos_int(value: Any) -> Optional[int]:
    """Rounded positive number (Garmin sends 0 or negatives for "no value")."""
    v = sc.num(value)
    return int(round(v)) if v is not None and v > 0 else None


def _nonneg_int(value: Any) -> Optional[int]:
    v = sc.num(value)
    return int(round(v)) if v is not None and v >= 0 else None


def _minutes(seconds: Any) -> Optional[int]:
    v = sc.num(seconds)
    return int(round(v / 60)) if v is not None and v >= 0 else None


def _km(meters: Any) -> Optional[float]:
    v = sc.num(meters)
    return round(v / 1000, 1) if v is not None and v >= 0 else None


def _first_positive(*values: Any) -> Optional[float]:
    for value in values:
        v = sc.num(value)
        if v is not None and v > 0:
            return v
    return None


def _fmt_threshold(value: Any) -> str:
    """6 -> '6', 1.5 -> '1.5', 6.0 -> '6' (thresholds as written in labels)."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _upstream(module: str, name: str) -> Optional[Callable[..., Any]]:
    """garmin_mcp.<module>.<name>, or None when garmin_mcp is not installed (unit tests)."""
    try:
        mod = importlib.import_module(f"garmin_mcp.{module}")
    except ImportError:
        return None
    return getattr(mod, name, None)


def _hours_from_minutes_fallback(minutes: Any, phrase: Any = None) -> Optional[float]:
    """Stand-in with the contract of upstream's _hours_from_recovery_minutes.

    Used only when garmin_mcp is not importable (plain unit tests); the
    server always uses upstream's (selfcheck() makes sure it exists).
    """
    if phrase == "REACHED_ZERO":
        return 0.0
    v = sc.num(minutes)
    if v is None or v < 0:
        return None
    return round(float(v) / 60.0, 1)


def _hours_from_recovery_minutes(minutes: Any, phrase: Any) -> Optional[float]:
    fn = _upstream("health_wellness", "_hours_from_recovery_minutes") or _hours_from_minutes_fallback
    return fn(minutes, phrase)


def _lt_speed_fallback(value: Any) -> Optional[float]:
    """Stand-in for upstream's training._lactate_threshold_speed_mps (plain unit tests).

    Garmin sends the lactate-threshold speed in cm/ms: m/s = raw x 10.
    """
    v = sc.num(value)
    return v * 10 if v else None


def lt_speed_mps(raw: Any) -> Optional[float]:
    """Running lactate-threshold speed in m/s from Garmin's raw value, or None."""
    v = sc.num(raw)
    if v is None or v <= 0:
        return None
    fn = _upstream("training", "_lactate_threshold_speed_mps") or _lt_speed_fallback
    mps = sc.num(fn(v))
    low, high = _LT_SPEED_MPS_BAND
    return mps if mps is not None and low <= mps <= high else None


def pace_min_km(speed_mps: Any) -> Optional[str]:
    """3.7 m/s -> "4:30" (minutes per km)."""
    v = sc.num(speed_mps)
    if v is None or v <= 0:
        return None
    seconds = int(round(1000 / v))
    return f"{seconds // 60}:{seconds % 60:02d}"


# --- extraction: sleep --------------------------------------------------------


def night(payload: Any, day: str) -> Optional[Dict[str, Any]]:
    """dailySleepDTO of the night that ended on `day`, or None.

    Garmin files a night under its wake date and answers with an empty shell
    (no sleep seconds) until the phone has synced; a DTO of another calendar
    date is not this night either.
    """
    dto = sc.dig(payload, "dailySleepDTO")
    if not isinstance(dto, dict):
        return None
    seconds = sc.num(dto.get("sleepTimeSeconds"))
    if seconds is None or seconds <= 0:
        return None
    if dto.get("calendarDate") != day:
        return None
    return dto


def _clock(value: Any, *, local: bool, zone: ZoneInfo) -> Optional[str]:
    """HH:MM from a Garmin timestamp: epoch ms or an ISO string.

    *TimestampLocal epoch values are the local wall clock written as if it
    were UTC, so they are formatted in UTC; GMT values are converted to zone.
    """
    v = sc.num(value)
    if v is not None and v > 0:
        try:
            moment = dt.datetime.fromtimestamp(v / 1000, dt.timezone.utc)
        except (OverflowError, ValueError, OSError):
            return None
        return (moment if local else moment.astimezone(zone)).strftime("%H:%M")
    parsed = sc.parse_garmin_time(value)
    if parsed is None:
        return None
    if not local:
        parsed = parsed.replace(tzinfo=dt.timezone.utc).astimezone(zone)
    return parsed.strftime("%H:%M")


def sleep_end_local(dto: Optional[Dict[str, Any]], zone: ZoneInfo) -> Optional[str]:
    if not isinstance(dto, dict):
        return None
    return _clock(dto.get("sleepEndTimestampLocal"), local=True, zone=zone) or _clock(
        dto.get("sleepEndTimestampGMT"), local=False, zone=zone
    )


def sleep_hours(payload: Any, day: str) -> Optional[float]:
    dto = night(payload, day)
    return sc.sleep_hours(dto["sleepTimeSeconds"] / 3600) if dto else None


def extract_sleep(payload: Any, day: str, zone: ZoneInfo) -> Dict[str, Any]:
    """Sleep fields of the night that ended on `day` (all None when not synced)."""
    out: Dict[str, Any] = {
        "sleep_hours": None,
        "sleep_hhmm": None,
        "sleep_score": None,
        "rem_min": None,
        "deep_min": None,
        "awake_min": None,
        "sleep_end_local": None,
        "spo2_avg": None,
        "spo2_min": None,
        "resp_sleep_avg": None,
        "overnight_hrv": None,
    }
    dto = night(payload, day)
    if dto is None:
        return out
    seconds = dto["sleepTimeSeconds"]
    out["sleep_hours"] = sc.sleep_hours(seconds / 3600)
    out["sleep_hhmm"] = sc.hours_to_hmm(seconds / 3600)
    out["sleep_score"] = _pos_int(sc.dig(dto, "sleepScores", "overall", "value"))
    out["rem_min"] = _minutes(dto.get("remSleepSeconds"))
    out["deep_min"] = _minutes(dto.get("deepSleepSeconds"))
    out["awake_min"] = _minutes(dto.get("awakeSleepSeconds"))
    out["sleep_end_local"] = sleep_end_local(dto, zone)
    out["spo2_avg"] = _pos_int(sc.dig(payload, "wellnessSpO2SleepSummaryDTO", "averageSpo2"))
    out["spo2_min"] = _pos_int(sc.dig(payload, "wellnessSpO2SleepSummaryDTO", "lowestSpo2"))
    resp = sc.num(dto.get("averageRespirationValue"))
    out["resp_sleep_avg"] = round(resp, 1) if resp is not None and resp > 0 else None
    out["overnight_hrv"] = _pos_int(sc.dig(payload, "avgOvernightHrv"))
    return out


# --- extraction: daily summary, HRV, readiness, load, activities --------------


def extract_stats(payload: Any) -> Dict[str, Any]:
    p = payload if isinstance(payload, dict) else {}
    return {
        "rhr": _pos_int(p.get("restingHeartRate")),
        # Garmin's 7-day average probably includes today; accepted.
        "rhr_7d": _pos_int(p.get("lastSevenDaysAvgRestingHeartRate")),
        # The day's latest value (for a past date: its last reading, not the morning's).
        "body_battery": _nonneg_int(p.get("bodyBatteryMostRecentValue")),
        "body_battery_wake": _nonneg_int(p.get("bodyBatteryAtWakeTime")),
        # Whole-day average (so far, for today). Negative values mean "not enough data".
        "stress_avg": _nonneg_int(p.get("averageStressLevel")),
    }


def extract_hrv(payload: Any) -> Dict[str, Any]:
    summary = sc.dig(payload, "hrvSummary")
    s = summary if isinstance(summary, dict) else {}
    baseline = s.get("baseline")
    hrv_range = None
    if isinstance(baseline, dict):
        hrv_range = {
            "low_upper": _pos_int(baseline.get("lowUpper")),
            "balanced_low": _pos_int(baseline.get("balancedLow")),
            "balanced_upper": _pos_int(baseline.get("balancedUpper")),
        }
    return {
        "hrv": _pos_int(s.get("lastNightAvg")),
        "hrv_7d": _pos_int(s.get("weeklyAvg")),
        "hrv_status": _status_code(s.get("status")),
        "hrv_range": hrv_range,
    }


def hrv_trend_point(payload: Any) -> Optional[Tuple[int, int]]:
    """(weeklyAvg, baseline.balancedLow) of one day, or None if either is missing."""
    s = sc.dig(payload, "hrvSummary")
    if not isinstance(s, dict):
        return None
    weekly = _pos_int(s.get("weeklyAvg"))
    low = _pos_int(sc.dig(s, "baseline", "balancedLow"))
    if weekly is None or low is None:
        return None
    return weekly, low


def readiness_snapshots(payload: Any, day: str) -> List[Dict[str, Any]]:
    """Training Readiness snapshots of `day` that carry a score, newest first."""
    if isinstance(payload, dict):
        items: List[Any] = [payload]
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    snaps = [
        s for s in items if isinstance(s, dict) and s.get("calendarDate") == day and sc.num(s.get("score")) is not None
    ]
    # The ISO strings sort chronologically; GMT first, since the local clock
    # of a travelling watch can run out of order.
    snaps.sort(key=lambda s: str(s.get("timestamp") or s.get("timestampLocal") or ""), reverse=True)
    return snaps


# Training Readiness inputContext values: when Garmin wrote the row.
WAKEUP_CONTEXT = "AFTER_WAKEUP_RESET"
POST_EXERCISE_CONTEXT = "AFTER_POST_EXERCISE_RESET"
REALTIME_CONTEXT = "UPDATE_REALTIME_VARIABLES"
# recovery.readiness_context: which kind of row the readiness score came from. Usually "wake_up"; without a
# wake-up row (the watch not worn overnight) morning_snapshot falls back to a newer row, and the context says so.
READINESS_CONTEXTS: Dict[Any, str] = {
    WAKEUP_CONTEXT: "wake_up",
    POST_EXERCISE_CONTEXT: "post_exercise",
    REALTIME_CONTEXT: "realtime",
}
_READINESS_CONTEXT_EN = {"wake_up": "at wake-up", "post_exercise": "after a workout", "realtime": "during the day"}


def _pre_sleep_row(snap: Dict[str, Any]) -> bool:
    """A realtime row written before the night was scored (it has no sleep score).

    Garmin writes one just after midnight; it describes yesterday evening,
    not this morning.
    """
    return snap.get("inputContext") == REALTIME_CONTEXT and sc.num(snap.get("sleepScore")) is None


def morning_snapshot(snaps: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The row that holds the morning's readiness, from snaps (newest first), or None.

    The newest wake-up row; until there is one, the newest row that is not a
    pre-sleep realtime row (a post-exercise row counts). None = no morning
    readiness yet.
    """
    for snap in snaps:
        if snap.get("inputContext") == WAKEUP_CONTEXT:
            return snap
    for snap in snaps:
        if not _pre_sleep_row(snap):
            return snap
    return None


def snapshot_time(snap: Dict[str, Any], zone: ZoneInfo) -> Optional[dt.datetime]:
    """When a readiness snapshot was taken, as an aware datetime.

    The GMT "timestamp" is used when present. "timestampLocal" is the
    watch's wall clock: reading it in the report's zone is off by the
    offset whenever the watch is in another time zone, so it is only the
    fallback.
    """
    gmt = snap.get("timestamp")
    v = sc.num(gmt)
    if v is not None and v > 0:
        try:
            return dt.datetime.fromtimestamp(v / 1000, dt.timezone.utc)
        except (OverflowError, ValueError, OSError):
            return None
    parsed = sc.parse_garmin_time(gmt)
    if parsed is not None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    local = sc.parse_garmin_time(snap.get("timestampLocal"))
    return local.replace(tzinfo=zone) if local is not None else None


def _snapshot_clock(snap: Dict[str, Any], zone: ZoneInfo) -> Optional[str]:
    """Local HH:MM (in zone) of a readiness snapshot, or None."""
    taken = snapshot_time(snap, zone)
    return taken.astimezone(zone).strftime("%H:%M") if taken is not None else None


def primary_device_id(training_status: Any) -> Optional[str]:
    """Id of the device Garmin marks as the primary training device, or None.

    Internal only: it selects that watch's readiness rows and never reaches
    the status.
    """
    latest = sc.dig(training_status, "mostRecentTrainingStatus", "latestTrainingStatusData")
    if not isinstance(latest, dict):
        return None
    for key, record in latest.items():
        if isinstance(record, dict) and record.get("primaryTrainingDevice") is True:
            device = record.get("deviceId")
            return str(device if device is not None else key)
    return None


def extract_readiness(
    payload: Any,
    day: str,
    *,
    zone: ZoneInfo,
    now: dt.datetime,
    is_today: bool,
    device_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Readiness of the morning; acute load and recovery hours from the newest snapshot of `day`.

    Score and level come from morning_snapshot() (the wake-up row; null
    before there is a usable row). Acute load and the recovery clock come
    from the newest row, since every workout resets them. With several
    watches each one writes its own rows: when device_id (the primary
    training device) has rows for the day, only its rows are read,
    otherwise all rows. recoveryTime is the recovery clock at snapshot time;
    for today the hours elapsed since then are subtracted (floor 0).
    """
    out: Dict[str, Any] = {
        "readiness": None,
        "readiness_level": None,
        "readiness_at": None,
        "readiness_context": None,
        "readiness_latest": None,
        "recovery_hours": None,
        "recovery_hours_at": None,
        "acute_load": None,
    }
    snaps = readiness_snapshots(payload, day)
    if device_id is not None:
        own = [s for s in snaps if s.get("deviceId") is not None and str(s.get("deviceId")) == device_id]
        snaps = own or snaps
    if not snaps:
        return out
    morning = morning_snapshot(snaps)
    newest = snaps[0]
    if morning is not None:
        out["readiness"] = _nonneg_int(morning.get("score"))
        out["readiness_level"] = _status_code(morning.get("level"))
        out["readiness_at"] = _snapshot_clock(morning, zone)
        out["readiness_context"] = READINESS_CONTEXTS.get(morning.get("inputContext"))
        latest = _nonneg_int(newest.get("score"))
        if newest is not morning and latest != out["readiness"]:
            out["readiness_latest"] = latest
    out["acute_load"] = _nonneg_int(newest.get("acuteLoad"))
    # recoveryTimeChangePhrase says how the clock changed at this snapshot.
    # On a post-exercise row REACHED_ZERO means the clock had run out BEFORE
    # the workout, and recoveryTime is the NEW recovery (seen on live rows:
    # many hours right after a workout that followed a wake-up row with about
    # a minute left, counting down at the later rows). Upstream's helper
    # reads REACHED_ZERO as 0, which is right for the other rows only.
    phrase = newest.get("recoveryTimeChangePhrase")
    if newest.get("inputContext") == POST_EXERCISE_CONTEXT:
        phrase = None
    hours = _hours_from_recovery_minutes(newest.get("recoveryTime"), phrase)
    if hours is not None and is_today and hours > 0:
        taken = snapshot_time(newest, zone)
        if taken is not None:
            # In UTC: two datetimes of one ZoneInfo subtract as wall clocks, an hour off across a DST change
            # (a row with only timestampLocal is in the report's zone, as `now` is).
            elapsed = (now.astimezone(dt.timezone.utc) - taken.astimezone(dt.timezone.utc)).total_seconds() / 3600
            if elapsed > 0:
                hours = max(0.0, hours - elapsed)
    out["recovery_hours"] = round(float(hours), 1) if hours is not None else None
    if hours is not None:
        out["recovery_hours_at"] = _snapshot_clock(newest, zone)
    return out


def pick_training_device(latest: Any) -> Dict[str, Any]:
    """The record upstream's training._select_training_device picks without a device list.

    That is the record marked primaryTrainingDevice, else the first non-empty
    one. Upstream can also match the primary tracker from get_devices(); this
    report skips that extra Garmin call (with one watch both pick the same).
    """
    entries = [v for v in latest.values() if isinstance(v, dict) and v] if isinstance(latest, dict) else []
    for record in entries:
        if record.get("primaryTrainingDevice") is True:
            return record
    return entries[0] if entries else {}


def extract_load(payload: Any) -> Dict[str, Any]:
    latest = sc.dig(payload, "mostRecentTrainingStatus", "latestTrainingStatusData")
    record = pick_training_device(latest)
    dto = record.get("acuteTrainingLoadDTO")
    d = dto if isinstance(dto, dict) else {}
    return {
        "acute": _nonneg_int(d.get("dailyTrainingLoadAcute")),
        "chronic": _nonneg_int(d.get("dailyTrainingLoadChronic")),
        "acwr": sc.acwr_ratio(
            d.get("dailyTrainingLoadAcute"), d.get("dailyTrainingLoadChronic"), d.get("dailyAcuteChronicWorkloadRatio")
        ),
        "acwr_status": _status_code(d.get("acwrStatus")),
        "acwr_percent": _nonneg_int(d.get("acwrPercent")),
    }


def extract_sessions(payload: Any, *, start: bool = False) -> Optional[List[Dict[str, Any]]]:
    """Completed activities from the activity-list search, oldest first.

    None when the fetch failed (unknown), [] when Garmin listed nothing.
    start=True adds "start_local", the local start time (HH:MM).
    """
    if payload is None:
        return None
    if not isinstance(payload, list):
        return []  # 204 No Content arrives as {}
    sessions = []
    for a in sorted((x for x in payload if isinstance(x, dict)), key=lambda x: str(x.get("startTimeLocal") or "")):
        type_key = _text(sc.dig(a, "activityType", "typeKey"))
        aerobic = sc.num(a.get("aerobicTrainingEffect"))
        anaerobic = sc.num(a.get("anaerobicTrainingEffect"))
        session = {
            "sport": sc.sport_group(type_key),
            "type": type_key,
            "name": th.name_or_none(a.get("activityName")),
        }
        if start:
            started = sc.parse_garmin_time(a.get("startTimeLocal"))
            session["start_local"] = started.strftime("%H:%M") if started is not None else None
        session.update(
            {
                "minutes": _minutes(a.get("duration")),
                "km": _km(a.get("distance")),
                "avg_hr": _pos_int(a.get("averageHR")),
                "max_hr": _pos_int(a.get("maxHR")),
                "load": _nonneg_int(a.get("activityTrainingLoad")),
                "aerobic_te": round(aerobic, 1) if aerobic is not None else None,
                "anaerobic_te": round(anaerobic, 1) if anaerobic is not None else None,
            }
        )
        sessions.append(session)
    return sessions


def completion_activities(
    payload: Any, zone: Optional[ZoneInfo] = None, day: Optional[dt.date] = None
) -> List[Dict[str, Any]]:
    """A day's activities in status_common.match_completions' shape, in start order.

    The date comes from status_common.activity_times: startTimeLocal, else
    (day given, the local date the list was asked for) that day, else
    startTimeGMT read in zone. The activity ids only pair activities with
    workouts; they never reach the status.
    """
    if not isinstance(payload, list):
        return []
    tz: dt.tzinfo = zone if zone is not None else dt.timezone.utc
    timed = [(sc.activity_times(a, tz, day), a) for a in payload if isinstance(a, dict)]
    timed.sort(key=lambda t: (t[0][0] or dt.date.min, t[0][1] or dt.datetime.min))
    out = []
    for i, ((start_day, _), a) in enumerate(timed):
        activity_id = a.get("activityId")
        out.append(
            {
                "date": start_day.isoformat() if start_day is not None else None,
                "sport": sc.completion_sport(sc.dig(a, "activityType", "typeKey")),
                # Without an id each activity still pairs with one workout only.
                "id": activity_id if activity_id is not None else f"#{i}",
            }
        )
    return out


def athlete_thresholds(lactate: Any, ftp: Any) -> Dict[str, Any]:
    """The athlete's thresholds the range rules compare with (None = unknown).

    lactate is garminconnect's get_lactate_threshold() payload (latest:
    {"speed_and_heart_rate": {...}, "power": {...}}), ftp is
    get_cycling_ftp()'s (a dict, or a list of them).
    """
    shr = sc.dig(lactate, "speed_and_heart_rate")
    shr = shr if isinstance(shr, dict) else {}
    records = ftp if isinstance(ftp, list) else [ftp]
    ftp_w = next(
        (w for w in (_pos_int(r.get("functionalThresholdPower")) for r in records if isinstance(r, dict)) if w), None
    )
    return {"lt_speed_mps": lt_speed_mps(shr.get("speed")), "lt_hr": _pos_int(shr.get("heartRate")), "ftp_w": ftp_w}


def thresholds_read(needed: Sequence[str], athlete: Optional[Dict[str, Any]]) -> List[str]:
    """The "thresholds_read" field (1.2.0 app test 9c): the thresholds_athlete keys this status read from Garmin,
    those a planned workout's range target needed and any other value the same read gave (the lactate-threshold
    read gives both its values). A null listed here is one Garmin did not give (it is in `missing`); a key not
    listed was not needed today and its null says nothing about Garmin."""
    a = athlete or {}
    return [field for key, field in ATHLETE_FIELDS if key in needed or a.get(key) is not None]


def athlete_out(athlete: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The "thresholds_athlete" field: no ids, pace as m:ss per km."""
    a = athlete or {}
    return {"lt_pace_min_km": pace_min_km(a.get("lt_speed_mps")), "lt_hr": a.get("lt_hr"), "ftp_w": a.get("ftp_w")}


# --- schedule and workout classification --------------------------------------


def schedule_query(start: str, end: str) -> Dict[str, str]:
    """The calendar query upstream's get_scheduled_workouts sends (dates are validated)."""
    return {"query": f'query{{workoutScheduleSummariesScalar(startDate:"{start}", endDate:"{end}")}}'}


def schedule_entries(payload: Any) -> Optional[List[Dict[str, Any]]]:
    """Scheduled workouts from the GraphQL answer, rest days left out.

    None when the answer carries no "data" object or any "errors" (a GraphQL error), as
    weekly_status.parse_schedule reads it: a null field beside an error is an unknown calendar, not an empty
    one (1.4.1 review C27; the plan writer reads "empty" as "none of our workouts are on it").
    """
    if not isinstance(payload, dict) or payload.get("errors") or not isinstance(payload.get("data"), dict):
        return None
    items = payload["data"].get("workoutScheduleSummariesScalar") or []
    if not isinstance(items, list):
        return None
    return [e for e in items if isinstance(e, dict) and not e.get("isRestDay")]


def _repeat_count(step: Dict[str, Any]) -> int:
    count = sc.num(step.get("repeat_count"))
    if count is None and step.get("end_condition") == "iterations":
        count = sc.num(step.get("end_condition_value"))
    return int(count) if count is not None and count >= 1 else 1


def leaf_steps(curated: Optional[Dict[str, Any]]) -> Iterator[Tuple[Dict[str, Any], int]]:
    """(step, times it runs) for every executable step of a curated workout.

    Repeat groups are flattened and their counts multiplied (nested repeats too).
    """

    def walk(steps: Any, times: int) -> Iterator[Tuple[Dict[str, Any], int]]:
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            if isinstance(step.get("steps"), list) and step["steps"]:
                yield from walk(step["steps"], times * _repeat_count(step))
            elif step.get("type") != "repeat":
                yield step, times

    for segment in (curated or {}).get("segments") or []:
        if isinstance(segment, dict):
            yield from walk(segment.get("steps"), 1)


# A workout's steps for analyze_activity (1.4.0): the same walk as leaf_steps, but in the order a watch runs them
# and with the step numbers a lap carries. No rule of this module reads them.
MAX_EXECUTED_STEPS = 500


def executed_steps(curated: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The executable steps of a curated workout in the order they run: a repeat group's steps once per round
    (nested repeats too), at most MAX_EXECUTED_STEPS."""
    out: List[Dict[str, Any]] = []

    def walk(steps: Any) -> None:
        for step in steps if isinstance(steps, list) else []:
            if len(out) >= MAX_EXECUTED_STEPS:
                return
            if not isinstance(step, dict):
                continue
            if isinstance(step.get("steps"), list) and step["steps"]:
                for _ in range(min(_repeat_count(step), MAX_EXECUTED_STEPS)):
                    walk(step["steps"])
            elif step.get("type") != "repeat":
                out.append(step)

    for segment in (curated or {}).get("segments") or []:
        if isinstance(segment, dict):
            walk(segment.get("steps"))
    return out


def step_index_maps(curated: Optional[Dict[str, Any]]) -> Dict[str, Dict[int, Dict[str, Any]]]:
    """{ordering: {step number: executable step}} for the step number Garmin puts on a lap (wktStepIndex).

    Two orderings, since Garmin does not document which one a lap uses: "fit", the FIT file's workout_step list
    (0-based; a repeat group's steps first, then the repeat step itself), and "garmin", Garmin's stepOrder less
    one (0-based, the repeat group before its steps)."""
    fit: Dict[int, Dict[str, Any]] = {}
    garmin: Dict[int, Dict[str, Any]] = {}
    counter = {"fit": 0, "garmin": 0}

    def walk(steps: Any) -> None:
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            order = sc.num(step.get("order"))
            group = isinstance(step.get("steps"), list) and bool(step["steps"])
            if order is not None and order >= 1 and not group and step.get("type") != "repeat":
                garmin[int(order) - 1] = step
            if group:
                walk(step["steps"])
                counter["fit"] += 1  # the repeat step comes after the steps it repeats
            elif step.get("type") == "repeat":
                counter["fit"] += 1
            else:
                fit[counter["fit"]] = step
                counter["fit"] += 1

    for segment in (curated or {}).get("segments") or []:
        if isinstance(segment, dict):
            walk(segment.get("steps"))
    return {"fit": fit, "garmin": garmin}


def step_range_bounds(step: Dict[str, Any], label: str) -> Tuple[Optional[float], Optional[float]]:
    """(low, high) of the range step_ranges() yielded with this label: the step's own two values, low first."""
    prefix = "secondary_" if label else ""
    low = sc.num(step.get(f"{prefix}target_value_low"))
    high = sc.num(step.get(f"{prefix}target_value_high"))
    if low is None or high is None:
        return None, None
    return (low, high) if low <= high else (high, low)


def _sum_distance_m(leaves: List[Tuple[Dict[str, Any], int]]) -> Optional[float]:
    """Meters of the steps that end on distance (status_common.step_distance_m: meters in every pool),
    or None when no step does."""
    values = [
        (sc.step_distance_m(step) or 0.0) * times
        for step, times in leaves
        if step.get("end_condition") == "distance" and sc.num(step.get("end_condition_value")) is not None
    ]
    return sum(values) if values else None


def _total_seconds(leaves: List[Tuple[Dict[str, Any], int]]) -> Optional[float]:
    """A workout's duration from its steps, only when every step ends on time.

    The timed steps alone are not the duration: a swim of distance repeats
    with timed rests would show just its rests, and a lap-button step has no
    length at all. Then the duration is unknown.
    """
    total = 0.0
    for step, times in leaves:
        value = sc.num(step.get("end_condition_value"))
        if step.get("end_condition") != "time" or value is None:
            return None
        total += value * times
    return total if leaves else None


def _target_kind(table: Dict[str, str], value: Any) -> Optional[str]:
    return table.get(value) if isinstance(value, str) else None


def step_ranges(step: Dict[str, Any]) -> Iterator[Tuple[str, str, float, Optional[str]]]:
    """(label, kind, midpoint, unit) of each explicit low/high target of a step, primary first."""
    for prefix, label in (("", ""), ("secondary_", "secondary ")):
        kind = _target_kind(_TARGET_KINDS, step.get(f"{prefix}target_type"))
        if not kind or step.get(f"{prefix}target_zone") is not None:
            continue
        low = sc.num(step.get(f"{prefix}target_value_low"))
        high = sc.num(step.get(f"{prefix}target_value_high"))
        if low is None or high is None or low <= 0 or high <= 0:
            continue
        yield label, kind, (low + high) / 2, _text(step.get(f"{prefix}target_value_unit"))


def range_reference(kind: str, sport: str, unit: Optional[str]) -> Optional[str]:
    """What a range target is compared with.

    An athlete threshold key, "percent_ftp" (a range already in % FTP), or
    None when no threshold applies and the repeat fallback decides: swim
    pace, speed on a bike, watts outside cycling (cycling FTP does not fit
    running power), heart rate in percent.
    """
    if unit == "percent":
        return "percent_ftp" if kind == "power" else None
    if kind == "power":
        return "ftp_w" if sport == "bike" else None
    if kind == "HR":
        return "lt_hr"
    return "lt_speed_mps" if sport == "run" else None


def _counted_steps(cur: Optional[Dict[str, Any]]) -> Iterator[Tuple[Dict[str, Any], int]]:
    for step, times in leaf_steps(cur):
        if step.get("type") not in _EASY_STEP_TYPES:
            yield step, times


def thresholds_needed(workouts: List[Tuple[str, Optional[Dict[str, Any]]]]) -> List[str]:
    """Athlete thresholds the range targets of these (sport, curated workout) pairs need."""
    found = {
        range_reference(kind, sport, unit)
        for sport, cur in workouts
        for step, _ in _counted_steps(cur)
        for _, kind, _, unit in step_ranges(step)
    }
    return [key for key, _ in ATHLETE_FIELDS if key in found]


def _has_valueless_target(step: Dict[str, Any]) -> bool:
    """An intensity target (primary or secondary) with no zone number and no usable low/high pair.

    Swim workouts arrive like this (pace.zone, nothing else): the step's
    intensity is unknown, not easy.
    """
    for prefix in ("", "secondary_"):
        if not _target_kind(_TARGET_KINDS, step.get(f"{prefix}target_type")):
            continue
        if step.get(f"{prefix}target_zone") is not None:
            continue
        low = sc.num(step.get(f"{prefix}target_value_low"))
        high = sc.num(step.get(f"{prefix}target_value_high"))
        if low is None or high is None or low <= 0 or high <= 0:
            return True
    return False


def hard_from_steps(
    leaves: List[Tuple[Dict[str, Any], int]],
    sport: str = "other",
    athlete: Optional[Dict[str, Any]] = None,
    thresholds: Dict[str, Any] = THRESHOLDS,
) -> Tuple[bool, str]:
    """(hard, reason); rules a-e above.

    The reason names the rule of the first step that qualifies and how much
    work the qualifying steps add up to. They must reach hard_min_work_s
    seconds or hard_min_work_m metres (step value x repeat iterations); a
    qualifying step that ends on the lap button, or any other open end, is
    enough by itself. A distance step's value is meters in every pool
    (status_common.step_distance_m).
    """
    athlete = athlete or {}
    best: Optional[Tuple[float, str]] = None  # highest range below its threshold, for the reason
    first: Optional[str] = None
    seconds = metres = 0.0
    open_ended = False
    valueless = 0  # steps with an intensity target that carries no zone and no low/high values
    for step, times in leaves:
        step_type = step.get("type")
        if step_type in _EASY_STEP_TYPES:
            continue
        if _has_valueless_target(step):
            valueless += 1
        rule: Optional[str] = None
        for prefix, label in (("", ""), ("secondary_", "secondary ")):
            kind = _target_kind(_TARGET_KINDS, step.get(f"{prefix}target_type"))
            zone_number = sc.num(step.get(f"{prefix}target_zone"))
            if kind and zone_number is not None and zone_number >= _HARD_ZONE:
                rule = f"{label}{kind} zone {int(zone_number)}"
                break
        if rule is None:
            for label, kind, mid, unit in step_ranges(step):
                ref = range_reference(kind, sport, unit)
                base = 100.0 if ref == "percent_ftp" else (sc.num(athlete.get(ref)) if ref else None)
                if base:
                    factor_key, words = _RANGE_RULES[cast(str, ref)]  # base is set only when ref is
                    # Rounded so that a range exactly at the threshold counts.
                    ratio = round(mid / base, 4)
                    text = f"{label}{kind} range at {round(ratio * 100)}% of {words}"
                    if ratio >= thresholds[factor_key]:
                        rule = text
                        break
                    if best is None or ratio > best[0]:
                        best = (ratio, text)
                elif step_type == "interval" and times >= 2:
                    why = "swim pace" if sport == "swim" and kind == "pace" else "no threshold"
                    rule = f"{label}{kind} range inside a repeat ({why})"
                    break
        if rule is None:
            continue
        if first is None:
            first = f"{step_type} step {rule}"
        value = sc.num(step.get("end_condition_value"))
        if step.get("end_condition") == "time" and value is not None:
            seconds += value * times
        elif step.get("end_condition") == "distance" and value is not None:
            metres += (sc.step_distance_m(step) or 0.0) * times
        else:
            open_ended = True

    if first is None:
        if valueless:
            reason = "intensity unknown: targets without values"
        else:
            reason = f"no step at zone {_HARD_ZONE}+ or at threshold intensity"
        return False, reason + (f"; highest {best[1]}" if best else "")
    parts = ([f"{int(round(seconds))} s"] if seconds else []) + ([f"{int(round(metres))} m"] if metres else [])
    parts += ["an open-ended step"] if open_ended else []
    work = " + ".join(parts) or "0 s"
    min_s, min_m = thresholds["hard_min_work_s"], thresholds["hard_min_work_m"]
    if open_ended or seconds >= min_s or metres >= min_m:
        return True, f"{first}; hard work {work}"
    return False, (
        f"{first}, but only {work} of hard work (under {_fmt_threshold(min_s)} s and {_fmt_threshold(min_m)} m)"
    )


def hard_from_name(name: Optional[str]) -> Tuple[bool, str]:
    text = _SOFT_NAME_RE.sub(" ", name or "")
    if _SHAKEOUT_RE.search(text):
        text = _RACE_WORD_RE.sub(" ", text)
    match = _HARD_NAME_RE.search(text)
    if match:
        return True, f"name keyword '{match.group(0)}'"
    return False, "no hard keyword in the name"


def long_check(
    sport: str, minutes: Optional[int], km: Optional[float], thresholds: Dict[str, Any] = THRESHOLDS
) -> Tuple[bool, str]:
    long_min = thresholds["long_min"].get(sport, thresholds["long_min"]["other"])
    if minutes is not None and minutes >= long_min:
        return True, f"{minutes} min >= {_fmt_threshold(long_min)} min ({sport})"
    long_km = thresholds["long_km"].get(sport)
    if long_km is not None and km is not None and km >= long_km:
        return True, f"{km} km >= {_fmt_threshold(long_km)} km ({sport})"
    return False, f"below {_fmt_threshold(long_min)} min" + (
        f" and {_fmt_threshold(long_km)} km" if long_km is not None else ""
    )


def workout_sport(entry: Optional[Dict[str, Any]], curated: Optional[Dict[str, Any]]) -> str:
    e = entry if isinstance(entry, dict) else {}
    c = curated if isinstance(curated, dict) else {}
    return sc.sport_group(e.get("workoutType") or c.get("sport"))


def classify_workout(
    entry: Optional[Dict[str, Any]],
    curated: Optional[Dict[str, Any]],
    thresholds: Dict[str, Any] = THRESHOLDS,
    *,
    athlete: Optional[Dict[str, Any]] = None,
    unavailable: str = "workout details unavailable",
) -> Dict[str, Any]:
    """One planned workout: estimate, class and why.

    entry is the calendar summary (workoutScheduleSummariesScalar item),
    curated upstream's _curate_workout_details() of the workout, or None when
    the details could not be read. Without details the workout is judged like
    an unstructured one (name keywords and the estimate) and `structured` is
    null. athlete holds the thresholds range targets are compared with
    (athlete_thresholds()). "completed" here is Garmin's own link only;
    mark_completed() settles it with the day's activities.
    """
    entry = entry if isinstance(entry, dict) else {}
    cur = curated if isinstance(curated, dict) else None
    # Cleaned before the keyword match: "tem<U+200B>po" reads "tempo" (hard), as the user sees it.
    name = th.name_or_none(entry.get("workoutName")) or th.name_or_none((cur or {}).get("name"))
    sport = workout_sport(entry, cur)
    leaves = list(leaf_steps(cur)) if cur is not None else []
    structured = None if cur is None else bool(leaves)

    seconds = _first_positive(
        entry.get("estimatedDurationInSecs"),
        (cur or {}).get("estimated_duration_seconds"),
        _total_seconds(leaves),
    )
    meters = _first_positive(
        entry.get("estimatedDistanceInMeters"),
        (cur or {}).get("estimated_distance_meters"),
        _sum_distance_m(leaves),
    )
    minutes = _minutes(seconds)
    km = _km(meters)

    if structured:
        hard, hard_reason = hard_from_steps(leaves, sport, athlete, thresholds)
    else:
        hard, hard_reason = hard_from_name(name)
    long_, long_reason = long_check(sport, minutes, km, thresholds)

    reasons = [r for r, on in ((hard_reason, hard), (long_reason, long_)) if on] or [hard_reason, long_reason]
    if structured is None:
        reasons.insert(0, unavailable)
    return {
        "name": name,
        "sport": sport,
        "km": km,
        "minutes": minutes,
        "class": "hard_or_long" if hard or long_ else "easy",
        "hard": hard,
        "long": long_,
        "structured": structured,
        "reason": "; ".join(reasons),
        "completed": entry.get("associatedActivityId") is not None,
    }


def mark_completed(
    workouts: List[Dict[str, Any]], entries: List[Dict[str, Any]], activities: List[Dict[str, Any]]
) -> None:
    """Set each classified workout's "completed" with status_common.match_completions.

    Done = linked by Garmin, or an activity of the same sport group on the
    same local date (one activity per workout; "other" sports pair by type
    key, see status_common.completion_sport). entries are the calendar items the workouts
    were classified from, in the same order; activities come from
    completion_activities().
    """
    scheduled = [
        {
            "date": e.get("scheduleDate"),
            "sport": w.get("sport")
            if w.get("sport") in ("run", "bike", "swim")
            else sc.completion_sport(e.get("workoutType")),
            "activity_id": e.get("associatedActivityId"),
        }
        for e, w in zip(entries, workouts)
    ]
    for w, done in zip(workouts, sc.match_completions(scheduled, activities)):
        w["completed"] = bool(done)


# --- rules --------------------------------------------------------------------


def flag_label(flag_id: str, thresholds: Dict[str, Any] = THRESHOLDS, *, by_status: bool = False) -> str:
    """English flag label, "Name: detail"; each one states its threshold."""
    t = {k: _fmt_threshold(v) for k, v in thresholds.items() if not isinstance(v, dict)}
    labels = {
        "low_hrv": f"Low HRV: {t['hrv_drop_ms']} ms or more below the 7-day average",
        "hrv_low_trend": f"Low HRV trend: below the balanced range {t['hrv_trend_days']} days in a row",
        "high_rhr": f"High resting HR: {t['rhr_rise_bpm']} bpm or more above the 7-day average",
        "short_sleep": f"Short sleep: under {t['sleep_h']} h",
        "sleep_debt": f"Sleep debt: under {t['sleep_h']} h two nights in a row",
        "low_readiness": f"Low readiness: Training Readiness below {t['readiness']}",
        "load_spike": (
            "Load spike: ACWR status HIGH or VERY_HIGH" if by_status else f"Load spike: ACWR above {t['acwr_red']}"
        ),
        "load_rising": f"Load rising: ACWR above {t['acwr_yellow']}",
        "recovery_incomplete": f"Recovery not finished: {t['recovery_h']} h or more on a hard or long day",
    }
    return labels[flag_id]


def _flag(flag_id: str, thresholds: Dict[str, Any], **kw: Any) -> Dict[str, str]:
    return {"id": flag_id, "level": FLAG_LEVELS[flag_id], "label_en": flag_label(flag_id, thresholds, **kw)}


def _has_hard_or_long(workouts: Optional[List[Dict[str, Any]]]) -> bool:
    return any(w.get("class") == "hard_or_long" for w in workouts or [])


def _not_done(workouts: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Workouts still ahead: the day's rules ignore the ones already completed."""
    return [w for w in workouts or [] if not w.get("completed")]


def evaluate_rules(
    recovery: Dict[str, Any],
    load: Dict[str, Any],
    today: Optional[List[Dict[str, Any]]],
    hrv_trend: Optional[List[Optional[Tuple[int, int]]]] = None,
    thresholds: Dict[str, Any] = THRESHOLDS,
    in_range: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, str]], List[str]]:
    """Daily rules v1 -> (flags, missing input paths).

    A rule with a null input is skipped and its null inputs are returned as
    status paths. hrv_trend holds Garmin's (weeklyAvg, balancedLow) per day,
    the report day first; the earlier days have no field of their own in the
    status, so they are reported as "hrv_trend.d-1", "hrv_trend.d-2".

    in_range (1.2.4, an answer field only): a list the ids of the rules that
    had every input and did not fire are appended to, in rule order. It
    changes no flag; recovery_incomplete is checked only on a hard or long
    day, so on an easy day it is in neither list.
    """
    t = thresholds
    flags: List[Dict[str, str]] = []
    missing: List[str] = []
    quiet: List[str] = in_range if in_range is not None else []

    def need(*inputs: Tuple[str, Any]) -> bool:
        absent = [path for path, value in inputs if value is None]
        missing.extend(p for p in absent if p not in missing)
        return not absent

    r, ld = recovery, load
    hrv, hrv_7d = r.get("hrv"), r.get("hrv_7d")
    if need(("recovery.hrv", hrv), ("recovery.hrv_7d", hrv_7d)):
        if hrv <= hrv_7d - t["hrv_drop_ms"]:
            flags.append(_flag("low_hrv", t))
        else:
            quiet.append("low_hrv")

    hrv_range = r.get("hrv_range")
    balanced_low = hrv_range.get("balanced_low") if isinstance(hrv_range, dict) else None
    low_path = "recovery.hrv_range.balanced_low" if isinstance(hrv_range, dict) else "recovery.hrv_range"
    days = int(t["hrv_trend_days"])
    earlier = list(hrv_trend[1:days]) if hrv_trend else []
    earlier += [None] * (days - 1 - len(earlier))
    inputs = [("recovery.hrv_7d", hrv_7d), (low_path, balanced_low)]
    inputs += [(f"hrv_trend.d-{i}", point) for i, point in enumerate(earlier, 1)]
    if need(*inputs):
        # need() passed: no value in points is None.
        points = cast(List[Tuple[Any, Any]], [(hrv_7d, balanced_low)] + earlier)
        if all(weekly < low for weekly, low in points):
            flags.append(_flag("hrv_low_trend", t))
        else:
            quiet.append("hrv_low_trend")

    rhr, rhr_7d = r.get("rhr"), r.get("rhr_7d")
    if need(("recovery.rhr", rhr), ("recovery.rhr_7d", rhr_7d)):
        if rhr >= rhr_7d + t["rhr_rise_bpm"]:
            flags.append(_flag("high_rhr", t))
        else:
            quiet.append("high_rhr")

    slept, slept_prev = r.get("sleep_hours"), r.get("sleep_hours_prev")
    debt = False
    if need(("recovery.sleep_hours", slept), ("recovery.sleep_hours_prev", slept_prev)):
        debt = slept < t["sleep_h"] and slept_prev < t["sleep_h"]
        if not debt:
            quiet.append("sleep_debt")
    if need(("recovery.sleep_hours", slept)) and slept < t["sleep_h"] and not debt:
        flags.append(_flag("short_sleep", t))
    elif slept is not None and slept >= t["sleep_h"]:
        quiet.append("short_sleep")
    if debt:
        flags.append(_flag("sleep_debt", t))

    readiness = r.get("readiness")
    if need(("recovery.readiness", readiness)) and readiness < t["readiness"]:
        flags.append(_flag("low_readiness", t))
    elif readiness is not None:
        quiet.append("low_readiness")

    # load_spike: Garmin's own status when it sends one, else the ratio.
    # load_rising: the ratio alone, whatever the status says short of a
    # spike (Garmin always sends a status, so a rule that waited for a
    # missing one would never fire).
    status, acwr = ld.get("acwr_status"), ld.get("acwr")
    spike = False
    if status is not None:
        if status in ACWR_SPIKE_STATUSES:
            spike = True
            flags.append(_flag("load_spike", t, by_status=True))
        else:
            quiet.append("load_spike")
    else:
        need(("load.acwr_status", None))
        if acwr is not None and acwr > t["acwr_red"]:
            spike = True
            flags.append(_flag("load_spike", t))
        elif acwr is not None:
            quiet.append("load_spike")
    if not spike and need(("load.acwr", acwr)) and acwr > t["acwr_yellow"]:
        flags.append(_flag("load_rising", t))
    elif not spike and acwr is not None:
        quiet.append("load_rising")

    # Garmin's calendar has a date but no clock time, so the design's
    # "recovery time longer than the time until the workout" is approximated
    # by "recovery_h or more hours left on a hard or long day". A workout
    # already completed no longer makes the day hard.
    if need(("today", today)) and _has_hard_or_long(_not_done(today)):
        recovery_hours = r.get("recovery_hours")
        if need(("recovery.recovery_hours", recovery_hours)) and recovery_hours >= t["recovery_h"]:
            flags.append(_flag("recovery_incomplete", t))
        elif recovery_hours is not None:
            quiet.append("recovery_incomplete")
    return flags, missing


def _flag_ids(flags: Sequence[Mapping[str, Any]], level: str) -> List[str]:
    """The ids of the flags of one level, in FLAG_LEVELS order (an unknown id last, as given)."""
    order = list(FLAG_LEVELS)
    ids = [str(f["id"]) for f in flags if f.get("level") == level and isinstance(f.get("id"), str)]
    return sorted(ids, key=lambda i: order.index(i) if i in order else len(order))


def level_and_reason(flags: Sequence[Mapping[str, Any]], recovery: Mapping[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """The day's level and why (1.3.0, "level_reason"): {code, flags}, flags the ids the deciding branch counted.

    One function holds the branches, so level_of and level_reason never drift: any red flag -> red (red_flag);
    otherwise sleep and readiness both missing -> incomplete (no_sleep_or_readiness); otherwise 3 or more yellow
    flags -> red (three_yellow_flags), 1-2 -> yellow (yellow_flags), none -> green (no_flags)."""
    reds = [f for f in flags if f.get("level") == "red"]
    if reds:
        return "red", {"code": "red_flag", "flags": _flag_ids(flags, "red")}
    if recovery.get("sleep_hours") is None and recovery.get("readiness") is None:
        return "incomplete", {"code": "no_sleep_or_readiness", "flags": []}
    yellows = sum(1 for f in flags if f.get("level") == "yellow")
    if yellows >= 3:
        return "red", {"code": "three_yellow_flags", "flags": _flag_ids(flags, "yellow")}
    if yellows:
        return "yellow", {"code": "yellow_flags", "flags": _flag_ids(flags, "yellow")}
    return "green", {"code": "no_flags", "flags": []}


def level_of(flags: Sequence[Mapping[str, Any]], recovery: Mapping[str, Any]) -> str:
    return level_and_reason(flags, recovery)[0]


# --- the explain pack (1.3.2): each rule's numbers, never read by the rules ---------------------------------------

# The step each input is reported at (whole ms, bpm and score points; sleep and ACWR to 0.01; recovery time to
# 0.1 h), and its unit. The rules compare these reported values, so the smallest change is a whole number of steps.
EXPLAIN_INPUTS: Dict[str, Tuple[float, Optional[str]]] = {
    "recovery.hrv": (1, "ms"),
    "recovery.hrv_7d": (1, "ms"),
    "recovery.rhr": (1, "bpm"),
    "recovery.sleep_hours": (0.01, "h"),
    "recovery.readiness": (1, None),
    "load.acwr": (0.01, None),
    "recovery.recovery_hours": (0.1, "h"),
}
# to_clear_none of a fired flag without to_clear: load_spike from Garmin's ACWR status, a category, not a number.
NO_CLEAR_GARMIN_STATUS = "garmin_status"
_HELD = "with the other values as they are"


def _on_step(units: float, step: float) -> Any:
    """units x step, rounded to the step's decimals (an int for a whole step)."""
    if float(step).is_integer():
        return int(round(units * step))
    return round(units * step, len(repr(float(step)).split(".")[1]))


def at_least(bound: float, step: float, *, strict: bool) -> Any:
    """The smallest value on the step grid that is >= bound (> bound when strict)."""
    units = round(bound / step, 6)
    return _on_step(math.floor(units) + 1 if strict else math.ceil(units), step)


def at_most(bound: float, step: float, *, strict: bool) -> Any:
    """The largest value on the step grid that is <= bound (< bound when strict)."""
    units = round(bound / step, 6)
    return _on_step(math.ceil(units) - 1 if strict else math.floor(units), step)


def _margin(value: Any, threshold: Any, step: float) -> Any:
    return _on_step(round(abs(value - threshold) / step, 6), step)


def _num_en(value: Any, unit: Optional[str] = None) -> str:
    text = _fmt_threshold(value)
    return f"{text} {unit}" if unit else text


_Trend = Optional[Sequence[Optional[Tuple[int, int]]]]


class _Rule(NamedTuple):
    """One rule's comparison, as evaluate_rules makes it: path's value against threshold."""

    path: str
    value: Any
    threshold: Any
    rule: str
    clear_op: str  # ">=" or "<=": the side of the threshold that clears the flag
    clear_value: Any
    en: str  # the fired flag's sentence
    days: Optional[List[Dict[str, Any]]] = None


def _entry(flag_id: str, c: _Rule) -> Dict[str, Any]:
    step, unit = EXPLAIN_INPUTS[c.path]
    entry: Dict[str, Any] = {
        "id": flag_id,
        "value": c.value,
        "threshold": c.threshold,
        "margin": _margin(c.value, c.threshold, step),
        "unit": unit,
    }
    if c.days is not None:
        entry["days"] = c.days
    change = _on_step(round((c.clear_value - c.value) / step, 6), step)
    entry["rule"] = c.rule
    entry["to_clear"] = {"input": c.path, "op": c.clear_op, "value": c.clear_value, "change": change}
    entry["to_clear_none"] = None
    entry["en"] = c.en
    return entry


def _days(points: Sequence[Tuple[Any, Any]], step: float) -> List[Dict[str, Any]]:
    """The per-day rows of a fired rule over several days (value < threshold on each): d0 the report day."""
    return [
        {"day": f"d-{i}" if i else "d0", "value": v, "threshold": b, "margin": _margin(v, b, step)}
        for i, (v, b) in enumerate(points)
    ]


def _hrv_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    hrv, base, drop = r["hrv"], r["hrv_7d"], t["hrv_drop_ms"]
    line = base - drop
    clear = at_least(line, 1, strict=True)
    en = (
        f"{name}: last night's HRV {_num_en(hrv, 'ms')} is at or below {_num_en(line, 'ms')} (7-day average "
        f"{_num_en(base, 'ms')} minus {_num_en(drop, 'ms')}). It would clear at {_num_en(clear, 'ms')} or more, {_HELD}."
    )
    rule = f"recovery.hrv <= recovery.hrv_7d - {_fmt_threshold(drop)}"
    return _Rule("recovery.hrv", hrv, line, rule, ">=", clear, en)


def _trend_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    count = int(t["hrv_trend_days"])
    points: List[Tuple[Any, Any]] = [(r["hrv_7d"], (r.get("hrv_range") or {}).get("balanced_low"))]
    points += [p for p in list(trend or [])[1:count] if p is not None]
    weekly, low = points[0]
    clear = at_least(low, 1, strict=False)
    en = (
        f"{name}: Garmin's 7-day HRV average was below the low end of the balanced range on each of {count} days; "
        f"today {_num_en(weekly, 'ms')} against {_num_en(low, 'ms')}. With the earlier days as they were, this flag "
        f"would have cleared with today's average at {_num_en(clear, 'ms')} or more."
    )
    rule = f"recovery.hrv_7d < recovery.hrv_range.balanced_low on each of {count} days"
    return _Rule("recovery.hrv_7d", weekly, low, rule, ">=", clear, en, _days(points, 1))


def _rhr_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    rhr, base, rise = r["rhr"], r["rhr_7d"], t["rhr_rise_bpm"]
    line = base + rise
    clear = at_most(line, 1, strict=True)
    en = (
        f"{name}: resting HR {_num_en(rhr, 'bpm')} is at or above {_num_en(line, 'bpm')} (7-day average "
        f"{_num_en(base, 'bpm')} plus {_num_en(rise, 'bpm')}). It would clear at {_num_en(clear, 'bpm')} or less, {_HELD}."
    )
    rule = f"recovery.rhr >= recovery.rhr_7d + {_fmt_threshold(rise)}"
    return _Rule("recovery.rhr", rhr, line, rule, "<=", clear, en)


def _sleep_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    slept, line = r["sleep_hours"], t["sleep_h"]
    clear = at_least(line, 0.01, strict=False)
    under = _fmt_threshold(line)
    if flag_id == "short_sleep":
        en = f"{name}: {_num_en(slept, 'h')} of sleep is under {under} h. It would clear at {_num_en(clear, 'h')} or more."
        rule = f"recovery.sleep_hours < {under}, when sleep_debt does not fire"
        return _Rule("recovery.sleep_hours", slept, line, rule, ">=", clear, en)
    prev = r["sleep_hours_prev"]
    en = (
        f"{name}: under {under} h of sleep two nights in a row (last night {_num_en(slept, 'h')}, the night before "
        f"{_num_en(prev, 'h')}). With the night before as it was, this flag would have cleared with last night's "
        f"sleep at {_num_en(clear, 'h')} or more."
    )
    rule = f"recovery.sleep_hours < {under} and recovery.sleep_hours_prev < {under}"
    return _Rule("recovery.sleep_hours", slept, line, rule, ">=", clear, en, _days([(slept, line), (prev, line)], 0.01))


def _readiness_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    score, line = r["readiness"], t["readiness"]
    clear = at_least(line, 1, strict=False)
    en = f"{name}: Training Readiness {_num_en(score)} is under {_num_en(line)}. It would clear at {_num_en(clear)} or more."
    return _Rule("recovery.readiness", score, line, f"recovery.readiness < {_fmt_threshold(line)}", ">=", clear, en)


def _ratio_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    acwr = ld["acwr"]
    line = t["acwr_red"] if flag_id == "load_spike" else t["acwr_yellow"]
    clear = at_most(line, 0.01, strict=False)
    if flag_id == "load_spike":
        en = (
            f"{name}: ACWR {_num_en(acwr)} is above {_num_en(line)} (Garmin sent no ACWR status). It would clear at "
            f"{_num_en(clear)} or less; above {_num_en(t['acwr_yellow'])}, load_rising would fire instead."
        )
        rule = f"load.acwr > {_fmt_threshold(line)}, when load.acwr_status is null"
    else:
        en = f"{name}: ACWR {_num_en(acwr)} is above {_num_en(line)}. It would clear at {_num_en(clear)} or less."
        rule = f"load.acwr > {_fmt_threshold(line)}, when load_spike does not fire"
    return _Rule("load.acwr", acwr, line, rule, "<=", clear, en)


def _recovery_rule(
    flag_id: str, name: str, r: Mapping[str, Any], ld: Mapping[str, Any], t: Mapping[str, Any], trend: _Trend
) -> _Rule:
    hours, line = r["recovery_hours"], t["recovery_h"]
    clear = at_most(line, 0.1, strict=True)
    en = (
        f"{name}: {_num_en(hours, 'h')} of recovery time left is {_num_en(line, 'h')} or more, with a hard or long "
        f"workout still to do today. It would clear at {_num_en(clear, 'h')} or less, or with no hard or long workout "
        f"left today."
    )
    rule = f"recovery.recovery_hours >= {_fmt_threshold(line)}, with a hard or long workout still to do today"
    return _Rule("recovery.recovery_hours", hours, line, rule, "<=", clear, en)


def _status_entry(name: str, status: str) -> Dict[str, Any]:
    """load_spike from Garmin's ACWR status: a category, so no threshold, margin or smallest change."""
    spikes = " or ".join(ACWR_SPIKE_STATUSES)
    return {
        "id": "load_spike",
        "value": status,
        "threshold": None,
        "margin": None,
        "unit": None,
        "rule": f"load.acwr_status is {spikes}",
        "to_clear": None,
        "to_clear_none": NO_CLEAR_GARMIN_STATUS,
        "en": (
            f"{name}: Garmin's ACWR status is {status}. The rule reads Garmin's status, a category Garmin sets, not a "
            f"number, so there is no smallest change; it clears when the status is not {spikes}."
        ),
    }


_EXPLAINERS: Dict[str, Callable[..., _Rule]] = {
    "low_hrv": _hrv_rule,
    "hrv_low_trend": _trend_rule,
    "high_rhr": _rhr_rule,
    "short_sleep": _sleep_rule,
    "sleep_debt": _sleep_rule,
    "low_readiness": _readiness_rule,
    "load_spike": _ratio_rule,
    "load_rising": _ratio_rule,
    "recovery_incomplete": _recovery_rule,
}


def explain_rules(
    recovery: Mapping[str, Any],
    load: Mapping[str, Any],
    hrv_trend: Optional[Sequence[Optional[Tuple[int, int]]]],
    flags: Sequence[Mapping[str, Any]],
    thresholds: Mapping[str, Any] = THRESHOLDS,
) -> List[Dict[str, Any]]:
    """The explain pack (1.3.2, "explain"): one entry per fired flag, in FLAG_LEVELS order; [] with no flag.

    Each entry gives the value the rule compared, the threshold it was compared with (baselines applied), the
    margin past it (>= 0, in the input's unit), the exact comparison, the smallest change of one input that would
    clear the flag with the other values held (on the step the input is reported at, EXPLAIN_INPUTS), or
    to_clear_none when there is none, and a sentence. Rules in range get no entry: in_range already says they
    found nothing, and a margin there would read as "close to the limit". It reads what evaluate_rules read and
    decides nothing: flags, level and in_range come from evaluate_rules alone."""
    t, r, ld = thresholds, recovery, load
    fired_ids = {str(f.get("id")) for f in flags}
    out: List[Dict[str, Any]] = []
    for flag_id in FLAG_LEVELS:
        if flag_id not in fired_ids:
            continue
        name = flag_label(flag_id, dict(t)).split(":")[0]
        if flag_id == "load_spike" and ld.get("acwr_status") is not None:
            out.append(_status_entry(name, str(ld["acwr_status"])))
            continue
        out.append(_entry(flag_id, _EXPLAINERS[flag_id](flag_id, name, r, ld, t, hrv_trend)))
    return out


def recommend(level: str, flags: List[Dict[str, str]], today: Optional[List[Dict[str, Any]]]) -> str:
    """Recommendation code for the day (keep / ease / rest; never a decision).

    today=None means the calendar could not be read: the day is then treated
    as a hard one, the cautious reading, instead of "nothing planned". Only
    workouts not yet completed decide the hard-day column; when all of
    today's are completed the code is done_today.
    """
    if today is not None and not today:
        return "no_planned_workout"
    if today and all(w.get("completed") for w in today):
        return "done_today"
    if level == "incomplete":
        return "no_recovery_data"
    hard_day = today is None or _has_hard_or_long(_not_done(today))
    if level == "green":
        return "as_planned"
    if level == "yellow":
        if not hard_day:
            return "as_planned"
        yellows = sum(1 for f in flags if f.get("level") == "yellow")
        return "as_planned_may_stop" if yellows <= 1 else "zone2_or_shorten"
    return "short_zone2_or_rest" if hard_day else "shorten"


def recommendation_en(code: str, today: Optional[List[Dict[str, Any]]]) -> str:
    if code == "done_today" and len(today or []) > 1:
        return DONE_TODAY_PLURAL_EN
    return RECOMMENDATION_EN[code]


def pain_capped(code: str, level: str, today: Optional[List[Dict[str, Any]]], plan_hard_left: bool) -> str:
    """Rules v3 and v4, the pain cap: the recommendation when the athlete logged pain of 4 or more, or sharp pain,
    for a plan session of yesterday or today (plan_tracking.recent_pain) or, since v4, by date for yesterday or
    today (plan_tracking.recent_day_pain). The same table for both sources.

    Only when a hard or long session is still to do today, on Garmin's calendar as recommend() reads it (an
    unknown calendar counts as hard) or the plan's own session of today (plan_hard_left): a code that allows
    more than Zone 2 becomes zone2_or_shorten, or short_zone2_or_rest on a red day (the table's hard-day
    column for red). zone2_or_shorten and short_zone2_or_rest stay; with only easy sessions left the code stays.
    evaluate_rules and level_of are not touched: flags and level stay as in v1.
    """
    if code in PAIN_CAP_KEEPS:
        return code
    if not (today is None or _has_hard_or_long(_not_done(today)) or plan_hard_left):
        return code
    return "short_zone2_or_rest" if level == "red" else "zone2_or_shorten"


# --- assembling the status ----------------------------------------------------


def _path_value(status: Dict[str, Any], path: str) -> Any:
    return sc.dig(status, *path.split("."))


def daily_status_from(
    payloads: Dict[str, Any],
    *,
    day: dt.date,
    zone: ZoneInfo,
    now: dt.datetime,
    today: Optional[List[Dict[str, Any]]],
    tomorrow: Optional[List[Dict[str, Any]]],
    thresholds: Dict[str, Any] = THRESHOLDS,
    athlete: Optional[Dict[str, Any]] = None,
    athlete_needed: Tuple[str, ...] = (),
    key_mode: bool = False,
) -> Dict[str, Any]:
    """The daily status dict (no sources/debug/text) from raw payloads by source name.

    Sources: stats, sleep, sleep_prev, readiness, hrv, hrv_d1.., training_status,
    activities_prev, activities_today (None = not fetched). today/tomorrow are
    classified workouts with "completed" settled (None = calendar unknown).
    athlete is athlete_thresholds(); athlete_needed lists the thresholds a
    range target needed (a null one is listed in "missing"). key_mode leaves
    KEY_MODE_NULL out of "missing".
    """
    d0 = day.isoformat()
    sleep = extract_sleep(payloads.get("sleep"), d0, zone)
    hrv = extract_hrv(payloads.get("hrv"))
    stats = extract_stats(payloads.get("stats"))
    ready = extract_readiness(
        payloads.get("readiness"),
        d0,
        zone=zone,
        now=now,
        is_today=day == now.date(),
        device_id=primary_device_id(payloads.get("training_status")),
    )
    load = extract_load(payloads.get("training_status"))

    hrv_value = hrv["hrv"] if hrv["hrv"] is not None else sleep["overnight_hrv"]
    recovery = {
        "sleep_hours": sleep["sleep_hours"],
        "sleep_hhmm": sleep["sleep_hhmm"],
        "sleep_hours_prev": sleep_hours(payloads.get("sleep_prev"), (day - dt.timedelta(days=1)).isoformat()),
        "sleep_score": sleep["sleep_score"],
        "rem_min": sleep["rem_min"],
        "deep_min": sleep["deep_min"],
        "awake_min": sleep["awake_min"],
        "sleep_end_local": sleep["sleep_end_local"],
        "hrv": hrv_value,
        "hrv_7d": hrv["hrv_7d"],
        "hrv_delta": hrv_value - hrv["hrv_7d"] if hrv_value is not None and hrv["hrv_7d"] is not None else None,
        "hrv_status": hrv["hrv_status"],
        "hrv_range": hrv["hrv_range"],
        "rhr": stats["rhr"],
        "rhr_7d": stats["rhr_7d"],
        "rhr_delta": stats["rhr"] - stats["rhr_7d"]
        if stats["rhr"] is not None and stats["rhr_7d"] is not None
        else None,
        "readiness": ready["readiness"],
        "readiness_level": ready["readiness_level"],
        "readiness_at": ready["readiness_at"],
        "readiness_context": ready["readiness_context"],
        "readiness_latest": ready["readiness_latest"],
        "recovery_hours": ready["recovery_hours"],
        "recovery_hours_at": ready["recovery_hours_at"],
        "body_battery": stats["body_battery"],
        "body_battery_wake": stats["body_battery_wake"],
        "stress_avg": stats["stress_avg"],
        "spo2_avg": sleep["spo2_avg"],
        "spo2_min": sleep["spo2_min"],
        "resp_sleep_avg": sleep["resp_sleep_avg"],
    }
    load_out = dict(load)
    load_out["readiness_acute_load"] = ready["acute_load"]
    load_out["yesterday"] = extract_sessions(payloads.get("activities_prev"))

    days = int(thresholds["hrv_trend_days"])
    trend = [hrv_trend_point(payloads.get("hrv"))]
    trend += [hrv_trend_point(payloads.get(f"hrv_d{i}")) for i in range(1, days)]
    in_range: List[str] = []
    flags, rule_missing = evaluate_rules(recovery, load_out, today, trend, thresholds, in_range)
    in_range.sort(key=list(FLAG_LEVELS).index)
    level, level_reason = level_and_reason(flags, recovery)
    code = recommend(level, flags, today)
    explain = explain_rules(recovery, load_out, trend, flags, thresholds)

    status: Dict[str, Any] = {
        "kind": "daily_status",
        "rules_version": RULES_VERSION,
        "date": d0,
        "weekday_en": sc.en_weekday(day),
        "generated_at": now.replace(microsecond=0).isoformat(),
        "tz": zone.key,
        "level": level,
        "level_en": LEVEL_EN[level],
        # 1.3.0: which branch of the level rule decided, and the flags it counted; never read by the rules.
        "level_reason": level_reason,
        "recommendation": code,
        "recommendation_en": recommendation_en(code, today),
        "recovery": recovery,
        "load": load_out,
        "today": today,
        # Finished activities of the date (any sport, planned or not); never read by the rules.
        "today_done": extract_sessions(payloads.get("activities_today"), start=True),
        "tomorrow": tomorrow,
        "flags": flags,
        # 1.2.4: the rules that had every input and fired no flag (evaluate_rules); never read by the rules.
        "in_range": in_range,
        # 1.3.2: each fired flag's value, threshold, margin and smallest change to clear it (explain_rules), [] with no
        # flag; never read by the rules.
        "explain": explain,
        "missing": [],
        "thresholds": copy.deepcopy(thresholds),
        "thresholds_athlete": athlete_out(athlete),
        "thresholds_read": thresholds_read(athlete_needed, athlete),
    }
    missing = [p for p in TEXT_FIELDS if _path_value(status, p) is None]
    missing += [p for p in rule_missing if p not in missing]
    for key, workouts in (("today", today), ("tomorrow", tomorrow)):
        for i, w in enumerate(workouts or []):
            if w.get("structured") is None:
                missing.append(f"{key}[{i}].structured")
    for key, field in ATHLETE_FIELDS:
        if key in athlete_needed and (athlete or {}).get(key) is None:
            missing.append(f"thresholds_athlete.{field}")
    missing += [p for p in missing_paths(status, key_mode=key_mode) if p not in missing]
    status["missing"] = missing
    return status


def _null_paths(value: Any, path: str) -> Iterator[str]:
    """Paths of the null fields under value (dicts are walked; lists and their items are not)."""
    if value is None:
        yield path
    elif isinstance(value, dict):
        for key, sub in value.items():
            yield from _null_paths(sub, f"{path}.{key}")


def missing_paths(status: Dict[str, Any], *, key_mode: bool = False) -> List[str]:
    """Every null field of the MISSING_SECTIONS, in answer order, less the ones null by design.

    Left out: NULL_BY_DESIGN; KEY_MODE_NULL in key mode; a COMPANION_FIELDS
    timestamp whose value is null too (the value itself is listed).
    """
    skip = NULL_BY_DESIGN | (KEY_MODE_NULL if key_mode else frozenset())
    out = []
    for section in MISSING_SECTIONS:
        for path in _null_paths(status.get(section), section):
            companion = COMPANION_FIELDS.get(path)
            if path in skip or (companion is not None and _path_value(status, companion) is None):
                continue
            out.append(path)
    return out


# --- debug payloads (include_sources) -----------------------------------------

_SLIM_SLEEP = {
    "dailySleepDTO": {
        "calendarDate": None,
        "sleepTimeSeconds": None,
        "deepSleepSeconds": None,
        "remSleepSeconds": None,
        "awakeSleepSeconds": None,
        "sleepEndTimestampLocal": None,
        "sleepEndTimestampGMT": None,
        "averageRespirationValue": None,
        "sleepScores": {"overall": {"value": None}},
    },
    "avgOvernightHrv": None,
    "wellnessSpO2SleepSummaryDTO": {"averageSpo2": None, "lowestSpo2": None},
}
_SLIM_HRV = {
    "hrvSummary": {
        "calendarDate": None,
        "lastNightAvg": None,
        "weeklyAvg": None,
        "status": None,
        "baseline": {"lowUpper": None, "balancedLow": None, "balancedUpper": None},
    }
}
_SLIM_ACTIVITIES = [
    {
        "activityType": {"typeKey": None},
        "startTimeLocal": None,
        "duration": None,
        "distance": None,
        "averageHR": None,
        "maxHR": None,
        "activityTrainingLoad": None,
        "aerobicTrainingEffect": None,
        "anaerobicTrainingEffect": None,
    }
]
_SLIM_SPECS: Dict[str, Any] = {
    "stats": {
        "calendarDate": None,
        "restingHeartRate": None,
        "lastSevenDaysAvgRestingHeartRate": None,
        "bodyBatteryMostRecentValue": None,
        "bodyBatteryAtWakeTime": None,
        "averageStressLevel": None,
    },
    "sleep": _SLIM_SLEEP,
    "sleep_prev": _SLIM_SLEEP,
    "readiness": [
        {
            "calendarDate": None,
            "timestamp": None,
            "timestampLocal": None,
            "inputContext": None,
            "score": None,
            "level": None,
            "sleepScore": None,
            "recoveryTime": None,
            "recoveryTimeChangePhrase": None,
            "acuteLoad": None,
        }
    ],
    "hrv": _SLIM_HRV,
    "schedule": {
        "data": {
            "workoutScheduleSummariesScalar": [
                {
                    "scheduleDate": None,
                    "workoutType": None,
                    "estimatedDurationInSecs": None,
                    "estimatedDistanceInMeters": None,
                    "isRestDay": None,
                }
            ]
        }
    },
    "activities_prev": _SLIM_ACTIVITIES,
    "activities_today": _SLIM_ACTIVITIES,
    # Body weight and power-to-weight are left out on purpose.
    "lactate_threshold": {
        "speed_and_heart_rate": {"calendarDate": None, "speed": None, "heartRate": None, "heartRateCycling": None},
        "power": {"calendarDate": None, "functionalThresholdPower": None, "sport": None, "isStale": None},
    },
    "cycling_ftp": {
        "calendarDate": None,
        "functionalThresholdPower": None,
        "sport": None,
        "isStale": None,
        "biometricSourceType": None,
    },
}
_SLIM_DEVICE = {
    "calendarDate": None,
    "primaryTrainingDevice": None,
    "trainingStatusFeedbackPhrase": None,
    "acuteTrainingLoadDTO": {
        "dailyTrainingLoadAcute": None,
        "dailyTrainingLoadChronic": None,
        "dailyAcuteChronicWorkloadRatio": None,
        "acwrStatus": None,
        "acwrPercent": None,
    },
}
# Curated workout keys that name or identify rather than describe the workout.
_WORKOUT_DROP_KEYS = frozenset({"id", "uuid", "name", "description", "created_date", "updated_date", "provider"})


def _slim(obj: Any, spec: Any) -> Any:
    """Keep only the spec's keys (a whitelist, so no identifier slips through)."""
    if spec is None:
        return None if isinstance(obj, (dict, list)) else obj
    if isinstance(spec, list):
        if isinstance(obj, dict):
            obj = [obj]
        return [_slim(x, spec[0]) for x in obj[:20]] if isinstance(obj, list) else None
    if not isinstance(obj, dict):
        return None
    return {k: _slim(obj[k], sub) for k, sub in spec.items() if k in obj}


def _drop_keys(obj: Any, drop: FrozenSet[str]) -> Any:
    if isinstance(obj, dict):
        return {k: _drop_keys(v, drop) for k, v in obj.items() if k not in drop}
    if isinstance(obj, list):
        return [_drop_keys(x, drop) for x in obj]
    return obj


def safe_key_paths(raw: Any) -> List[str]:
    """status_common.key_paths with id-like keys masked.

    Garmin keys some maps by device id (latestTrainingStatusData.<id>), so a
    key path can carry an identifier.
    """
    out: List[str] = []
    for path in sc.key_paths(raw):
        parts = []
        for seg in path.split("."):
            core = seg.rstrip("[]")
            parts.append("<id>" + seg[len(core) :] if _ID_SEGMENT_RE.match(core) else seg)
        masked = ".".join(parts)
        if masked not in out:
            out.append(masked)
    return out


def _debug_entry(name: str, raw: Any, curated: Any = None) -> Dict[str, Any]:
    if name.startswith("workout_"):
        slim = _drop_keys(curated, _WORKOUT_DROP_KEYS) if isinstance(curated, dict) else None
    elif name == "training_status":
        latest = sc.dig(raw, "mostRecentTrainingStatus", "latestTrainingStatusData")
        devices = [v for v in latest.values() if isinstance(v, dict) and v] if isinstance(latest, dict) else []
        slim = {"devices": len(devices), "selected": _slim(pick_training_device(latest), _SLIM_DEVICE)}
    else:
        spec = _SLIM_SPECS.get(name) or (_SLIM_HRV if name.startswith("hrv") else None)
        if isinstance(spec, dict) and isinstance(raw, list):
            spec = [spec]  # get_cycling_ftp may answer with a list of records
        slim = _slim(raw, spec) if spec is not None else None
    return {"slim": slim, "keys": safe_key_paths(raw)}


# --- Garmin calls (the adapter) -----------------------------------------------


def _day_activities_call(client: Any) -> Callable[[str], Any]:
    """The activity search of one local day, page by page: a full page of ACTIVITY_PAGE asks for the next
    one, up to ACTIVITY_PAGES pages, so a busy day is never cut silently at the first page. One source,
    one worker thread: the pages share its timeout."""
    search = sc.activities_call(client)

    def invoke(day: str) -> Any:
        out: List[Any] = []
        for page in range(ACTIVITY_PAGES):
            raw = search(
                params={
                    "startDate": day,
                    "endDate": day,
                    "start": str(page * ACTIVITY_PAGE),
                    "limit": str(ACTIVITY_PAGE),
                }
            )
            if not isinstance(raw, list):
                return raw if page == 0 else out  # not a list (an empty 204 answer is {}): nothing more
            out.extend(raw)
            if len(raw) < ACTIVITY_PAGE:
                break
        return out

    invoke.__name__ = "connectapi"
    return invoke


def _workout_call(client: Any, entry: Dict[str, Any]) -> Optional[sc.Call]:
    # A positive int or ASCII digits only: str.isdigit() also takes "²", which int() refuses.
    workout_id = sc.path_int_id(entry.get("workoutId"))
    if workout_id is not None:
        return sc.call(sc.client_method(client, "get_workout_by_id"), workout_id)
    # Strict shape, not stripped: the uuid goes into the URL path, so anything but a canonical UUID
    # counts as no uuid (no call; the entry keeps its calendar fields only).
    uuid = sc.path_uuid(entry.get("workoutUuid"))
    if uuid:
        # Garmin Coach workouts have only a uuid; upstream's get_workout_by_id
        # reads them from this endpoint.
        return sc.call(sc.client_method(client, "connectapi"), f"workout-service/fbt-adaptive/{uuid}")
    return None


def _zone(name: Optional[str]) -> ZoneInfo:
    # sc.zone raises BadArgument with a one-line fix for an unset REPORT_TZ or
    # an unknown zone; get_daily_status returns it as "Error: ..." text.
    return sc.zone(name)


def _report_day(date: Any, zone: ZoneInfo, now: dt.datetime) -> dt.date:
    if date is None or not str(date).strip():
        return now.date()
    return sc.parse_date(str(date), zone)


# Key mode (GARMIN_AUTH=key): the sources Garmin's Personal API does not serve. They are never called; each
# source reads "skipped: not available with a Garmin Personal API key" (status_common.fetch_all(skip=)).
# Without the calendar, today and tomorrow are None, so no workout or threshold call follows and recommend()
# takes its cautious path.
KEY_MODE_SKIPS_PROBE = frozenset({"readiness"})
KEY_MODE_SKIPS_FULL = frozenset({"readiness", "training_status", "schedule"})


# A report's (status, raws): raws maps each source that answered to (its payload, its curated workout or None).
_Report = Tuple[Dict[str, Any], Dict[str, Tuple[Any, Optional[Dict[str, Any]]]]]


async def _probe(client: Any, day: dt.date, zone: ZoneInfo, now: dt.datetime, key_mode: bool = False) -> _Report:
    d0 = day.isoformat()
    calls = {
        "sleep": sc.call(sc.client_method(client, "get_sleep_data"), d0),
        "readiness": sc.call(sc.client_method(client, "get_training_readiness"), d0),
    }
    skip = KEY_MODE_SKIPS_PROBE if key_mode else frozenset()
    results = await sc.fetch_all(calls, first="sleep", timeout_s=CALL_TIMEOUT_S, deadline_s=DEADLINE_S, skip=skip)
    failed = sc.systemic_failure(results, "sleep")
    if failed:
        raise sc.SystemicFailure(failed)
    dto = night(sc.data_of(results.get("sleep")), d0)
    status: Dict[str, Any] = {
        "kind": "daily_probe",
        "date": d0,
        "generated_at": now.replace(microsecond=0).isoformat(),
        "tz": zone.key,
        "sleep_synced": dto is not None,
        "sleep_end_local": sleep_end_local(dto, zone),
        # The same row choice as the full status: a pre-sleep realtime row
        # alone is not this morning's readiness.
        # null in key mode: Garmin's Personal API has no readiness, so "not ready" would be wrong.
        "readiness_ready": None
        if key_mode
        else (morning_snapshot(readiness_snapshots(sc.data_of(results.get("readiness")), d0)) is not None),
        "sources": sc.source_meta(results, calls),
    }
    raws: Dict[str, Tuple[Any, Optional[Dict[str, Any]]]] = {
        name: (sc.data_of(res), None) for name, res in results.items() if res.get("ok")
    }
    return status, raws


async def _full(
    client: Any, day: dt.date, zone: ZoneInfo, now: dt.datetime, started: float, key_mode: bool = False
) -> _Report:
    d0 = day.isoformat()
    d_prev = (day - dt.timedelta(days=1)).isoformat()
    d_next = (day + dt.timedelta(days=1)).isoformat()
    calls: Dict[str, sc.Call] = {
        "stats": sc.call(sc.client_method(client, "get_stats"), d0),
        "sleep": sc.call(sc.client_method(client, "get_sleep_data"), d0),
        # Sleep is filed under the wake date: the night before is D-1's.
        "sleep_prev": sc.call(sc.client_method(client, "get_sleep_data"), d_prev),
        "readiness": sc.call(sc.client_method(client, "get_training_readiness"), d0),
        "hrv": sc.call(sc.client_method(client, "get_hrv_data"), d0),
    }
    for i in range(1, int(THRESHOLDS["hrv_trend_days"])):
        calls[f"hrv_d{i}"] = sc.call(sc.client_method(client, "get_hrv_data"), (day - dt.timedelta(days=i)).isoformat())
    calls["training_status"] = sc.call(sc.client_method(client, "get_training_status"), d0)
    calls["schedule"] = sc.call(sc.client_method(client, "query_garmin_graphql"), schedule_query(d0, d_next))
    calls["activities_prev"] = sc.call(_day_activities_call(client), d_prev)
    # Today's finished activities mark planned workouts as done.
    calls["activities_today"] = sc.call(_day_activities_call(client), d0)

    skip = KEY_MODE_SKIPS_FULL if key_mode else frozenset()
    results = await sc.fetch_all(calls, first="stats", timeout_s=CALL_TIMEOUT_S, deadline_s=DEADLINE_S, skip=skip)
    failed = sc.systemic_failure(results, "stats")
    if failed:
        raise sc.SystemicFailure(failed)
    payloads = {name: sc.data_of(res) for name, res in results.items()}

    entries = schedule_entries(payloads.get("schedule"))
    if entries is None and results.get("schedule", {}).get("ok"):
        # GraphQL errors arrive as HTTP 200 with "data": null: a failed source with the Garmin unavailable phrase
        # and one log line, like any other failed call.
        results["schedule"] = sc.unusable_answer(results["schedule"], "schedule", "GraphQL answer without data")
    planned: Dict[str, Optional[List[Dict[str, Any]]]] = {
        d0: None if entries is None else [e for e in entries if e.get("scheduleDate") == d0],
        d_next: None if entries is None else [e for e in entries if e.get("scheduleDate") == d_next],
    }

    # Second round: step structure of the planned workouts, within what is
    # left of the report deadline.
    curate = _upstream("workouts", "_curate_workout_details")
    detail_calls: Dict[str, sc.Call] = {}
    source_of: Dict[int, str] = {}  # id(entry) -> source name
    by_key: Dict[Any, str] = {}  # same workout twice -> one call
    for label, d in (("today", d0), ("tomorrow", d_next)):
        for i, entry in enumerate(planned[d] or [], 1):
            key = entry.get("workoutId") or entry.get("workoutUuid")
            if key is not None and key in by_key:
                source_of[id(entry)] = by_key[key]
                continue
            if curate is None or len(detail_calls) >= MAX_WORKOUT_DETAILS:
                continue
            spec = _workout_call(client, entry)
            if spec is None:
                continue
            name = f"workout_{label}_{i}"
            detail_calls[name] = spec
            source_of[id(entry)] = by_key[key] = name
    details: Dict[str, Dict[str, Any]] = {}
    if detail_calls:
        remaining = DEADLINE_S - (time.monotonic() - started)
        details = await sc.fetch_all(detail_calls, timeout_s=CALL_TIMEOUT_S, deadline_s=max(0.0, remaining))

    curated_by_source: Dict[str, Optional[Dict[str, Any]]] = {}
    for name, res in details.items():
        raw = sc.data_of(res)
        curated = None
        if isinstance(raw, dict) and raw:
            try:
                curated = cast(Callable[..., Any], curate)(raw)  # details are fetched only when curate is set
            except Exception:  # noqa: BLE001 - an unreadable workout is "details unavailable"
                curated = None
        curated_by_source[name] = curated

    def curated_of(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        source = source_of.get(id(entry))
        return curated_by_source.get(source) if source else None

    # The athlete's thresholds, only when a range target of today's or
    # tomorrow's workouts needs them (known once the steps are read), within
    # what is left of the report deadline.
    needed = thresholds_needed(
        [
            (workout_sport(e, curated_of(e)), curated_of(e))
            for d in (d0, d_next)
            for e in planned[d] or []
            if curated_of(e) is not None
        ]
    )
    threshold_calls: Dict[str, sc.Call] = {}
    if "lt_speed_mps" in needed or "lt_hr" in needed:
        threshold_calls["lactate_threshold"] = sc.call(sc.client_method(client, "get_lactate_threshold"))
    if "ftp_w" in needed:
        threshold_calls["cycling_ftp"] = sc.call(sc.client_method(client, "get_cycling_ftp"))
    fetched: Dict[str, Dict[str, Any]] = {}
    if threshold_calls:
        remaining = DEADLINE_S - (time.monotonic() - started)
        fetched = await sc.fetch_all(threshold_calls, timeout_s=CALL_TIMEOUT_S, deadline_s=max(0.0, remaining))
    athlete = athlete_thresholds(sc.data_of(fetched.get("lactate_threshold")), sc.data_of(fetched.get("cycling_ftp")))

    def classified(d: str) -> Optional[List[Dict[str, Any]]]:
        entries = planned[d]
        if entries is None:
            return None
        out = []
        for entry in entries:
            source = source_of.get(id(entry))
            if source is None:
                reason = "workout details not fetched"
            elif not details.get(source, {}).get("ok"):
                reason = "workout details unavailable"
            else:
                reason = "workout details unreadable"
            out.append(classify_workout(entry, curated_of(entry), athlete=athlete, unavailable=reason))
        # Tomorrow's activities are not fetched: only Garmin's own links count there.
        activities = completion_activities(payloads.get("activities_today"), zone, day) if d == d0 else []
        mark_completed(out, entries, activities)
        return out

    status = daily_status_from(
        payloads,
        day=day,
        zone=zone,
        now=now,
        today=classified(d0),
        tomorrow=classified(d_next),
        athlete=athlete,
        athlete_needed=tuple(needed),
        key_mode=key_mode,
    )
    await finish_status(status, day, zone, payloads, entries, planned[d0], now, key_mode)
    status["sources"] = {
        **sc.source_meta(results, calls),
        **sc.source_meta(details, detail_calls),
        **sc.source_meta(fetched, threshold_calls),
    }
    raws: Dict[str, Tuple[Any, Optional[Dict[str, Any]]]] = {
        name: (sc.data_of(res), None) for name, res in results.items() if res.get("ok")
    }
    raws.update(
        {name: (sc.data_of(res), curated_by_source.get(name)) for name, res in details.items() if res.get("ok")}
    )
    raws.update({name: (sc.data_of(res), None) for name, res in fetched.items() if res.get("ok")})
    return status, raws


async def build_daily_status(
    client: Any,
    date: str = "",
    *,
    tz: Optional[str] = None,
    include_sources: bool = False,
    probe: bool = False,
    text_format: str = "",
    now: Optional[dt.datetime] = None,
    key_mode: bool = False,
) -> Dict[str, Any]:
    """The daily status of `date` (default: today in tz, else in REPORT_TZ, which is required).

    client is upstream's Garmin proxy (or a fake): only its methods are
    called, in worker threads, under a per-call timeout and one deadline.
    A failed Garmin call does not raise: its fields are null, listed in
    "missing", and the source has ok=false with a fixed phrase. Raises
    BadArgument (a ValueError) only for bad arguments (a malformed date, an
    unknown text_format or time zone) and for an unset REPORT_TZ when tz is
    not given, and raises SystemicFailure when the first call fails
    systemically (login, rate limit, network, stall; no other call was made).

    key_mode (GARMIN_AUTH=key): the KEY_MODE_SKIPS_* sources are never called
    and the answer carries "key_mode_note" (status_common.KEY_MODE_NOTE), also
    as the last line of the markdown text. Argument checks do not change.
    """
    zone = _zone(tz)
    now = sc.local_now(zone, now)
    day = _report_day(date, zone, now)
    fmt = sc.text_format(text_format)
    started = time.monotonic()
    if probe:
        status, raws = await _probe(client, day, zone, now, key_mode)
    else:
        status, raws = await _full(client, day, zone, now, started, key_mode)
    if key_mode:
        status["key_mode_note"] = sc.KEY_MODE_NOTE
    if include_sources:
        # Key paths and slims hold Garmin strings (curated workout steps, payload key names); our answers skip
        # the tool-call wrapper's cleaning, so the subtree is cleaned here.
        debug = {name: _debug_entry(name, raw, curated) for name, (raw, curated) in raws.items()}
        status["debug"] = th.clean_json(debug)[0]
    if fmt:
        status["text"] = render_text(status, fmt)
    return status


# --- training plan (PLAN_TRACKING=on) ------------------------------------------
#
# With the plan switch on, plan_tracking.configured_store() gives the plan store; the report then refreshes the
# plan's links from the day's activities and calendar and adds today's plan session ("plan") and, on each of
# today's calendar workouts that is the plan's own, today[i].plan. Best effort: a missing module, the switch
# off, no profile id, a database error or a lookup slower than PLAN_TIMEOUT_S leave the report as it is
# without the plan (switch off: byte for byte the answer without plans). The plan feeds no flag and not the
# level. It changes the recommendation in two cases: since RULES_VERSION 2 (1.2.0 app test 9a) the day's plan
# sessions not on the calendar count as planned workouts (plan_planned, recommendation_plan); since
# RULES_VERSION 3 (1.2.1) the pain cap: when the athlete logged pain of 4 or more, or sharp pain, with
# log_feedback for a plan session of yesterday or today (plan_tracking.recent_pain), the recommendation is
# capped (pain_capped) and the answer says why in "pain_cap". Since RULES_VERSION 4 (1.2.5) the cap also reads
# the pain logged by date for yesterday or today (log_feedback's date form, plan_tracking.recent_day_pain), with
# or without an active plan; of a plan session's and a date's record the stronger sets the one cap
# (stronger_pain). Without that feedback, and whenever the plan section is left out (the switch off, no account
# id, a lookup slower than PLAN_TIMEOUT_S), the pain cap leaves the recommendation as it is. Since RULES_VERSION 5
# (1.3.0) add_plan hands its pain and the plan's hard session back, and one cap stage (apply_caps, in
# finish_status) applies them with the morning check-in's caps, in both modes.

_T = TypeVar("_T")
_TODAY_PLAN_KEYS = (
    "workout_key",
    "date",
    "role",
    "sport",
    "planned_km",
    "planned_min",
    "link_status",
    "feedback_due",
    "feedback_for",
)
# v4: each session of `plans` (a day with more than one session: a swim and a run, a brick's ride and run).
_PLAN_SESSION_KEYS = ("workout_key", "role", "sport", "planned_km", "planned_min", "link_status")
# pain_cap: the session whose feedback set the cap and that feedback (plan_tracking.recent_pain); rules v4: for a
# record by date (plan_tracking.recent_day_pain) workout_key, role and sport are None. "source" comes first.
_PAIN_KEYS = ("workout_key", "date", "role", "sport", "pain", "pain_location", "sharp")
# plan_context (1.2.4): the week of the plan, its phase and kind (plan_tracking.plan_context).
_CONTEXT_KEYS = ("week", "weeks", "phase", "week_kind")
# Pain at or above this, or sharp pain (plan_tracking.PAIN_CAP; log_feedback's progression_hold, review rule A6).
PAIN_CAP_THRESHOLD = 4


def plan_tracking_store() -> Tuple[Any, Any]:
    """(plan_tracking module, its configured store), or (None, None) when the module is missing, the switch is
    off or anything fails. No database access."""
    try:
        module = importlib.import_module("plan_tracking")
        store = module.configured_store()
    except Exception as exc:  # noqa: BLE001 - no plan section, never a failed report
        if not isinstance(exc, ImportError):  # configured_store() never raises: anything here is a bug
            sc.log_soft_failure(log, "plans: the plan store is not available", exc)
        return None, None
    return (module, store) if store is not None else (None, None)


def profile_id(payloads: Mapping[str, Any]) -> Optional[str]:
    """The Garmin profile id from the day's answers (the account fingerprint of the plans and the history only;
    never in the answer, never stored). history_extract.profile_id is this function."""
    for value in (
        sc.dig(payloads.get("stats"), "userProfileId"),
        sc.dig(payloads.get("sleep"), "dailySleepDTO", "userProfilePK"),
        sc.dig(payloads.get("hrv"), "userProfilePk"),
    ):
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, str)) and str(value).strip():
            return str(value).strip()
    return None


# plan_call's log lines (fixed texts) by lookup: when it raised, when it was slower than its limit.
_LOOKUP_LOGS = {
    "plan": (
        "plans: the plan lookup failed",
        "plans: the plan lookup took longer than %ss; the report has no plan section",
    ),
    "checkin": (
        "checkin: the check-in lookup failed",
        "checkin: the check-in lookup took longer than %ss; the report has no check-in",
    ),
    "shadow": (
        "rules v6 shadow: the earlier check-ins lookup failed",
        "rules v6 shadow: the earlier check-ins lookup took longer than %ss; no shadow for this report",
    ),
}


async def plan_call(
    work: Callable[[], _T], timeout_s: float, what: str = "plan", expected: Tuple[type, ...] = ()
) -> Optional[_T]:
    """work() in a daemon thread, awaited at most timeout_s: its result, or None when it raised or was slower.

    A daemon thread, not the loop's executor: a stuck database call must hold up neither the answer nor the
    process shutdown. what ("plan", "checkin" or "shadow") picks the log lines and names the thread; an
    `expected` failure (the check-in store did not answer) is a warning, anything else an error
    (sc.log_soft_failure)."""
    failed, slow = _LOOKUP_LOGS[what]
    loop = asyncio.get_running_loop()
    done: "asyncio.Future[Optional[_T]]" = loop.create_future()

    def settle(value: Optional[_T]) -> None:
        if not done.done():
            done.set_result(value)

    def run() -> None:
        value: Optional[_T] = None
        try:
            value = work()
        except Exception as exc:  # noqa: BLE001 - no plan section, never a failed report
            # plan_tracking's readers answer around a database failure themselves: what reaches here is a bug
            sc.log_soft_failure(log, failed, exc, expected)
        try:
            loop.call_soon_threadsafe(settle, value)
        except RuntimeError:  # the loop has closed: nobody waits any more
            pass

    threading.Thread(target=run, name=f"{what}-status", daemon=True).start()
    try:
        return await asyncio.wait_for(done, timeout=max(0.0, timeout_s))
    except asyncio.TimeoutError:
        log.warning(slow, timeout_s)
        return None


def dict_items(value: Any) -> List[Dict[str, Any]]:
    """The dict items of a Garmin list answer (anything else: none)."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def today_plan_out(value: Any) -> Optional[Dict[str, Any]]:
    """plan_tracking.today_plan()'s answer with its documented keys only (None stays None)."""
    if not isinstance(value, dict):
        return None
    out = {key: value.get(key) for key in _TODAY_PLAN_KEYS}
    out["feedback_due"] = bool(out["feedback_due"])
    plans = [{key: p.get(key) for key in _PLAN_SESSION_KEYS} for p in value.get("plans") or [] if isinstance(p, dict)]
    if len(plans) > 1:  # v4: only on a day with more than one session (a run plan's answer is as before)
        out["plans"] = plans
    if isinstance(value.get("block_ends"), str):  # 1.2.2: a fitness plan's block that ends within 7 days
        out["block_ends"] = value["block_ends"]
    return out


def plan_activities(payloads: Mapping[str, Any], day: dt.date, zone: dt.tzinfo) -> List[Dict[str, Any]]:
    """Yesterday's and today's activity-list items for plan tracking, each dated as the rest of the report
    dates it (status_common.activity_times with the day the list was asked for): an item with no
    startTimeLocal gets that day as its startTimeLocal (with the GMT time read in zone when it falls on that
    day, else the date only), so the plan refresh never files it under another day."""
    out = []
    for name, asked in (("activities_prev", day - dt.timedelta(days=1)), ("activities_today", day)):
        for a in dict_items(payloads.get(name)):
            listed, start = sc.activity_times(a, zone, asked)
            if sc.activity_times(a, zone)[0] != listed:
                a = dict(a)
                a["startTimeLocal"] = (
                    start.strftime("%Y-%m-%d %H:%M:%S")
                    if start is not None and start.date() == asked
                    else asked.isoformat()
                )
            out.append(a)
    return out


def pain_cap_out(value: Any) -> Optional[Dict[str, Any]]:
    """plan_tracking.recent_pain()'s answer with its documented keys only, source plan_session (anything but a
    dict: None)."""
    if not isinstance(value, dict):
        return None
    out: Dict[str, Any] = {"source": PAIN_FROM_PLAN, **{key: value.get(key) for key in _PAIN_KEYS}}
    out["sharp"] = bool(out["sharp"])
    out["hard_left"] = bool(value.get("hard_left"))
    return out


def day_pain_out(value: Any) -> Optional[Dict[str, Any]]:
    """Rules v4: plan_tracking.recent_day_pain()'s answer in pain_cap_out's form, source logged_by_date; a record
    by date names no session, so workout_key, role and sport are None (anything but a dict: None)."""
    if not isinstance(value, dict):
        return None
    out: Dict[str, Any] = {"source": PAIN_BY_DATE, **{key: None for key in _PAIN_KEYS}}
    out.update({key: value.get(key) for key in ("date", "pain", "pain_location")})
    out["sharp"] = bool(value.get("sharp"))
    out["hard_left"] = bool(value.get("hard_left"))
    return out


def stronger_pain(plan: Optional[Dict[str, Any]], by_date: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Rules v4: the one pain behind the cap when a plan session's feedback and a record by date both reach it:
    the higher pain, then sharp, then the later date (recent_pain's order); a tie keeps the plan session's. The
    cap is applied once, so two records never cap twice. Either alone is returned as it is."""
    return strongest_pain(plan, by_date)


def strongest_pain(*pains: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Rules v5: the one pain behind the cap among plan feedback, feedback by date and the check-in (pass them in
    that order): the higher pain, then sharp, then the later date; on a full tie the earlier argument wins (the
    plan session names the session). None when every one is None."""

    def strength(p: Dict[str, Any]) -> Tuple[float, bool, str]:
        pain = sc.num(p.get("pain"))
        return (pain if pain is not None else -1.0, bool(p.get("sharp")), str(p.get("date") or ""))

    best: Optional[Dict[str, Any]] = None
    for pain in pains:
        if pain is not None and (best is None or strength(pain) > strength(best)):
            best = pain
    return best


def _small_int(value: Any, low: int, high: int) -> Optional[int]:
    """An int in [low, high] (never a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= high else None


def checkin_out(value: Any) -> Optional[Dict[str, Any]]:
    """Rules v5: a stored check-in with its documented fields only (CHECKIN_KEYS), each null when not answered or
    not one of its values (anything but a dict: None). Enums and small integers only, so no text reaches the
    answer."""
    if not isinstance(value, Mapping):
        return None
    legs, symptoms, where = value.get("legs"), value.get("symptoms"), value.get("pain_location")
    sharp = value.get("sharp")
    return {
        "feel": _small_int(value.get("feel"), 1, 5),
        "legs": legs if isinstance(legs, str) and legs in CHECKIN_LEGS else None,
        "symptoms": symptoms if isinstance(symptoms, str) and symptoms in CHECKIN_SYMPTOMS else None,
        "pain": _small_int(value.get("pain"), 0, 10),
        "pain_location": where if isinstance(where, str) and _PAIN_LOCATION_RE.fullmatch(where) else None,
        "sharp": sharp if isinstance(sharp, bool) else None,
    }


def checkin_pain_out(checkin: Optional[Mapping[str, Any]], date: Any, hard_left: bool) -> Optional[Dict[str, Any]]:
    """Rules v5: the check-in's pain in pain_cap_out's form, source "checkin", when it reaches the cap (pain of 4
    or more, or sharp: true); it names no session and counts for the report's date only. Else None."""
    if not checkin:
        return None
    pain, sharp = checkin.get("pain"), checkin.get("sharp") is True
    if not ((isinstance(pain, int) and pain >= PAIN_CAP_THRESHOLD) or sharp):
        return None
    out: Dict[str, Any] = {"source": PAIN_FROM_CHECKIN, **{key: None for key in _PAIN_KEYS}}
    out.update({"date": date, "pain": pain, "pain_location": checkin.get("pain_location"), "sharp": sharp})
    out["hard_left"] = hard_left
    return out


def caps_for(
    code: str,
    level: str,
    today: Optional[List[Dict[str, Any]]],
    hard_left: bool,
    flagged: bool,
    checkin: Optional[Mapping[str, Any]],
    pain: Optional[Mapping[str, Any]],
) -> Tuple[str, List[Dict[str, Any]]]:
    """Daily status rules v5, the cap stage: (the capped code, the caps in precedence order).

    code is the table's (after rule v2); today the planned workouts it read; hard_left the plan's own hard or long
    session still to do today; flagged whether any flag fired; checkin a checkin_out() record; pain the one
    pain behind the cap (strongest_pain). In this order, each on the code the one before left, so a code only
    moves down (red flags in the chat stay a model rule, RED_FLAG_NOTE, ahead of all of them):
    1. symptoms chest_fever_aches: rest (every code, done_today and no_planned_workout too);
    2. pain: the pain table (pain_capped), "rest" kept;
    3. symptoms nose_throat only: the same table;
    4. feel 1 or 2 with a flag: as_planned, as_planned_may_stop and no_recovery_data become shorten.
    Each cap that applies is listed, with changed true when it moved the code. Flags and level are never read
    for anything else and never changed."""
    items: List[Dict[str, Any]] = []

    def step(cap: str, source: str, new: str, advice: str) -> None:
        nonlocal code
        items.append({"cap": cap, "source": source, "changed": new != code, "advice_en": advice})
        code = new

    symptoms = checkin.get("symptoms") if checkin else None
    if symptoms == SYMPTOMS_BELOW:
        step(CAP_REST, CAP_SOURCE_SYMPTOMS, "rest", CAP_ADVICE_REST_EN)
    if pain is not None:
        source = str(pain.get("source") or PAIN_FROM_PLAN)
        new = pain_capped(code, level, today, hard_left)
        step(CAP_NO_HARD, CAP_SOURCE_OF_PAIN.get(source, source), new, PAIN_CAP_ADVICE.get(source, PAIN_CAP_ADVICE_EN))
    if symptoms == SYMPTOMS_ABOVE:
        step(CAP_NO_HARD, CAP_SOURCE_SYMPTOMS, pain_capped(code, level, today, hard_left), CAP_ADVICE_NOSE_THROAT_EN)
    if checkin and checkin.get("feel") in FEEL_LOW and flagged:
        step(CAP_SHORTEN, CAP_SOURCE_FEEL, "shorten" if code in SHORTEN_CAP_FROM else code, CAP_ADVICE_FEEL_EN)
    return code, items


def _put_after(status: Dict[str, Any], anchor: str, fields: Mapping[str, Any]) -> None:
    """Set fields in status right after the key anchor (answer order), in place."""
    items = [(k, v) for k, v in status.items() if k not in fields]
    at = next((i + 1 for i, (k, _) in enumerate(items) if k == anchor), len(items))
    status.clear()
    status.update(items[:at] + list(fields.items()) + items[at:])


def apply_caps(
    status: Dict[str, Any],
    pain: Optional[Dict[str, Any]] = None,
    checkin: Any = None,
    planned: Optional[List[Dict[str, Any]]] = None,
    plan_hard_left: bool = False,
    swap_key: Optional[str] = None,
) -> None:
    """Daily status rules v5: the one cap stage of a full status, in place (caps_for).

    pain: plan feedback and feedback by date, merged (strongest_pain); checkin: the stored check-in of the
    report's date (its pain joins as the third source); planned: today's planned workouts as the
    recommendation read them (rule v2), else today; plan_hard_left: the plan's own hard or long session still to
    do today; swap_key: the workout_key of today's session the weekly review's A8 can ease (plan_swap_key, on
    today's report only). When a cap applies: "recommendation_uncapped" (the table's code) and "caps" after
    recommendation_en, "pain_cap" as in v4 (capped: whether the pain moved the code), and "plan_swap", a pointer
    to the weekly review's A8, when a rest or no-hard cap meets that session. Running it twice gives the same
    answer. Flags, level and in_range are never touched."""
    base = str(status["recommendation_uncapped"] if "caps" in status else status.get("recommendation"))
    for key in ("caps", "recommendation_uncapped", "plan_swap"):
        status.pop(key, None)
    today = planned if planned is not None else status.get("today")
    record = checkin_out(checkin)
    hard_left = plan_hard_left or bool(pain and pain.get("hard_left"))
    merged = strongest_pain(pain, checkin_pain_out(record, status.get("date"), hard_left))
    level = str(status.get("level"))
    code, items = caps_for(base, level, today, hard_left, bool(status.get("flags")), record, merged)
    if code != status.get("recommendation"):
        status["recommendation"] = code
        status["recommendation_en"] = recommendation_en(code, today)
    if not items:
        return
    _put_after(status, "recommendation_en", {"recommendation_uncapped": base, "caps": items})
    if merged is not None:
        source = str(merged.get("source") or PAIN_FROM_PLAN)
        moved = next(i["changed"] for i in items if i["source"] == CAP_SOURCE_OF_PAIN.get(source, source))
        status["pain_cap"] = {
            "source": source,
            **{key: merged[key] for key in _PAIN_KEYS},
            "threshold": PAIN_CAP_THRESHOLD,
            "capped": moved,
            "recommendation_uncapped": base,
            "advice_en": PAIN_CAP_ADVICE.get(source, PAIN_CAP_ADVICE_EN),
        }
    if swap_key and any(i["cap"] in PLAN_SWAP_CAPS for i in items):
        status["plan_swap"] = {"rule": "A8", "workout_key": swap_key, "next": "plan_review_week"}


def apply_pain_cap(
    status: Dict[str, Any], pain: Dict[str, Any], planned: Optional[List[Dict[str, Any]]] = None
) -> None:
    """Rules v3 and v4: cap the recommendation of a full daily status for the logged pain alone (pain_cap_out's or
    day_pain_out's form); since v5 apply_caps with that pain and no check-in."""
    apply_caps(status, pain, planned=planned)


def strongest_cap(status: Mapping[str, Any]) -> Optional[str]:
    """The strongest cap kind of a daily status (CAP_KINDS order: rest, no_hard, shorten), changed or not; None
    without caps. For the weekly review's A8 (a rest or no-hard cap day)."""
    kinds = {c.get("cap") for c in status.get("caps") or [] if isinstance(c, Mapping)}
    return next((kind for kind in CAP_KINDS if kind in kinds), None)


def plan_context_out(value: Any) -> Optional[Dict[str, Any]]:
    """plan_tracking.plan_context()'s answer with its documented keys only (anything but a dict: None)."""
    if not isinstance(value, dict):
        return None
    out = {key: value.get(key) for key in _CONTEXT_KEYS}
    out["races"] = [
        {k: r[k] for k in ("race", "date", "kind", "days_to") if k in r}
        for r in value.get("races") or []
        if isinstance(r, dict)
    ]
    for key in ("block_end", "days_to_block_end"):
        if key in value:  # a fitness plan only
            out[key] = value[key]
    pain = value.get("last_pain")
    out["last_pain"] = (
        {k: pain.get(k) for k in ("date", "workout_key", "pain", "sharp", "progression_hold")}
        if isinstance(pain, dict)
        else None
    )
    return out


def _daily_plan_lookup(
    module: Any,
    store: Any,
    day: dt.date,
    zone: ZoneInfo,
    payloads: Dict[str, Any],
    scheduled: Optional[List[Dict[str, Any]]],
    today_ids: List[int],
    today: dt.date,
) -> Optional[
    Tuple[
        Optional[Dict[str, Any]],
        Dict[int, Dict[str, Any]],
        List[Dict[str, Any]],
        Optional[Dict[str, Any]],
        Optional[Dict[str, Any]],
    ]
]:
    pid = profile_id(payloads)
    account = module.account_fp(store, pid) if pid is not None else None
    if not account:
        return None
    activities = plan_activities(payloads, day, zone)
    # One read of the plan for the whole lookup: refresh_links hands its state to the readers.
    state = module.refresh_links(store, account, day, activities, scheduled, tz=zone, today=today)
    session = today_plan_out(module.today_plan(store, account, day, state=state))
    ours: Dict[int, Dict[str, Any]] = {}
    if today_ids:
        found = module.ours_by_garmin_id(store, account, today_ids, state=state)
        for workout_id, row in found.items() if isinstance(found, dict) else []:
            if isinstance(row, dict) and isinstance(workout_id, int):
                ours[workout_id] = {"workout_key": row.get("workout_key"), "role": row.get("role")}
    reader = getattr(module, "day_sessions", None)
    sessions = reader(store, account, day, state=state) if reader is not None else []
    pain = pain_cap_out(module.recent_pain(store, account, day, state=state))
    by_date = getattr(module, "recent_day_pain", None)  # rules v4: with or without a plan (state None)
    if by_date is not None:
        pain = stronger_pain(pain, day_pain_out(by_date(store, account, day, state=state)))
    where = getattr(module, "plan_context", None)
    context = plan_context_out(where(store, account, day, state=state)) if where is not None else None
    return session, ours, [s for s in sessions or [] if isinstance(s, dict)], pain, context


def plan_planned(
    sessions: Sequence[Mapping[str, Any]],
    ours: Mapping[int, Mapping[str, Any]],
    today_ids: Sequence[Optional[int]],
    done: Sequence[str],
) -> List[Dict[str, Any]]:
    """Daily status rules v2 (1.2.0 app test 9a): the day's plan sessions not on the Garmin calendar (no calendar
    workout of today is theirs: plan writes off, or not committed yet), as planned workouts for the
    recommendation: {class, completed, plan}. class hard_or_long as the plan marks the session (its long and
    quality roles), else easy; completed once tracking linked it (done or partly done)."""
    on_calendar = {str(row.get("workout_key")) for row in ours.values()}
    ids = {i for i in today_ids if i is not None}
    out = []
    for s in sessions:
        if str(s.get("workout_key")) in on_calendar or s.get("garmin_workout_id") in ids:
            continue
        out.append(
            {
                "class": "hard_or_long" if s.get("hard_or_long") else "easy",
                "completed": s.get("link_status") in done,
                "plan": s.get("workout_key"),
            }
        )
    return out


class PlanFacts(NamedTuple):
    """What add_plan hands the cap stage (apply_caps): the logged pain (plan feedback and feedback by date,
    merged), today's planned workouts as the recommendation read them (None: the calendar's), whether the plan's
    own hard or long session is still to do today, and the workout_key of today's session the weekly review's A8
    can ease (the A8 pointer; None on another day's report)."""

    pain: Optional[Dict[str, Any]]
    planned: Optional[List[Dict[str, Any]]]
    hard_left: bool
    swap_key: Optional[str]


def plan_hard_key(
    sessions: Sequence[Mapping[str, Any]], first_roles: Collection[str], done: Collection[str]
) -> Optional[str]:
    """The workout_key of the plan's first quality session or long run of the day not yet done or partly done
    (hard_or_long as the plan marks it, or a role plan_tracking.FIRST_ROLES names), else None. The pain table's
    hard_left reads it."""
    for s in sessions:
        key = s.get("workout_key")
        hard = bool(s.get("hard_or_long")) or s.get("role") in first_roles
        if hard and key and s.get("link_status") not in done:
            return str(key)
    return None


# (sport, role) -> True when the weekly review's A8 can ease such a session today (plan_review.a8_swappable)
SwapCheck = Callable[[Optional[str], Optional[str]], bool]


def a8_swappable() -> Optional[SwapCheck]:
    """plan_review.a8_swappable, the one test the review's A8 uses too, or None when the module is missing."""
    try:
        return cast(SwapCheck, importlib.import_module("plan_review").a8_swappable)
    except ImportError:
        return None


def plan_swap_key(
    sessions: Sequence[Mapping[str, Any]], done: Collection[str], swappable: Optional[SwapCheck]
) -> Optional[str]:
    """The workout_key of the plan's first session of the day that A8 can ease (`swappable`: a run's quality
    session or long run, a ride's or a swim's quality session; never a race) and not yet done or partly done,
    else None. None without the test."""
    for s in sessions:
        key = s.get("workout_key")
        if swappable is None or not key or s.get("link_status") in done:
            continue
        if swappable(s.get("sport"), s.get("role")):
            return str(key)
    return None


async def add_plan(
    status: Dict[str, Any],
    day: dt.date,
    zone: ZoneInfo,
    payloads: Dict[str, Any],
    entries: Optional[List[Dict[str, Any]]],
    today_entries: Optional[List[Dict[str, Any]]],
    now: Optional[dt.datetime] = None,
) -> Optional[PlanFacts]:
    """Add "plan" and today[i].plan to a full daily status when the plan switch is on (see above); the pain and
    the plan's hard session go back to the cap stage (rules v5: apply_caps, run once in finish_status). None
    when there is no plan section."""
    module, store = plan_tracking_store()
    if store is None:
        return None
    ids = [sc.path_int_id(e.get("workoutId")) for e in today_entries or []]
    wanted = [i for i in ids if i is not None]
    today = sc.local_now(zone, now).date()
    found = await plan_call(
        lambda: _daily_plan_lookup(module, store, day, zone, payloads, entries, wanted, today), PLAN_TIMEOUT_S
    )
    if found is None:
        return None
    session, ours, sessions, pain, context = found
    status["plan"] = session
    if session is not None and context is not None:
        # 1.2.4: where today sits in the plan, and whether the pain cap applies today; never read by the rules
        status["plan_context"] = {**context, "pain_cap": pain is not None}
    for workout, workout_id in zip(status.get("today") or [], ids):
        if workout_id is not None and workout_id in ours:
            workout["plan"] = ours[workout_id]
    today_list = status.get("today")
    done = tuple(getattr(module, "DONE", ())) + tuple(getattr(module, "PARTIAL", ()))
    extra = plan_planned(sessions, ours, ids, done)
    planned: Optional[List[Dict[str, Any]]] = None
    if extra and today_list is not None:
        # rules v2 (9a): the plan's sessions not on the calendar are today's planned workouts too, so a plan
        # without plan writes gets the advice for its hard day (before: no_planned_workout on an empty calendar)
        planned = list(today_list) + extra
        code = recommend(str(status.get("level")), list(status.get("flags") or []), planned)
        status["recommendation"] = code
        status["recommendation_en"] = recommendation_en(code, planned)
        status["recommendation_plan"] = [str(x["plan"]) for x in extra]
    # rules v3 to v5: the caps read the same planned workouts as the recommendation (calendar + plan_planned)
    hard = plan_hard_key(sessions, frozenset(getattr(module, "FIRST_ROLES", ())), done)
    # the A8 pointer: only a session the review's A8 can ease, and only on today's report (A8 acts on today only)
    swap = plan_swap_key(sessions, done, a8_swappable()) if day == today else None
    return PlanFacts(pain, planned, hard is not None, swap)


# --- the morning check-in (CHECKIN=on) and the cap stage -------------------------------------------------------
#
# Rules v5 (1.3.0). ext/checkin.py (the check-in lane) stores the athlete's morning check-in. The adapter below is
# the only place that knows it: checkin_reader() imports it lazily and gives its reader while the switch is on;
# a missing module, the switch off or any failure there is "no check-in" (no "checkin" key, no check-in caps).
# The reader runs in a daemon thread under PLAN_TIMEOUT_S, beside the plan lookup; a failure or a timeout is one
# fixed log line and the report without the check-in.

# (account hint, report date) -> the stored record of that date or None. The hint is the Garmin profile id of
# the day's answers (None when they carry none, as in key mode): checkin.py binds the account itself.
CheckinReader = Callable[[Optional[str], dt.date], Any]


def checkin_reader() -> Optional[CheckinReader]:
    """checkin.checkin_for while the check-in switch is on (checkin.enabled()), else None. No database access."""
    try:
        module = importlib.import_module("checkin")
    except ImportError:
        return None
    try:
        reader = cast(CheckinReader, module.checkin_for)
        on = bool(module.enabled())
    except Exception as exc:  # noqa: BLE001 - no check-in, never a failed report
        sc.log_soft_failure(log, "checkin: the check-in reader is not available", exc)
        return None
    return reader if on else None


def checkin_expected() -> Tuple[type, ...]:
    """(checkin.CheckinUnavailable,): the reader's own failure (its store did not answer, or the account is
    refused), logged as a warning, not as a bug. () when the module or the class is missing."""
    try:
        found = getattr(importlib.import_module("checkin"), "CheckinUnavailable", None)
    except ImportError:
        return ()
    return (found,) if isinstance(found, type) and issubclass(found, Exception) else ()


def _read_checkin(reader: CheckinReader, account: Optional[str], day: dt.date) -> Tuple[Optional[Dict[str, Any]]]:
    """The reader's record for day as checkin_out() keeps it, in a 1-tuple (plan_call's None means it failed). A
    record that names another date is no record: a check-in caps its own date only."""
    value = reader(account, day)
    when = value.get("date", value.get("day")) if isinstance(value, Mapping) else None
    if when is not None and str(when) != day.isoformat():
        return (None,)
    return (checkin_out(value),)


async def checkin_lookup(day: dt.date, payloads: Mapping[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """(whether the answer shows "checkin", the record or None). (False, None) with the switch off, on a failure
    and on a timeout."""
    reader = checkin_reader()
    if reader is None:
        return False, None
    account = profile_id(payloads)
    found = await plan_call(
        lambda: _read_checkin(reader, account, day), PLAN_TIMEOUT_S, what="checkin", expected=checkin_expected()
    )
    return (False, None) if found is None else (True, found[0])


async def _no_plan() -> Optional[PlanFacts]:
    return None


# --- daily rules v6, in shadow (1.4.2) ---------------------------------------------------------------------------
#
# v6 carries a check-in's cap to the days after it (checkin.carried_caps). In this version it runs in shadow only
# (RULES_V6, checkin.rules_v6_mode): the check-ins of the 7 days before the report's date are read after the v5
# read (so the account is cached and no second Garmin call is made; at most SHADOW_TIMEOUT_S), and once the v5
# cap stage has made the answer, the code v6 would give is worked out and, when a cap is carried, one INFO line
# per report date per process says whether v6 would differ (log_shadow; the two codes and the cap kinds go at
# DEBUG only). The answer is never changed: no key, no level, no flag, no recommendation, and
# rules_version stays RULES_VERSION. Not in the answer at all, so Claude cannot pass a shadow verdict on as
# advice (the owner keeps v5 advice until after the A race; a recent_symptoms field waits for 1.5.0).
SHADOW_TIMEOUT_S = 1.0
# INFO: the report's date, same or differs, and how many days back the oldest carried check-in is. No code and no
# kind: a code with a kind (or the kind alone) tells the symptom class (review R1 F4).
SHADOW_LOG = "rules v6 shadow: report %s: %s; carried from %s"
# DEBUG only: the two recommendation codes and where each carried cap comes from.
SHADOW_LOG_DEBUG = "rules v6 shadow detail: report %s: v5 %s, v6 %s; carried %s"
# The report dates this process has logged the INFO line for (one line per date, so the lines count days, not
# calls); the oldest are dropped past SHADOW_DATES_MAX.
SHADOW_DATES_MAX = 400
_SHADOW_LOGGED: Dict[str, None] = {}
_SHADOW_LOCK = threading.Lock()


def _read_earlier(day: dt.date, account: Optional[str]) -> Tuple[Any]:
    """The check-ins of the CARRY_DAYS days before `day` (checkin.checkins_between), in a 1-tuple."""
    module = importlib.import_module("checkin")
    start = day - dt.timedelta(days=int(module.CARRY_DAYS))
    return (module.checkins_between(account, start, day - dt.timedelta(days=1)),)


async def shadow_earlier(day: dt.date, payloads: Mapping[str, Any]) -> Optional[List[Any]]:
    """The earlier check-ins rules v6 reads, or None: RULES_V6=off, the check-in off, a failure, a timeout, or
    a span the store cannot give whole (past the 90 days)."""
    try:
        module = importlib.import_module("checkin")
        mode = getattr(module, "rules_v6_mode", None)  # a check-in module before 1.4.2 has none: no shadow
        if mode is None or mode() != module.RULES_V6_SHADOW or not module.enabled():
            return None
    except Exception as exc:  # noqa: BLE001 - no shadow, never a failed report
        sc.log_soft_failure(log, "rules v6 shadow: not available", exc)
        return None
    account = profile_id(payloads)
    found = await plan_call(
        lambda: _read_earlier(day, account), SHADOW_TIMEOUT_S, what="shadow", expected=checkin_expected()
    )
    earlier = found[0] if found is not None else None
    return earlier if isinstance(earlier, list) else None


def shadow_v6(
    status: Mapping[str, Any],
    record: Optional[Mapping[str, Any]],
    earlier: Any,
    planned: Optional[List[Dict[str, Any]]] = None,
    plan_hard_left: bool = False,
    pain: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Daily rules v6 on a finished v5 status, without touching it: {"date", "v5", "v6", "carried"} when a cap is
    carried (checkin.carried_caps), else None. Each carried cap acts on the code the one before left, as in
    caps_for: rest makes the code rest, no_hard is the pain table (pain_capped) on the same planned workouts
    and hard session the v5 caps read. So v6 is never weaker than v5."""
    try:
        module = importlib.import_module("checkin")
        day = dt.date.fromisoformat(str(status.get("date")))
    except (ImportError, ValueError):
        return None
    carried = module.carried_caps(day, record, earlier)
    if not carried:
        return None
    v5 = str(status.get("recommendation"))
    today = planned if planned is not None else status.get("today")
    hard_left = plan_hard_left or bool(pain and pain.get("hard_left"))
    code, level = v5, str(status.get("level"))
    for item in carried:
        code = CAP_REST if item["cap"] == CAP_REST else pain_capped(code, level, today, hard_left)
    return {"date": day.isoformat(), "v5": v5, "v6": code, "carried": carried}


def _first_shadow_of(when: str) -> bool:
    """True the first time this process logs the shadow for report date `when`."""
    with _SHADOW_LOCK:
        if when in _SHADOW_LOGGED:
            return False
        _SHADOW_LOGGED[when] = None
        while len(_SHADOW_LOGGED) > SHADOW_DATES_MAX:
            del _SHADOW_LOGGED[next(iter(_SHADOW_LOGGED))]
        return True


def log_shadow(shadow: Mapping[str, Any]) -> None:
    """The shadow's log lines. INFO, once per report date per process: the date, same or differs, and how many
    days back the oldest carried check-in is ("2d"). DEBUG, on every full report: the v5 and v6 codes and where
    each carried cap comes from ("symptoms 2d", "pain 1d"). Fixed words, a date and small numbers only: never a
    symptom, a pain value, a location or a Garmin value; a code that is not one of RECOMMENDATION_EN's reads
    "other"."""

    def code(value: Any) -> str:
        return value if isinstance(value, str) and value in RECOMMENDATION_EN else "other"

    def age(value: Any) -> Optional[int]:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    v5, v6 = code(shadow.get("v5")), code(shadow.get("v6"))
    parts, ages = [], []
    for item in shadow.get("carried") or []:
        kind = "symptoms" if item.get("source") == "carried_symptoms" else "pain"
        days = age(item.get("days"))
        parts.append(f"{kind} {'?' if days is None else days}d")
        if days is not None:
            ages.append(days)
    when = dt.date.fromisoformat(str(shadow.get("date"))).isoformat()
    log.debug(SHADOW_LOG_DEBUG, when, v5, v6, ", ".join(parts) or "none")
    if _first_shadow_of(when):
        oldest = f"{max(ages)}d" if ages else "?d"
        log.info(SHADOW_LOG, when, "same" if v5 == v6 else "differs", oldest)


async def finish_status(
    status: Dict[str, Any],
    day: dt.date,
    zone: ZoneInfo,
    payloads: Dict[str, Any],
    entries: Optional[List[Dict[str, Any]]],
    today_entries: Optional[List[Dict[str, Any]]],
    now: dt.datetime,
    key_mode: bool,
) -> None:
    """The last steps of a full status (rules v5): the plan section (full mode only, add_plan) and the check-in
    (both modes, checkin_lookup) side by side, then the one cap stage (apply_caps)."""
    plan = _no_plan() if key_mode else add_plan(status, day, zone, payloads, entries, today_entries, now)
    facts, (shown, record, earlier) = await asyncio.gather(plan, _checkin_and_earlier(day, payloads))
    if shown:
        status["checkin"] = record
    if facts is None:
        apply_caps(status, checkin=record)
    else:
        apply_caps(status, facts.pain, record, facts.planned, facts.hard_left, facts.swap_key)
    context = status.get("plan_context")
    if isinstance(context, dict) and "pain_cap" in status:  # the check-in's pain counts too
        context["pain_cap"] = True
    if earlier is not None:  # rules v6 in shadow: one log line, never the answer
        try:
            shadow = (
                shadow_v6(status, record, earlier)
                if facts is None
                else shadow_v6(status, record, earlier, facts.planned, facts.hard_left, facts.pain)
            )
            if shadow is not None:
                log_shadow(shadow)
        except Exception as exc:  # noqa: BLE001 - the answer is made; the shadow never fails it
            sc.log_soft_failure(log, "rules v6 shadow: failed", exc)


async def _checkin_and_earlier(
    day: dt.date, payloads: Mapping[str, Any]
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[List[Any]]]:
    """checkin_lookup, then (only when it answered) the earlier check-ins rules v6 reads in shadow."""
    shown, record = await checkin_lookup(day, payloads)
    earlier = None
    if shown:
        try:
            earlier = await shadow_earlier(day, payloads)
        except Exception as exc:  # noqa: BLE001 - a thread that cannot start, say: no shadow, never a failed report
            sc.log_soft_failure(log, "rules v6 shadow: failed", exc)
    return shown, record, earlier


# --- text ---------------------------------------------------------------------


class _Fmt:
    """Markdown escaping, bold and bullets for the report text."""

    def esc(self, text: Any) -> str:
        return sc.md_escape("" if text is None else str(text))

    def bold(self, text: Any) -> str:
        return f"**{self.esc(text)}**"

    def join(self, title: str, lines: List[str]) -> str:
        return "\n".join([title, ""] + [f"- {line}" for line in lines])


def _title_date(status: Dict[str, Any]) -> str:
    raw = status.get("date") or ""
    try:
        day = dt.date.fromisoformat(str(raw))
    except ValueError:
        return str(raw)
    return f"{sc.en_weekday(day, short=True)} {sc.en_date(day)}"


_NAME_MAX_CHARS = 40


def _short_name(name: Any, max_words: int) -> Optional[str]:
    """Workout name on one line: at most max_words words and ~40 characters."""
    text = _text(name)
    if not text or max_words <= 0:
        return None
    words = text.split()
    kept: List[str] = []
    for word in words[:max_words]:
        if kept and len(" ".join(kept + [word])) > _NAME_MAX_CHARS:
            break
        # Never ends inside an emoji sequence or a combining mark: no lone joiner, no half family or flag.
        kept.append(th.cut(word, _NAME_MAX_CHARS))
    short = " ".join(kept)
    return short if len(kept) == len(words) and short == " ".join(words) else short + "…"


def _sport_txt(item: Dict[str, Any]) -> str:
    sport = item.get("sport") or "other"
    if sport == "other":
        return _OTHER_TYPE_EN.get(str(item.get("type") or "").lower(), _SPORT_EN["other"])
    return _SPORT_EN.get(sport, _SPORT_EN["other"])


def _class_txt(w: Dict[str, Any]) -> str:
    hard, long_ = bool(w.get("hard")), bool(w.get("long"))
    if hard and long_:
        return "hard and long"
    if hard:
        return "hard"
    return "long" if long_ else "easy"


def _workout_txt(w: Dict[str, Any], name_words: int) -> str:
    parts = [_sport_txt(w)]
    if w.get("minutes") is not None:
        parts.append(f"{sc.num_txt(w['minutes'])} min")
    if w.get("km"):
        parts.append(f"{sc.num_txt(w['km'])} km")
    parts.append(_class_txt(w))
    if w.get("completed"):
        parts.append("done")
    name = sc.isolate(_short_name(w.get("name"), name_words))
    return f"{name} ({', '.join(parts)})" if name else ", ".join(parts)


def _session_txt(s: Dict[str, Any], detail: bool) -> str:
    text = _sport_txt(s)
    if s.get("minutes") is not None:
        text += f" {sc.num_txt(s['minutes'])} min"
    if detail and s.get("km"):
        text += f" {sc.num_txt(s['km'])} km"
    if detail and s.get("load") is not None:
        text += f", load {sc.num_txt(s['load'])}"
    return text


def _done_txt(s: Dict[str, Any], detail: bool) -> str:
    """One finished activity of today: start time, then like a session of yesterday."""
    text = _session_txt(s, detail)
    return f"{s['start_local']} {text}" if s.get("start_local") else text


def _metric_vs_avg(label: str, value: Any, avg: Any) -> str:
    if value is None and avg is None:
        return f"{label}: {NO_VALUE}"
    return f"{label}: {sc.num_txt(value)} (7-day avg: {sc.num_txt(avg)})"


def _workouts_txt(workouts: List[Dict[str, Any]], name_words: int, max_items: int) -> str:
    shown = "; ".join(_workout_txt(w, name_words) for w in workouts[:max_items])
    extra = len(workouts) - max_items
    return shown + (f"; {extra} more" if extra > 0 else "")


_LINK_STATUS_EN = {
    "done": "done",
    "done_early": "done a day early",
    "done_late": "done a day late",
    "partial": "partly done",
    "partial_early": "partly done a day early",
    "partial_late": "partly done a day late",
    "replaced": "replaced by another sport",
    "missed": "missed",
}


def _plan_session_txt(plan: Dict[str, Any]) -> str:
    """One plan session: role and sport, planned distance (a swim's in metres) and minutes, its link status."""
    role = str(plan.get("role") or "session")
    parts = [role.replace("_", " ")]
    if role != "brick_ride":  # "brick ride", not "brick ride bike"
        parts.append(_sport_txt(plan))
    if plan.get("planned_km"):
        if plan.get("sport") == "swim":
            parts.append(f"{sc.num_txt(round(float(plan['planned_km']) * 1000))} m")
        else:
            parts.append(f"{sc.num_txt(plan['planned_km'])} km")
    if plan.get("planned_min"):
        parts.append(f"{sc.num_txt(plan['planned_min'])} min")
    text = " ".join(parts)
    link = _LINK_STATUS_EN.get(str(plan.get("link_status") or ""))
    if link:
        text += f" ({link})"
    return text


def _plan_txt(plan: Dict[str, Any]) -> str:
    """The "Plan" line: today's plan session, how it went and whether feedback is due."""
    if plan.get("role") == "rest" and not plan.get("workout_key"):
        return (
            "Plan: rest day"
            + ("; feedback due (effort and pain)" if plan.get("feedback_due") else "")
            + _block_ends_txt(plan)
        )
    plans = plan.get("plans")
    sessions = [p for p in plans if isinstance(p, dict)] if isinstance(plans, list) and len(plans) > 1 else [plan]
    text = "Plan: " + "; ".join(_plan_session_txt(p) for p in sessions)
    if plan.get("feedback_due"):
        text += "; feedback due (effort and pain)"
    return text + _block_ends_txt(plan)


def _block_ends_txt(plan: Mapping[str, Any]) -> str:
    """The plan line's last clause for a fitness plan whose block ends soon (plan.block_ends)."""
    hint = plan.get("block_ends")
    return f". {hint}" if isinstance(hint, str) and hint else ""


def _pain_txt(pain: Dict[str, Any], short: bool = False) -> str:
    """The "Pain" line: the logged pain behind the pain cap, its session (by its planned date: a session done a
    day early or late counts on the day it was done too), and the advice in short. short (compact text): the
    pain and the advice only, so the line fits MAX_WORDS on a red day with many flags."""
    parts = [f"Pain {sc.num_txt(pain.get('pain'))}"]
    if pain.get("pain_location") and pain.get("pain_location") != "none":
        parts.append(str(pain["pain_location"]).replace("_", " "))
    if pain.get("sharp"):
        parts.append("sharp")
    if short:
        return f"{', '.join(parts)}: no hard session today; see a physiotherapist or doctor if it persists"
    if pain.get("source") == PAIN_FROM_CHECKIN:  # rules v5: the morning check-in's pain
        return (
            f"{', '.join(parts)}, in the check-in: no hard session today; "
            "if it persists or is sharp, see a physiotherapist or doctor"
        )
    if pain.get("source") == PAIN_BY_DATE:  # rules v4: no session to name
        return (
            f"{', '.join(parts)}, logged for {pain.get('date')}: no hard session today; "
            "if it persists or is sharp, see a physiotherapist or doctor"
        )
    role = str(pain.get("role") or "session").replace("_", " ")
    sport = "" if role == "brick ride" else " " + _sport_txt(pain)
    return (
        f"{', '.join(parts)} after the {role}{sport} planned for {pain.get('date')}: no hard session today; "
        "if it persists or is sharp, see a physiotherapist or doctor"
    )


_SYMPTOMS_EN = {
    SYMPTOMS_NONE: "no cold symptoms",
    SYMPTOMS_ABOVE: "nose and throat",
    SYMPTOMS_BELOW: "chest, fever or aches",
}
_CAP_EN = {CAP_REST: "rest today", CAP_NO_HARD: "easy only today", CAP_SHORTEN: "shorten the session"}


def _checkin_txt(status: Mapping[str, Any]) -> Optional[str]:
    """The "Check-in" line (rules v5): the fields answered, then the strongest cap the check-in's symptoms or feel
    set ("Check-in: feel 2, legs heavy, nose and throat; easy only today"). Its pain shows here only when the
    "Pain" line does not show it. None without a stored check-in."""
    record = status.get("checkin")
    if not isinstance(record, Mapping):
        return None
    parts = []
    if record.get("feel") is not None:
        parts.append(f"feel {record['feel']}")
    if record.get("legs"):
        parts.append(f"legs {record['legs']}")
    if record.get("symptoms") in _SYMPTOMS_EN:
        parts.append(_SYMPTOMS_EN[record["symptoms"]])
    pain_cap = status.get("pain_cap")
    pain_shown = isinstance(pain_cap, Mapping) and pain_cap.get("source") == PAIN_FROM_CHECKIN
    if record.get("pain") is not None and not pain_shown:
        parts.append("no pain" if record["pain"] == 0 else f"pain {record['pain']}")
    text = "Check-in: " + (", ".join(parts) if parts else "nothing answered")
    kinds = {
        c.get("cap")
        for c in status.get("caps") or []
        if isinstance(c, Mapping) and c.get("source") in (CAP_SOURCE_SYMPTOMS, CAP_SOURCE_FEEL)
    }
    strongest = next((kind for kind in CAP_KINDS if kind in kinds), None)
    return text + (f"; {_CAP_EN[strongest]}" if strongest else "")


def _daily_lines(status: Dict[str, Any], f: _Fmt, compact: int) -> Tuple[str, List[Tuple[str, str]]]:
    """Title and (key, line) pairs; compact 0..2 shortens names and lists."""
    rec = status.get("recovery") or {}
    load = status.get("load") or {}
    name_words = (6, 3, 0)[compact]
    max_items = (10, 3, 2)[compact]
    title = f.bold(f"Daily status, {_title_date(status)}")
    lines = [("level", f"Level: {f.bold(status.get('level_en') or LEVEL_EN.get(status.get('level'), NO_VALUE))}")]

    sleep = f"Sleep: {rec.get('sleep_hhmm') or NO_VALUE}"
    if rec.get("sleep_hhmm"):
        sleep += f" (score {sc.num_txt(rec.get('sleep_score'))})"
    lines.append(("sleep", f.esc(sleep)))
    lines.append(("hrv", f.esc(_metric_vs_avg("HRV", rec.get("hrv"), rec.get("hrv_7d")))))
    lines.append(("rhr", f.esc(_metric_vs_avg("Resting HR", rec.get("rhr"), rec.get("rhr_7d")))))

    # Says which reading the score is (wake-up, or the fallback after a workout); the recovery clock is newer.
    where = _READINESS_CONTEXT_EN.get(rec.get("readiness_context") or "") if rec.get("readiness") is not None else None
    ready = f"Readiness{' ' + where if where else ''}: {sc.num_txt(rec.get('readiness'))}"
    level_word = _READINESS_LEVEL_EN.get(rec.get("readiness_level") or "")
    if rec.get("readiness") is not None and level_word:
        ready += f" ({level_word})"
    hours = rec.get("recovery_hours")
    ready += f", recovery: {sc.num_txt(hours)}" + (" h" if hours is not None else "")
    lines.append(("readiness", f.esc(ready)))

    acwr_status = load.get("acwr_status")
    acwr = f"Load: ACWR {sc.num_txt(load.get('acwr'))}"
    acwr += f" ({_ACWR_STATUS_EN.get(acwr_status, acwr_status)})" if acwr_status else f" (status: {NO_VALUE})"
    lines.append(("load", f.esc(acwr)))

    yesterday = load.get("yesterday")
    if yesterday is None:
        lines.append(("yesterday", f.esc(f"Yesterday: {NO_VALUE}")))
    elif not yesterday:
        lines.append(("yesterday", f.esc("Yesterday: no workouts logged")))
    elif compact >= 2:
        count = len(yesterday)
        lines.append(("yesterday", f.esc(f"Yesterday: {count} workout{'' if count == 1 else 's'}")))
    else:
        lines.append(("yesterday", f.esc("Yesterday: " + "; ".join(_session_txt(s, compact == 0) for s in yesterday))))

    today = status.get("today")
    if today is None:
        lines.append(("today", f.esc(f"Today: {NO_VALUE}")))
    elif today:
        lines.append(("today", f.esc("Today: " + _workouts_txt(today, name_words, max_items))))
    plan = status.get("plan")
    if isinstance(plan, dict):
        lines.append(("plan", f.esc(_plan_txt(plan))))
    done = status.get("today_done")
    if done:
        if compact >= 2:
            count = len(done)
            lines.append(("done", f.esc(f"Done today: {count} activit{'y' if count == 1 else 'ies'}")))
        else:
            shown = "; ".join(_done_txt(s, compact == 0) for s in done[:max_items])
            extra = len(done) - max_items
            lines.append(("done", f.esc("Done today: " + shown + (f"; {extra} more" if extra > 0 else ""))))
    rec_text = status.get("recommendation_en") or RECOMMENDATION_EN.get(status.get("recommendation"), NO_VALUE)
    lines.append(("recommendation", f"Recommendation: {f.bold(rec_text)}"))
    checkin = _checkin_txt(status)
    if checkin:
        lines.append(("checkin", f.esc(checkin)))
    pain = status.get("pain_cap")
    if isinstance(pain, dict):
        lines.append(("pain", f.esc(_pain_txt(pain, short=compact >= 1))))

    # The "tomorrow" line only when tomorrow holds a hard or long workout.
    hard_tomorrow = [w for w in status.get("tomorrow") or [] if w.get("class") == "hard_or_long"]
    if hard_tomorrow:
        lines.append(("tomorrow", f.esc("Tomorrow: " + _workouts_txt(hard_tomorrow, name_words, max_items))))

    labels = [fl.get("label_en") for fl in status.get("flags") or [] if fl.get("label_en")]
    lines.append(("flags", f.esc("Flags: " + ("; ".join(labels) if labels else "none"))))
    return title, lines


def _probe_lines(status: Dict[str, Any], f: _Fmt) -> Tuple[str, List[str]]:
    title = f.bold(_title_date(status))
    if status.get("sleep_synced"):
        end = status.get("sleep_end_local")
        sleep = "Sleep: synced" + (f", ended at {end}" if end else "")
    else:
        sleep = "Sleep: not synced from the watch yet"
    if status.get("readiness_ready") is None and status.get("key_mode_note"):
        ready = "Readiness: " + sc.NOT_WITH_KEY
    else:
        ready = "Readiness: " + ("has a score" if status.get("readiness_ready") else "no score yet")
    return title, [f.esc(sleep), f.esc(ready)]


def render_text(status: Dict[str, Any], fmt: str = "markdown") -> str:
    """Deterministic English text of a daily status (or probe) dict.

    fmt "markdown" (the only format): **bold**, "- " bullets, Markdown
    special characters escaped. At most MAX_WORDS words: names, yesterday's
    details and long workout lists are shortened when the full text would be
    longer.
    """
    if fmt not in TEXT_FORMATS:
        raise ValueError(f"fmt must be 'markdown', got {fmt!r}")
    f = _Fmt()
    # Key mode: the text ends with the note, and the note counts toward MAX_WORDS.
    note = status.get("key_mode_note")
    end = "\n\n" + f.esc(note) if note else ""
    if status.get("kind") == "daily_probe":
        return f.join(*_probe_lines(status, f)) + end
    for compact in (0, 1, 2):
        title, pairs = _daily_lines(status, f, compact)
        text = f.join(title, [line for _, line in pairs]) + end
        if sc.word_count(text) <= MAX_WORDS:
            return text
    # Rare with Garmin data (compact 2 has no names, at most two workouts per
    # line and the short pain line; a red day with most flags, a two-session
    # plan day and a pain cap gets here); kept so the limit holds whatever the
    # input. The pain, check-in and recommendation lines are never dropped.
    for key in ("yesterday", "done", "tomorrow", "today", "plan"):
        pairs = [(k, line) for k, line in pairs if k != key]
        text = f.join(title, [line for _, line in pairs]) + end
        if sc.word_count(text) <= MAX_WORDS:
            break
    return text


# --- tool registration and build-time check -----------------------------------


def register_tools(app: Any, get_client: Callable[[], Any], key_mode: bool = False) -> Any:
    """Register get_daily_status on upstream's (filtered) app.

    get_client returns upstream's configured Garmin client at call time.
    key_mode (GARMIN_AUTH=key) is passed to build_daily_status.
    """

    # server_loop: off mcp2_compat's shared tool loop, which upstream's async tools block for each Garmin
    # call; there that time would count against fetch_all's per-call timeout and the report deadline. Every
    # Garmin call here is awaited in a worker thread, so the server's loop stays free.
    @app.tool()
    @mcp2_compat.server_loop
    async def get_daily_status(
        date: str = "",
        include_sources: bool = False,
        probe: bool = False,
        text_format: str = "",
    ) -> str:
        """Red flags: if the athlete reports in this chat chest pain or
        pressure, fainting or near-fainting, palpitations, fever, shortness
        of breath at rest, or sharp or worsening pain, give no training
        advice, store nothing they did not give, name no cause and say word
        for word: "That symptom needs a doctor's check before any training:
        skip training today, and if it is severe or getting worse, call your
        local emergency number now." Logged pain is not a red flag: pass on
        pain_cap's advice.

        Today's training status, for "How am I today?" or "Should I train hard today?": readiness, recovery, load,
        planned workouts, flags, level and recommendation.

        Every number, flag, level (green/yellow/red/incomplete) and
        recommendation is computed on the server by fixed rules
        (rules_version; thresholds in the result). Report them as given: do
        not recompute, re-threshold or change them, and add no numbers not in
        the result. HRV and resting HR: vs own 7-day averages. null: Garmin
        has no value yet (listed in "missing"): say so, never guess. The
        recommendation is advice, not a decision. "level_reason": why this
        level. "caps": what capped the recommendation (the athlete's check-in
        or logged pain): pass on each advice_en; "pain_cap" names the pain.
        "checkin": the morning check-in; null: none stored, so you may offer
        one, never fill one in. "plan_swap": offer plan_review_week's swap;
        change nothing. "in_range": the rules that found nothing; "explain":
        per fired flag, its value, threshold and the smallest change that
        clears it; use it when asked. "plan_context": the plan's week, phase
        and races.

        Args:
            date: YYYY-MM-DD; empty: today (server time zone).
            include_sources: Per-source key paths (debugging).
            probe: Only check whether last night's sleep and readiness synced
                (automation).
            text_format: "markdown" adds an English summary in "text".
        """
        # Only a bad argument and a failed first call answer as text here. Anything else is a bug: it
        # propagates to launch.py's tool-error wrapper, which logs the traceback under a ref and gives the
        # client a fixed text.
        try:
            status = await build_daily_status(
                get_client(),
                date,
                include_sources=include_sources,
                probe=probe,
                text_format=text_format,
                key_mode=key_mode,
            )
        except (sc.BadArgument, sc.SystemicFailure) as exc:
            return f"Error: {exc}"
        return sc.compact_json(status)

    return app


def selfcheck() -> None:
    """Fail at Docker build time if an upstream helper this module uses changed.

    Checks that the helpers import, that upstream's curated workout still has
    the keys the classifier reads, and that the Garmin client still has the
    methods build_daily_status calls.
    """
    from garmin_mcp.health_wellness import _hours_from_recovery_minutes as hours_fn
    from garmin_mcp.training import _lactate_threshold_speed_mps as lt_fn
    from garmin_mcp.workouts import _curate_workout_details
    import garminconnect

    if hours_fn(90, None) != 1.5 or hours_fn(90, "REACHED_ZERO") != 0.0:
        raise RuntimeError("daily_status: health_wellness._hours_from_recovery_minutes changed behaviour")
    if abs((sc.num(lt_fn(0.4)) or 0.0) - 4.0) > 1e-9:
        raise RuntimeError("daily_status: training._lactate_threshold_speed_mps changed (expected raw cm/ms x 10)")

    def step(order: int, kind: str, end: str, value: float, target: str, **extra: Any) -> Dict[str, Any]:
        return {
            "type": "ExecutableStepDTO",
            "stepOrder": order,
            "stepType": {"stepTypeKey": kind},
            "endCondition": {"conditionTypeKey": end},
            "endConditionValue": value,
            "targetType": {"workoutTargetTypeKey": target},
            **extra,
        }

    sample = {
        "workoutName": "selfcheck",
        "sportType": {"sportTypeKey": "running"},
        "estimatedDurationInSecs": 1800,
        "estimatedDistanceInMeters": 5000.0,
        "workoutSegments": [
            {
                "segmentOrder": 1,
                "sportType": {"sportTypeKey": "running"},
                "workoutSteps": [
                    step(1, "warmup", "time", 300.0, "no.target"),
                    {
                        "type": "RepeatGroupDTO",
                        "stepOrder": 2,
                        "stepType": {"stepTypeKey": "repeat"},
                        "numberOfIterations": 3,
                        "endCondition": {"conditionTypeKey": "iterations"},
                        "endConditionValue": 3.0,
                        "workoutSteps": [
                            step(
                                3,
                                "interval",
                                "time",
                                120.0,
                                "heart.rate.zone",
                                zoneNumber=4,
                                secondaryTargetType={"workoutTargetTypeKey": "pace.zone"},
                                secondaryTargetValueOne=3.0,
                                secondaryTargetValueTwo=3.3,
                            ),
                            step(4, "recovery", "distance", 200.0, "pace.zone", targetValueOne=2.5, targetValueTwo=2.8),
                        ],
                    },
                    step(
                        5,
                        "cooldown",
                        "time",
                        300.0,
                        "power.zone",
                        targetValueOne=50.0,
                        targetValueTwo=60.0,
                        targetValueUnit={"unitKey": "percent"},
                    ),
                ],
            }
        ],
    }
    curated = _curate_workout_details(sample)
    leaves = list(leaf_steps(curated))
    interval = leaves[1][0] if len(leaves) == 4 else {}
    problems = []
    if curated.get("estimated_duration_seconds") != 1800 or curated.get("estimated_distance_meters") != 5000.0:
        problems.append("estimate keys")
    if [times for _, times in leaves] != [1, 3, 3, 1]:
        problems.append("repeat groups (steps / repeat_count)")
    if (interval.get("type"), interval.get("end_condition"), interval.get("end_condition_value")) != (
        "interval",
        "time",
        120.0,
    ):
        problems.append("step type / end_condition / end_condition_value")
    if (interval.get("target_type"), interval.get("target_zone")) != ("heart.rate.zone", 4):
        problems.append("target_type / target_zone")
    if (
        interval.get("secondary_target_type"),
        interval.get("secondary_target_value_low"),
        interval.get("secondary_target_value_high"),
    ) != ("pace.zone", 3.0, 3.3):
        problems.append("secondary_target_*")
    if len(leaves) == 4 and (leaves[2][0].get("target_value_low"), leaves[2][0].get("target_value_high")) != (2.5, 2.8):
        problems.append("target_value_low / target_value_high")
    if len(leaves) == 4 and leaves[3][0].get("target_value_unit") != "percent":
        problems.append("target_value_unit")
    if problems:
        raise RuntimeError("daily_status: workouts._curate_workout_details output changed: " + ", ".join(problems))

    needed = (
        "get_stats",
        "get_sleep_data",
        "get_training_readiness",
        "get_hrv_data",
        "get_training_status",
        "query_garmin_graphql",
        "get_workout_by_id",
        "connectapi",
        "get_lactate_threshold",
        "get_cycling_ftp",
    )
    absent = [name for name in needed if not callable(getattr(garminconnect.Garmin, name, None))]
    if absent:
        raise RuntimeError("daily_status: garminconnect.Garmin lacks " + ", ".join(absent))
