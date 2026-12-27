"""The daily status rules' numbers and texts: RULES_VERSION, THRESHOLDS, the level, advice, pain, red-flag and
cap texts, the answer's field lists and the workout word patterns."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict

import status_common as sc


# v2 (1.2.0): the plan's sessions not on the calendar count as planned workouts (plan_planned).
# v3 (1.2.1): the pain cap (apply_pain_cap) on the recommendation; flags, levels and thresholds as in v1.
# v4 (1.2.5): the pain cap also reads the pain logged by date (log_feedback's date form, plan_tracking.recent_day_pain),
# with or without an active plan; pain_cap.source says which. Without such a record every answer is v3's.
# v5 (1.3.0): one cap stage (apply_caps) in both modes: the morning check-in (CHECKIN=on) as a third pain source and
# its symptoms and feel; the new code "rest"; caps, recommendation_uncapped, plan_swap and level_reason in the answer.
# v6 (1.4.5, only with RULES_V6=on): a check-in's cap carried over and the race day (v6.py).
# 1.4.6: a red flag logged today decides over v5 and v6 alike (rules.apply_red_flag). The number stays 5 (6 is taken, and
# every other day's answer is the same byte for byte); level_reason.code RED_FLAG_LOGGED marks an answer it made.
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
COPIES_WAIT_S = 1.0  # the report waits this long for the copies of the planned workouts (keep_copies)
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
    "race_day": "Race day.",  # rules v6 only (v6.py); race_note says that the rules judge training days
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
    "palpitations, fever, shortness of breath at rest, or sharp or worsening pain, give no training advice, name "
    'no cause and say word for word: "' + RED_FLAG_REFERRAL_EN + '" '
    "Say it in each answer that day, even once it eases. "
    "Logged pain: red-flag note first, else pain_cap's advice."
)
# 1.4.1 (review D5): the tools that store pain (log_feedback, log_checkin) start their own text with this, so pain
# the athlete calls sharp while logging it gets the red-flag sentence first; pain_cap's advice is for pain logged
# before. get_daily_status has no room for it, and stores nothing.
# 1.4.5 (evals S17, S18): the model said the sentence and stored nothing, then stored only "pain 0", so the server had
# no red flag to hold for the day. So the pain is stored as told, and a correction comes after it.
# 1.4.6 (the same evals with the coach Project): 12 of 30 trials read the values back and waited for a yes, so a new
# chat that day knew nothing. The request to log it is the yes, and so is the answer to Claude's own question about pain,
# for log_checkin too; every other value keeps its own, and pain only mentioned is not stored. "It's gone" is a
# correction (the red flag holds for the day); clear lifts the red flag, so it is for an entry made by mistake.
RED_FLAG_LOG = (
    "Sharp or worsening pain to log or told when you ask: sentence first, store as told at once, no yes needed. "
    '"Gone now": correct, never clear.'
)
# 1.4.4: what log_feedback's and log_checkin's answers say when the call itself reports sharp pain. The model said the
# sentence before the call, then closed with the note's milder advice (evals S16), so the note asks for it again and
# leaves the milder advice out.
_SAY_AGAIN = (
    ': say again in the message after this call, word for word: "'
    + RED_FLAG_REFERRAL_EN
    + '" Give no other training advice. Training guidance, not medical advice.'
)
RED_FLAG_STORED = "Sharp pain reported now is a red flag" + _SAY_AGAIN
# 1.4.5 (the owner's decision): once sharp pain is logged, the sentence holds until that day ends. What is stored
# decides, not only the call's arguments (red_flag_days.py), so a later call that corrects the place, adds the effort
# or gives pain 0 gets this note, never a milder one. Until 1.4.4 such a call got the usual note.
# The key is the kinds red_flag_days.py gives; the symptoms are not called a red flag (see RED_FLAG_STORED_SYMPTOMS).
RED_FLAG_HELD = {
    ("pain",): "Sharp pain was logged today; the red flag holds for the whole day, also after "
    "a later answer of less or no pain" + _SAY_AGAIN,
    ("symptoms",): "Symptoms that mean rest were logged today; that holds for the whole day, "
    "also after a later answer of milder or no symptoms" + _SAY_AGAIN,
    ("pain", "symptoms"): "Sharp pain and symptoms that mean rest were logged today; that "
    "holds for the whole day, also after a later answer that corrects them" + _SAY_AGAIN,
}
# 1.4.6: a clear, or a clear_all, that lifted the red flag of the day (notes.cleared_note).
RED_FLAG_GONE = "The red flag logged today is removed: none holds for today now."
# log_checkin only: the stored symptoms whose cap is "rest"; get_daily_status gives the same sentence
# (CAP_ADVICE_REST_EN). It names no symptom: the group holds unusual tiredness too, and a longer list here would teach
# the model more red flags than RED_FLAG_NOTE has (1.4.5). Corrected to other symptoms that day: RED_FLAG_HELD.
RED_FLAG_STORED_SYMPTOMS = "The symptoms in this check-in mean rest" + _SAY_AGAIN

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


# pain_cap: the session whose feedback set the cap and that feedback (plan_tracking.recent_pain); rules v4: for a
# record by date (plan_tracking.recent_day_pain) workout_key, role and sport are None. "source" comes first.
_PAIN_KEYS = ("workout_key", "date", "role", "sport", "pain", "pain_location", "sharp")


# Pain at or above this, or sharp pain (plan_tracking.PAIN_CAP; log_feedback's progression_hold, review rule A6).
PAIN_CAP_THRESHOLD = 4

# --- the notes beside the rules (1.4.5, notes.py) ---------------------------------------------------------------
#
# race_note: on the date of a race of the active plan and the day before it. The owner's decision: the level, the
# flags and the recommendation stay what the rules give, and this one sentence says what they are for. No number, no
# pacing and nothing on whether to race. The words are the owner's to approve: they are here and nowhere else.
RACE_NOTE_DAYS = 1
RACE_NOTE_EN = (
    "These rules judge training days, not a race: this level and recommendation do not say whether or how to race. "
    "A red flag, a symptom or logged pain still comes first."
)
# red_flag_note: on today's report once sharp pain or a check-in's chest_fever_aches was logged today, whatever was
# logged after it (RED_FLAG_HELD's rule and keys). The level, the recommendation and the
# caps follow it (RED_FLAG_LOGGED).
RED_FLAG_DAY_EN = {
    ("pain",): "Sharp pain was logged today. " + RED_FLAG_REFERRAL_EN,
    ("symptoms",): "Symptoms that mean rest were logged today. " + RED_FLAG_REFERRAL_EN,
    ("pain", "symptoms"): "Sharp pain and symptoms that mean rest were logged today. " + RED_FLAG_REFERRAL_EN,
}
# 1.4.6 (the owner's decision): on such a day no field reads as a go-ahead (rules.apply_red_flag). The code is not
# "red_flag", which level_reason has had since 1.3.0 for a red flag of the data rules (sleep_debt, say).
RED_FLAG_LOGGED = "red_flag_logged"  # level_reason.code, and the source of the rest cap
RED_FLAG_RECOMMENDATION_EN = RECOMMENDATION_EN["rest"] + " " + RED_FLAG_REFERRAL_EN
# unchecked_note: on today's report when no read of the marks answered, so a red flag logged earlier today may be
# unknown. It claims none. "missing" then has MISSING_MARKS.
UNCHECKED_NOTE_EN = (
    "It could not be checked whether sharp pain or symptoms that mean rest were logged earlier today. If they were, "
    "that still holds for the whole day: no training before a doctor's check."
)
MISSING_MARKS = "red_flag_marks"
# symptom_note: on today's report, SYMPTOM_NOTE_DAYS days after the latest check-in that answered symptoms with one of
# the two symptom groups. It names no group, caps nothing and says that the advice did not count that check-in.
SYMPTOM_NOTE_DAYS = 3
SYMPTOM_NOTE_EN = (
    "Your check-in of {date} had symptoms, and no later check-in says they are gone. Today's advice does not count "
    "them: please check in today, symptoms included."
)
# 1.4.6: the same key and days after sharp pain, from a check-in or log_feedback. "level", not "advice": yesterday's
# log_feedback pain still caps today's recommendation. The words are the owner's to approve, as RACE_NOTE_EN's.
PAIN_NOTE_EN = (
    "Sharp pain was logged for {date}, and no check-in of a later date has answered about pain. Today's level is "
    "worked out without it, so it is no all-clear: "
    "please check in today, pain included."
)
