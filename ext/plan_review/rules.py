"""The weekly review's rule table (REVIEW_RULES, REVIEW_RULES_VERSION), its advice texts and the per-sport units
and words."""

from __future__ import annotations

from typing import Any, Dict, NewType, Tuple

import plan_engine as pe


Km = NewType("Km", float)
Pct = NewType("Pct", float)

REVIEW_RULES_VERSION = 2

REVIEW_RULES: Dict[str, Any] = {
    "completion_min_pct": 70,  # A1: under this share of the due km -> repeat this week's km
    "hrv_drop_ms": 5,  # A2: weekly_status' hrv_down flag (7-day average this far below the 28-day)
    "short_nights": 3,  # A2: weekly_status' short_nights flag (nights under 6 h)
    "acwr_max": 1.3,  # A2: Garmin's ACWR above this counts only with another signal
    "acwr_easy_rpe": 6,  # A2: ... the week's mean easy RPE at or above this
    "deload_factor": float(pe.RULES["deload_factor"]),  # A2: the early deload, of this week's planned km
    "easy_rpe": 6,  # A4: mean easy RPE at or above this in both weeks
    "easy_band_slowdown": 0.03,  # A4: the easy and long bands this share slower
    "easy_rpe_week_cut": 0.10,  # A4: next week's km this share lower
    "quality_rpe_max": 5,  # A5: RPE at or below this ...
    "quality_speed_over": 1.02,  # A5: ... and the run's average speed at least this x the planned average
    "pain": 4,  # A6: pain at or above this, or sharp pain
    "missed_week_cap": 1.10,  # A7: next week at most this x the last week that was done
    "red_level": "red",  # A8: daily_status' level
    "daily_caps": ["rest", "no_hard"],  # A8 (v2): daily_status' caps that ease today's session, strictest first
}
# A8 (v2): the words for a daily cap in a reason.
CAP_WORDS: Dict[str, str] = {"rest": "rest today", "no_hard": "easy only, no hard session"}
ADVICE_PAIN = (
    "Pain of 4 or more, or sharp pain: if it persists or is sharp, see a physiotherapist or doctor. "
    "Training guidance, not medical advice."
)
ADVICE_RETEST = (
    "A threshold retest (a 30-minute time trial or Garmin's guided lactate-threshold test) would "
    "update the pace bands; the plan keeps its bands until Garmin reports a new threshold."
)

DONE = ("done", "done_early", "done_late")
PARTIAL = ("partial", "partial_early", "partial_late")
EASY_ROLES = ("easy", "strides")
EPS_KM = 0.05
MAX_EASY_BAND_SLOWDOWN = pe.MAX_EASY_BAND_SLOWDOWN


# --- v4 step E: the review of every sport -------------------------------------------------------------------------
#
# A ride is reviewed in minutes and a swim in metres, by the same rules A1-A8 and the same numbers (REVIEW_RULES):
# the week's due and done volume count only the sessions of that sport, a linked activity counts only when it is of
# the session's sport (a ride indoors or on a trainer is a ride, a pool or open-water swim is a swim; tracking pairs
# them so), and the edits name their sport and take its unit. A4 has no pace band to slow for a ride (targets in %
# FTP or heart-rate zones) or a swim (no easy pace), so it only cuts the next week; A5 compares a ride's average
# power with the planned average of its steps (FTP from the plan, power targets only) and a swim's moving speed with
# the planned distance over the planned time without its rests, and suggests an FTP test or a threshold swim test.
# Pain counts per sport: a pain reported on a ride holds the next week's rides. review_plan() reviews every sport the
# plan schedules (a run-only plan: review_week's answer, unchanged) and labels each change with its sport.

SPORT_UNITS: Dict[str, str] = {"bike": "min", "swim": "m"}
SPORT_FIELD: Dict[str, str] = {"bike": "minutes", "swim": "m"}  # the session JSON's own field for its volume
SPORT_QUALITY: Dict[str, Tuple[str, ...]] = {
    "bike": ("sweetspot", "threshold", "intervals"),
    "swim": ("threshold", "intervals"),
}
SPORT_EASY: Dict[str, Tuple[str, ...]] = {"bike": ("easy",), "swim": ("easy", "technique")}
SPORT_NOUN: Dict[str, Tuple[str, str]] = {"bike": ("ride", "rides"), "swim": ("swim", "swims")}
SPORT_EPS: Dict[str, float] = {"bike": 1.0, "swim": 50.0}  # rounding slack, in the sport's unit
SPORT_ORDER = ("run", "bike", "swim")
ADVICE_RETEST_SPORT: Dict[str, str] = {
    "bike": (
        "An FTP test (Garmin's guided FTP test or a 20-minute test) would update the power targets; the plan "
        "keeps its targets until Garmin reports a new FTP."
    ),
    "swim": (
        "A threshold swim test (for example a timed 1000 m, or 400 m and 200 m time trials) would update the "
        "pace targets; the plan keeps its targets until swim_threshold is given or a rebuild estimates a new "
        "one."
    ),
}
