"""The plan engine's base (plan_engine, rules v7): units, distances, roles, RULES, PlanError and small helpers.

Pure and standard library only. plan_engine re-exports every name here; the rules are in plan_engine's docstring
and docs/training-plan.md.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import TYPE_CHECKING, Any, Dict, Iterable, NewType, Optional, Tuple

if TYPE_CHECKING:
    from plan_engine.sessions import Session


Meters = NewType("Meters", float)
Seconds = NewType("Seconds", float)
MetersPerSecond = NewType("MetersPerSecond", float)

# The preset race distances (v4 adds 5k and 10k); race_distance "custom" takes distance_m (custom_distance).
DISTANCES: Dict[str, Meters] = {
    "marathon": Meters(42195.0),
    "half": Meters(21097.5),
    "10k": Meters(10000.0),
    "5k": Meters(5000.0),
}
RACE_DISTANCES = ("5k", "10k", "half", "marathon", "custom")
# Garmin's race predictions by name (the pace anchors read 5k and 10k, the race paces half and marathon).
PREDICTION_DISTANCES: Dict[str, Meters] = {
    "5k": Meters(5000.0),
    "10k": Meters(10000.0),
    "half": Meters(21097.5),
    "marathon": Meters(42195.0),
}
B_RACE_KINDS = ("tri_full", "tri_half", "run", "tri_sprint", "tri_olympic", "bike", "swim")
# v4 (step E): the sports each B race kind is raced in. D5 groups the sports for hard-day spacing: runs and rides
# count against each other ("land"), swims only against swims ("water"). A B race is planned around (mini-taper,
# recovery, long-session limits) by a plan's sport only when it shares a group with it (b_race_blocks): a run or
# bike B race shapes the runs and rides, a swim B race the swims, a triathlon all three.
B_RACE_SPORTS: Dict[str, Tuple[str, ...]] = {
    "tri_full": ("swim", "bike", "run"),
    "tri_half": ("swim", "bike", "run"),
    "tri_olympic": ("swim", "bike", "run"),
    "tri_sprint": ("swim", "bike", "run"),
    "run": ("run",),
    "bike": ("bike",),
    "swim": ("swim",),
}
TEXT_B_RACE_KIND = "a B race kind must be tri_full, tri_half, tri_olympic, tri_sprint, run, bike or swim"


def spacing_group(sport: str) -> str:
    """D5: "water" for swims, "land" for runs, rides and other land sessions."""
    return "water" if sport == "swim" else "land"


def b_race_runs(kind: str) -> bool:
    """True when a B race of `kind` races a run (a run B race or a triathlon). Owner decision for 1.2.0: rule 7's
    hold on the long run 5-13 days before a B race protects the running legs of a race that has a run; a bike B
    race keeps its other protections in a run plan (no run on its day, easy-only window days, the hard-day
    spacing, the first long run after it), and its long ride keeps its own hold (plan_bike.b_long_limit_s)."""
    return "run" in B_RACE_SPORTS.get(kind, ("swim", "bike", "run"))


def b_race_blocks(kind: str, sport: str) -> bool:
    """True when a B race of `kind` shapes the plan's `sport` sessions around it (D5)."""
    return any(spacing_group(x) == spacing_group(sport) for x in B_RACE_SPORTS.get(kind, ("swim", "bike", "run")))


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# v4: "sweetspot" is a bike quality role (plan_bike) and "technique" a swim one (plan_swim); the run plans use neither
ROLES = ("easy", "strides", "long", "threshold", "intervals", "mp", "race", "b_race", "sweetspot", "technique")
QUALITY_ROLES = ("threshold", "intervals", "mp")
HARD_ROLES = frozenset({"long", "threshold", "intervals", "mp", "race", "b_race", "sweetspot"})
OVERRIDE_KINDS = ("move", "swap", "rest", "easy", "cap_week_km", "long_run_day", "cap_km", "cap_long")
REDUCE_ONLY_OVERRIDES = ("rest", "easy", "cap_week_km", "cap_km", "cap_long")  # the others move sessions
# The weekly review (plan_review, Stage 4) may slow the easy and long bands by at most this share.
MAX_EASY_BAND_SLOWDOWN = 0.10

RULES: Dict[str, Any] = {
    "week_start": "monday",
    "km0_weeks": 4,
    "history_weeks": 8,
    "growth_max": 0.08,
    "peak_ceiling": {"of_max_week": 1.3, "over_km0_km": 25},
    "normal_weeks_before_deload": 3,
    "deload_factor": 0.78,
    # a shortfall (rule 2: the next weeks grow from the km a normal week got) never takes the km the weeks grow
    # from under this share of km0: a week a fallback leaves near empty does not collapse the plan
    "base_floor_of_km0": 0.78,
    "taper_factor": 0.70,
    "race_week_factor": 0.45,
    "race_week_pro_rata": True,
    "taper_weeks": {"n_min_2": 10},
    "peak_weeks": {"n_min_2": 11, "n_min_1": 8},
    "base_share_of_rest": 4 / 9,
    "long_share": 0.50,
    "long_max_s": 10800,
    "long_step_m": 2000,
    # D-long (owner's Claude-app test): a long session unchanged for this many normal weeks in a row has a warning
    # (long_held) that names what holds it; a triathlon's long run is at most long_share_max of its week (or
    # long_share when larger) and its history floor at most what the race's run leg needs (Context.long_need)
    "long_held_weeks": 6,
    "tri_long_share_max": 0.55,
    "max_long_km": 32.0,
    "late_long_days": 21,
    "late_long_of_peak": 0.80,
    "b_mini_taper_days": 4,
    "b_mini_factor": 0.6,
    # easy days after the race day: a half-distance triathlon's window is 7 days with the race (easy through
    # race day + 6, a Friday race through Thursday), a full one's 8
    # v4 (step E): a sprint triathlon (~1:15) 3 days, an olympic one (~2:30) 4, a bike race (~3 h) 4, a swim race 2
    "b_recovery_days": {
        "tri_full": 7,
        "tri_half": 6,
        "run": 6,
        "tri_sprint": 3,
        "tri_olympic": 4,
        "bike": 4,
        "swim": 2,
    },
    "b_recovery_factor": 0.5,
    # v4 (step E): the B race kinds added in 1.2: their mini-taper days (the others: b_mini_taper_days) and their
    # estimated minutes for the load cap (the others: acwr.b_race_minutes; kept apart so the plans' acwr rules
    # echo stays as it was)
    "b_race_v4": {
        "mini_taper_days": {"tri_sprint": 3, "tri_olympic": 4, "bike": 3, "swim": 2},
        "minutes": {"tri_sprint": 90, "tri_olympic": 165, "bike": 180, "swim": 60},
    },
    # rule 7: the long runs around a B race and its race-week runs (of the peak long run so far, as rule 3's);
    # after a half-distance triathlon the first long run is also at most 0.75 x the last long run before the
    # race, and its note offers the fallback_of_cap share of it (whole km) for legs or HRV not back yet
    "b_race": {
        "long_before_days": [5, 13],
        "long_before_of_peak": 0.70,
        "mini_taper_max_km": 8.0,
        "long_after_of_peak": {
            "tri_full": 0.60,
            "tri_half": 0.70,
            "run": 0.70,
            "tri_sprint": 0.80,
            "tri_olympic": 0.75,
            "bike": 0.75,
            "swim": 0.85,
        },
        "long_after_min_days": {
            "tri_full": 10,
            "tri_half": 0,
            "run": 0,
            "tri_sprint": 0,
            "tri_olympic": 0,
            "bike": 0,
            "swim": 0,
        },
        "long_after_of_last": {"tri_half": 0.75},
        "long_after_fallback_of_cap": [0.65, 0.75],
    },
    "dose_caps": {"threshold": 0.10, "intervals": 0.08, "mp": 0.20},
    "easy_share_min": 0.80,
    "bands_of_lt": {
        "easy": [0.70, 0.80],
        "long": [0.70, 0.80],
        "strides": [1.05, 1.10],
        "threshold": [0.97, 1.03],
        "intervals": [1.05, 1.10],
    },
    "mp_band": 0.015,
    "mp_of_lt_sanity": [0.85, 0.96],
    # Garmin's 5K and 10K predictions anchor the intervals and check the threshold band (a missing one is
    # converted from the other by Riegel's t2 = t1 x (d2/d1)^1.06): intervals from the 5K pace to the 3K
    # equivalent; a threshold band whose fast end is faster than the 10K pace moves down to it (its fast end at
    # the 10K pace: the 10K bound wins over the 0.91 x LT floor; when the moved band's slow end would be slower
    # than 0.91 x LT, the band narrows toward that floor, at most to half its width, with the warning
    # threshold_anchor_conflict), its slow end then no slower than the half-marathon pace.
    # Easy and long from the marathon prediction (or the half's, by Riegel) at its corrected goal's speed; with
    # a marathon pace, their fast ends at least this many s/km slower than it (also on LT multiples).
    "pace_anchors": {
        "riegel_exponent": 1.06,
        "intervals_m": [5000.0, 3000.0],
        "threshold_min_of_lt": 0.91,
        "easy_of_marathon": [0.82, 0.90],
        "long_of_marathon": [0.82, 0.92],
        "easy_min_s_slower_than_mp": 30,
        "long_min_s_slower_than_mp": 20,
    },
    "speed_limits_mps": [1.5, 7.0],
    "strides": {"reps": 6, "m": 100, "jog_s": 60},
    "warmup_m": 2000,
    "cooldown_m": 2000,
    "threshold_jog_s": 90,
    "intervals_jog_s": 120,
    "mp_max_km": 16,
    "mp_min_km": 3,
    "taper_mp_km": 5,
    "easy_min_km": 4.0,
    # rules v5 (1.2.2, owner's decision 4): a triathlon's normal and deload weeks plan no easy run under this
    # when fewer, longer easy runs hold the same km (_easy_run_count); every other plan and week: easy_min_km
    "tri_easy_min_km": 6.0,
    "tri_easy_weeks": ("normal", "deload"),
    "easy_max_km": 14.0,
    "easy_max_min": 74,
    "long_min_by_classifier": 75,
    "long_km_by_classifier": 15.0,
    "last_quality_days_before_race": 3,
    # v4: the quality kinds of each phase (assign_quality), by the week's index in its phase: base, the first
    # half of its weeks the first entry, the rest the second; build and peak, the entries in turn; taper and race
    # week, the first. "<role>_short" is a shorter session of that role (taper_mp_km for marathon pace; threshold
    # 1 km reps, at most 3; intervals 400 m reps, 3 to 6). A deload keeps the first kind (a base deload: the kind
    # of the normal base week before it, v7), a B week none.
    "quality_mix": {
        "base": [["strides"], ["threshold"]],
        "build": [["threshold", "mp"], ["threshold", "intervals"]],
        "peak": [["threshold", "mp"]],
        "taper": [["mp_short"]],
        "race": [["strides"]],
    },
    "feasibility": {
        "marathon": {
            "min_weeks": 8,
            "min_km0": 25,
            "min_peak_km": 50,
            "min_long_km": 28,
            "max_goal_of_lt": 0.95,
            "corrected_of_lt": 0.93,
        },
        "half": {
            "min_weeks": 6,
            "min_km0": 15,
            "min_peak_km": 30,
            "min_long_km": 16,
            "max_goal_of_lt": 1.02,
            "corrected_of_lt": 0.97,
        },
        # v4: a 10K is run near the lactate threshold (about an hour's race pace), a 5K faster
        "10k": {
            "min_weeks": 5,
            "min_km0": 12,
            "min_peak_km": 25,
            "min_long_km": 12,
            "max_goal_of_lt": 1.05,
            "corrected_of_lt": 1.00,
        },
        "5k": {
            "min_weeks": 4,
            "min_km0": 10,
            "min_peak_km": 20,
            "min_long_km": 8,
            "max_goal_of_lt": 1.10,
            "corrected_of_lt": 1.04,
        },
        "ambitious_pct": 3.0,
        "unrealistic_pct": 7.0,
    },
    # v4: a 5K, 10K or custom race's goal variants are goal_delta_share of the goal (rounded to goal_delta_round_s)
    # faster and slower; a marathon's and a half's goal_delta_s
    "what_if": {"goal_delta_s": 300, "goal_delta_share": 0.05, "goal_delta_round_s": 5, "long_shares": [0.35, 0.45]},
    # v2: planned all-sport acute:chronic workload ratio (item 12)
    "acwr": {
        "max": 1.3,
        "acute_days": 7,
        "chronic_days": 28,
        "track_tolerance": 0.15,
        "check_days_ago": [0, 14, 28],
        "min_checks": 2,
        "min_keep_of_target": 0.6,
        "cut_step": 0.05,
        # report only: warning acwr_marginal when the deciding check's gap is this close to the tolerance
        "marginal_band": 0.02,
        # a B race's estimated minutes (x the all-sport load per minute); "run": a half marathon at the
        # recorded mean run speed, this default without one
        "b_race_minutes": {"tri_full": 750, "tri_half": 330, "run": 120},
    },
    # v2: race pacing from a course's climbs (item 13)
    "race_pacing": {"uphill_slowdown_per_grade_pct": 0.03, "course_distance_tolerance": 0.05},
    # each race distance's own rules over the ones above (the marathon uses those): a half marathon grows to a
    # lower peak ceiling and its long run stops at 24 km; its race pace's sanity band reaches the fastest goal
    # its feasibility accepts (max_goal_of_lt 1.02), its slow end the marathon's (a Garmin LT that reads fast
    # puts a realistic half goal near 0.86 x LT)
    # v4: a 10K and a 5K: lower ceilings and long runs (20 and 16 km, at most 1:45 and 1:30 at the long band's
    # slow edge), a one-week taper (one taper week x0.80 when the plan has 6 weeks or more, race week x0.60),
    # the last quality session 2 days before the race (a short sharpener in race week), no long run within 14
    # days of the race above 0.80 x the peak long run, and their own quality mix and dose caps; their "mp" band
    # is the race pace (the race's own step), never a training session
    "by_distance": {
        "half": {
            "peak_ceiling": {"of_max_week": 1.2, "over_km0_km": 18},
            "max_long_km": 24.0,
            "mp_of_lt_sanity": [0.85, 1.02],
        },
        "marathon": {"max_long_km": 32.0},
        "10k": {
            "peak_ceiling": {"of_max_week": 1.2, "over_km0_km": 15},
            "max_long_km": 20.0,
            "long_max_s": 6300,
            "taper_weeks": {"n_min_2": 6},
            "taper_factor": 0.80,
            "race_week_factor": 0.60,
            "last_quality_days_before_race": 2,
            "late_long_days": 14,
            "dose_caps": {"threshold": 0.12, "intervals": 0.08, "mp": 0.20},
            "mp_of_lt_sanity": [0.92, 1.05],
            "quality_mix": {
                "base": [["strides"], ["threshold"]],
                "build": [["threshold", "intervals"]],
                "peak": [["threshold", "intervals"]],
                "taper": [["threshold_short", "intervals_short"]],
                "race": [["threshold_short"]],
            },
        },
        "5k": {
            "peak_ceiling": {"of_max_week": 1.15, "over_km0_km": 12},
            "max_long_km": 16.0,
            "long_max_s": 5400,
            "taper_weeks": {"n_min_2": 6},
            "taper_factor": 0.80,
            "race_week_factor": 0.60,
            "last_quality_days_before_race": 2,
            "late_long_days": 14,
            "dose_caps": {"threshold": 0.10, "intervals": 0.10, "mp": 0.20},
            "mp_of_lt_sanity": [0.95, 1.10],
            "quality_mix": {
                "base": [["strides"], ["threshold"]],
                "build": [["intervals", "threshold"]],
                "peak": [["intervals", "threshold"]],
                "taper": [["intervals_short", "threshold_short"]],
                "race": [["intervals_short"]],
            },
        },
    },
    # v4: a custom race distance (3 km to the marathon; an ultra is refused) takes the rules of the nearest
    # preset: up to 7.5 km the 5K's, up to 15 km the 10K's, up to 30 km the half's, else the marathon's
    "custom_distance": {
        "min_km": 3.0,
        "max_km": 42.195,
        "rules_of": [[7.5, "5k"], [15.0, "10k"], [30.0, "half"]],
        "beyond": "marathon",
    },
    # v4: the goal times check_inputs accepts, [min, max] seconds per preset; a custom distance's from these
    # paces (s/km) times its km; never above max_s (17:00:00, for the triathlons of later steps)
    "goal_time_s": {
        "5k": [600, 5400],
        "10k": [1200, 10800],
        "half": [3600, 28800],
        "marathon": [3600, 28800],
        "custom_s_per_km": [120, 1080],
        "max_s": 61200,
    },
    # v4: the shortest max_long_km input per distance (the longest is 32; the distance's own max_long_km caps it)
    "max_long_km_min": {"5k": 6.0, "10k": 8.0, "half": 10.0, "marathon": 10.0},
}
# A jog speed for distance estimates of timed recoveries when the LT speed is unknown.
FALLBACK_JOG_MPS = MetersPerSecond(2.5)
EPS_M = 1.0  # rounding slack for the invariants, in metres
# a long run yields (shorter, else none) to one easy run when the week's other km are under one and over this share of
# the week (fill_week; plan_ride's cut_long_yield_share for the rides)
LONG_YIELD_SHARE = 0.10


class PlanError(ValueError):
    """Inputs the engine cannot plan from; str() is a fixed text with code ids only."""

    __module__ = "plan_engine_core"  # log lines name it module.Class (log_privacy): the same after the engine's split


# --- small helpers --------------------------------------------------------------------------------------------


def monday(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def week1_start(today: dt.date) -> dt.date:
    """Week 1 starts on the next Monday (today when today is a Monday)."""
    return today if today.weekday() == 0 else monday(today) + dt.timedelta(days=7)


def km(meters: float) -> float:
    return round(meters / 1000.0, 1)


def shown_km(sessions: Iterable["Session"]) -> float:
    """The km of `sessions` as the answer shows them: the sum of each session's km (km(), one decimal), so a week's
    planned_km is what its sessions add up to (app test 6d: the metres were summed before rounding, so a week
    could say 0.1 km more or less than its sessions add up to)."""
    return round(math.fsum(km(s.distance) for s in sessions), 1)


def a_an(word: str) -> str:
    """`word` with its indefinite article, for the texts that name a role, kind or sport: "an intervals ride", "an
    easy swim", "an olympic triathlon B race", "an mp session", "a long run" (1.2.0 app test: "a intervals ride").
    Every article before a placeholder in a warning or invariant text goes through it (test_plan_text_lint)."""
    w = str(word)
    vowel = w[:1].lower() in "aeiou" or w.lower().startswith(("mp", "mp_"))
    return f"{'an' if vowel else 'a'} {w}"


def pace_text(speed: float) -> str:
    seconds = int(round(1000.0 / speed))
    return f"{seconds // 60}:{seconds % 60:02d}"


def band_text(band: Optional[Tuple[MetersPerSecond, MetersPerSecond]]) -> Optional[str]:
    """(low, high) m/s -> "4:20-4:35" min/km (fast first)."""
    if band is None:
        return None
    return f"{pace_text(band[1])}-{pace_text(band[0])}"


def _floor_m(meters: float, step: float = 100.0) -> Meters:
    return Meters(math.floor(meters / step + 1e-9) * step)
