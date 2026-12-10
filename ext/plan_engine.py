"""The training-plan engine (rules v7): a race plan built by fixed, versioned rules.

Pure and standard library only, like daily_status' rules: build_plan(inputs, snapshot) takes the athlete's
numbers (plan_tools reads them from Garmin) and returns the plan as a JSON-ready dict. The same inputs give
the same plan, byte for byte (content_hash). Code decides every number; a chat model only explains them.
docs/training-plan.md ("Plan rules v7") says the rules in words; RULES holds every number (the ACWR and
race-pacing rules are echoed in their blocks of the answer).

What it does (Engine v1, items 1-11 of the plan; rules v2 adds 12 and 13; v3: a cut of 12 never takes a normal
week's long run below the last normal week's; v4: a run A race at any distance from 3 km to the marathon (5k, 10k,
half, marathon or a custom distance, which takes the rules of the nearest of them), each distance with its own
long-run cap, taper, quality mix, dose caps, peak ceiling and feasibility (RULES "by_distance"); marathon and half
plans are the same as in v3):
 1. weeks Monday to Sunday up to the A-race week (week 1 starts the next Monday; week 0 is the rest of this
    week, easy runs only); phases taper / peak / base / build; a stored plan rebuilt (history=...) keeps its
    grid, its weeks that ended and today's days up to today, and plans the rest around them;
 2. weekly km: km0 = mean of the last 4 full weeks; +8% per normal week at most, on the last normal week
    as planned (min(target, what was placed); days lost to blocked dates or fixed sessions do not count);
    never above the peak ceiling max(1.3 x the biggest week of the last 8, km0 + 25 km), held once reached; a
    deload (x0.78 of the last normal week) after every 3 normal weeks, and a B-race block counts as one (the
    deload due just before it is skipped); no make-up after a reduced week; taper x0.70 and race week x0.45 of
    the peak week (as planned), the race itself not counted;
 3. long run in normal weeks <= min(max(0.50 x week km, longest run of the last 8 weeks), 3 h at the slow edge
    of its pace band, the last normal week's long run + 2 km (the first normal week after a gap: + 0), 32 km);
    reduced weeks scale it; no long run within 21 days of the A race is longer than 0.80 x the peak long run,
    so the peak long run is >= 21 days out;
 4. quality by phase with dose caps (threshold <= 10%, intervals <= 8%, marathon pace <= 20% of week km) and
    >= 80% of the week's time easy; strides stay <= 8 x 100 m so daily_status' classifier keeps them easy;
 5. pace bands as fractions of the lactate-threshold speed (no LT speed: steps without targets, "missing");
 6. placement: long run, Q1, Q2 so that no two hard-or-long days touch (fixed calendar sessions, the races
    and the next and previous weeks included), with fallbacks that each warn with dates;
 7. B races: a 4-day mini-taper (x0.6, strides only, each run <= 8 km), the race, then easy recovery (x0.5,
    6 days; 7 and a warning for a full-distance triathlon); a long run 5-13 days before a run or triathlon B
    race and the first long run after any B race <= 0.70 x the peak long run so far (0.60 after a full-distance triathlon, and
    not within 10 days of it: an easy run instead), the km taken off not made up (warning b_race_capped), and
    a held long run shorter than its week's easy runs an easy run instead;
    peak weeks inside a B block become B weeks (warning b_race_in_peak); the A taper never moves;
 8. feasibility (never raises growth to meet a goal) with corrected_goal_s;
 9. check_invariants(): every rule above checked on the finished plan;
10. what_if(): goal +-5 min and a long-run share of 0.35 and 0.45;
11. blocked dates (no run, their share of the week dropped, not spread over other days) and overrides that only move or reduce load;
12. planned all-sport ACWR (v2): each day's load = minutes x the sport's load per minute from the recent
    activity list (fixed calendar sessions count with their own sport); acute = the last 7 days, chronic =
    the last 28 days / 4, as Garmin's. While the model tracks Garmin's reported ratio within 0.15 on the
    history, a day whose planned ratio passes 1.3 has its week's runs cut: first a session shorter, the one
    whose cut is the largest share of its length first (in practice easy runs down to the easy minimum before a
    quality rep or the long run), the long run never below the last normal week's; then an easy run dropped;
    one easy run kept, 80% easy kept; never raised, never below 0.6 x its target; reduce-only overrides never
    cause a cut. A day with nothing left to cut is held and reported; otherwise (not enforced) the ratio is
    only reported, with a warning;
13. race pacing (v2): with a course, per-segment paces for the A race at the goal pace, slower on climbs
    (course_profile's climbs) and the flats faster, so the course takes the goal time.

Units: Meters, Seconds and MetersPerSecond are NewTypes, converted to km, minutes and min/km only in the
answer, so mypy catches a km/m or pace/speed mix-up.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import hashlib
import itertools
import json
import math
import re
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Literal,
    Mapping,
    NewType,
    Optional,
    Protocol,
    Sequence,
    Set,
    Tuple,
    overload,
)

import plan_sports

Meters = NewType("Meters", float)
Seconds = NewType("Seconds", float)
MetersPerSecond = NewType("MetersPerSecond", float)

RULES_VERSION = 7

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


# --- inputs ---------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class BRace:
    date: dt.date
    kind: str = "tri_half"


@dataclasses.dataclass(frozen=True)
class Override:
    """One coach-critic edit. kind is one of OVERRIDE_KINDS; the fields it uses:
    move{key, date}, swap{date, date_b}, rest{date}, easy{key}, cap_week_km{week_start, km},
    long_run_day{week_start, weekday}; since Stage 4 (the weekly review) easy{date} names the run on that day
    instead of its key, and cap_km{key or date, km} shortens an easy run, strides run or long run;
    cap_long{date or key, km} shortens one long run and nothing else in its week (the date wins over a key).
    v4 (step E): sport names the sport the edit is for (None: the plan's own); a bike plan's cap_week_km, cap_km
    and cap_long take minutes, a swim plan's m (metres), a run plan's km (plan_sport_overrides)."""

    kind: str
    key: str = ""
    date: Optional[dt.date] = None
    date_b: Optional[dt.date] = None
    week_start: Optional[dt.date] = None
    km: Optional[float] = None
    weekday: Optional[int] = None
    sport: Optional[str] = None
    minutes: Optional[float] = None
    m: Optional[float] = None

    def echo(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"kind": self.kind}
        for name in ("key", "date", "date_b", "week_start", "km", "weekday", "sport", "minutes", "m"):
            value = getattr(self, name)
            if value in (None, ""):
                continue
            if name == "weekday" and isinstance(value, int):
                value = WEEKDAYS[value]
            out[name] = value.isoformat() if isinstance(value, dt.date) else value
        return out


@dataclasses.dataclass(frozen=True)
class PlanInputs:
    race_date: dt.date
    race_distance: str = "marathon"
    goal_time_s: Optional[int] = None
    b_races: Tuple[BRace, ...] = ()
    run_days: Tuple[int, ...] = (1, 2, 3, 5, 6)
    rest_days: Tuple[int, ...] = (0, 4)
    long_run_day: int = 6
    quality_per_week: int = 2
    max_long_km: float = 32.0
    blocked_dates: Tuple[dt.date, ...] = ()
    overrides: Tuple[Override, ...] = ()
    long_share: float = 0.50
    course_id: Optional[int] = None
    easy_band_slowdown: float = 0.0  # Stage 4 (plan_review rule A4): the easy and long bands shown this much slower
    # v4: the A race's sport (run only so far) and a custom race's length in metres (race_distance "custom")
    sport: str = "run"
    distance_m: Optional[float] = None
    # v4 bike (plan_multi, plan_bike): the sports the plan schedules (empty: the race's own sport), the ride days
    # (empty: the days that are not rest days), the long-ride day (None: Saturday), quality rides a week (None: 2)
    # and the longest long ride in minutes (None: the event's own cap); each echoed only when given
    plan_sports: Tuple[str, ...] = ()
    bike_days: Tuple[int, ...] = ()
    long_ride_day: Optional[int] = None
    bike_quality: Optional[int] = None
    max_long_ride_min: Optional[float] = None
    # v4 swim (plan_swim; their defaults leave every run plan's echo unchanged):
    # the swim days, the long-swim day, the quality swims per week (0-2), the longest long swim (m), the
    # threshold pace (s per 100 m; None: estimated from the recent pool swims) and the training pool's length
    # in metres (25.0, 50.0 or 22.86 for 25 yd; None: the most common pool of the recent swims, else 25 m)
    swim_days: Tuple[int, ...] = (1, 3, 5, 6)
    long_swim_day: int = 6
    swim_quality: int = 2
    max_long_swim_m: float = 4200.0
    swim_threshold_s: Optional[float] = None
    pool_length_m: Optional[float] = None
    # v4 triathlon (step D, sport "tri"; plan_multi, plan_tri): a preset (sprint, olympic, 70.3, full) or custom
    # legs in metres (swim, bike, run), and the brick's weekday (None: the long ride's day); echoed only when given
    tri_preset: Optional[str] = None
    legs_m: Optional[Tuple[float, float, float]] = None
    brick_day: Optional[int] = None
    # 1.2 (plan_multi, review F5): in a plan of several sports, the sports ("run", "swim") whose quality count the
    # athlete gave. A count equal to a sport-alone default (quality_per_week 2, swim_quality 2) is then kept, not
    # read as "not given" and replaced by the coordinator's default; empty in a plan of one sport, echoed only
    # when given
    quality_given: Tuple[str, ...] = ()
    # 1.2 (verifier of final6, F6): long_swim_day was given (by the tools, or a stored echo that lists it). Only a
    # given Sunday needs it: Sunday is the default, and any other day is given (__post_init__ sets it). A given
    # Sunday that is not a swim day warns long_swim_day_not_a_swim_day, the default only an assumption; the echo
    # then lists long_swim_day "sun"
    long_swim_day_given: bool = False
    # 1.2.2 fitness plan (plan_fitness): goal "fitness" is a plan with no race, a block of weeks that grows toward
    # target_hours a week over the planned sports (sport_hours: the athlete's own split, (sport, hours) pairs);
    # race_date is then only the block's horizon (plan_fitness.horizon), never a race, and the echo has no race
    # field. The default "race" leaves every race plan's echo unchanged
    goal: str = "race"
    target_hours: Optional[float] = None
    sport_hours: Tuple[Tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        if self.long_swim_day != 6 and not self.long_swim_day_given:
            object.__setattr__(self, "long_swim_day_given", True)

    @property
    def sports(self) -> Tuple[str, ...]:
        """The sports the plan schedules: plan_sports, or the race's own sport (all three for a triathlon)."""
        if self.plan_sports:
            return self.plan_sports
        return ("swim", "bike", "run") if self.sport == "tri" else (self.sport,)

    @property
    def race_m(self) -> Meters:
        """The A race's length in metres: the preset's, or distance_m for a custom distance."""
        if self.race_distance == "custom":
            return Meters(float(self.distance_m or 0.0))
        return DISTANCES[self.race_distance]

    @property
    def rules_distance(self) -> str:
        """The preset whose rules the plan follows (RULES "by_distance", "feasibility"): race_distance itself, or
        for a custom distance the nearest preset (RULES "custom_distance")."""
        if self.race_distance != "custom":
            return self.race_distance
        cd = RULES["custom_distance"]
        race_km = float(self.race_m) / 1000.0
        return next((str(name) for limit, name in cd["rules_of"] if race_km <= float(limit)), str(cd["beyond"]))

    def echo(self) -> Dict[str, Any]:
        """The inputs as JSON (hashed into content_hash); course_id, easy_band_slowdown, sport and distance_m only
        when given (not the default), so the plans of earlier inputs keep their hash."""
        out: Dict[str, Any] = {
            "race_date": self.race_date.isoformat(),
            "race_distance": self.race_distance,
            "goal_time_s": self.goal_time_s,
            "b_races": [{"date": b.date.isoformat(), "kind": b.kind} for b in self.b_races],
            "run_days": [WEEKDAYS[d] for d in sorted(set(self.run_days))],
            "rest_days": [WEEKDAYS[d] for d in sorted(set(self.rest_days))],
            "long_run_day": WEEKDAYS[self.long_run_day],
            "quality_per_week": self.quality_per_week,
            "max_long_km": self.max_long_km,
            "blocked_dates": sorted(d.isoformat() for d in set(self.blocked_dates)),
            "overrides": [o.echo() for o in self.overrides],
            "long_share": self.long_share,
        }
        if self.course_id is not None:
            out["course_id"] = self.course_id
        if self.easy_band_slowdown:
            out["easy_band_slowdown"] = self.easy_band_slowdown
        if self.sport != "run":
            out["sport"] = self.sport
        if self.distance_m is not None:
            out["distance_m"] = self.distance_m
        if self.plan_sports:
            out["plan_sports"] = list(self.plan_sports)
        if self.bike_days:
            out["bike_days"] = [WEEKDAYS[d] for d in sorted(set(self.bike_days))]
        if self.long_ride_day is not None:
            out["long_ride_day"] = WEEKDAYS[self.long_ride_day]
        if self.bike_quality is not None:
            out["bike_quality"] = self.bike_quality
        if self.max_long_ride_min is not None:
            out["max_long_ride_min"] = self.max_long_ride_min
        out.update(self._swim_echo())
        if self.tri_preset is not None:
            out["tri_preset"] = self.tri_preset
        if self.legs_m is not None:
            out["legs_m"] = [float(x) for x in self.legs_m]
        if self.brick_day is not None:
            out["brick_day"] = WEEKDAYS[self.brick_day]
        if self.quality_given:
            out["quality_given"] = sorted(set(self.quality_given))
        if self.goal != "race":  # 1.2.2: a fitness plan's echo has its own fields and no race field
            return _planner("fitness").echo(self, out)
        return out

    def _swim_echo(self) -> Dict[str, Any]:
        """v4 (step C): the swim inputs that are not their defaults."""
        out: Dict[str, Any] = {}
        if self.swim_days != (1, 3, 5, 6):
            out["swim_days"] = [WEEKDAYS[d] for d in sorted(set(self.swim_days))]
        if self.long_swim_day_given:  # any day but Sunday, or a Sunday the athlete gave
            out["long_swim_day"] = WEEKDAYS[self.long_swim_day]
        if self.swim_quality != 2 or "swim" in self.quality_given:
            out["swim_quality"] = self.swim_quality
        if self.max_long_swim_m != 4200.0:
            out["max_long_swim_m"] = self.max_long_swim_m
        if self.swim_threshold_s is not None:
            out["swim_threshold_s"] = self.swim_threshold_s
        if self.pool_length_m is not None:
            out["pool_length_m"] = self.pool_length_m
        return out


@dataclasses.dataclass(frozen=True)
class FixedSession:
    """A session already on the calendar that is not the plan's own (TrainingPeaks, the coach, by hand)."""

    date: dt.date
    sport: str = "run"
    hard: bool = False
    long: bool = False
    minutes: Optional[float] = None  # the workout's estimated duration (None: the sport's mean session)
    # v4 multisport (plan_multi): a session of another sport the plan itself schedules, handed to the planner
    # placing after it. It is the plan's own: its load counts from the plan's weeks, not as a calendar session.
    own: bool = False
    # 1.2.0 app test (1.5): the workout's estimated distance (None: unknown), which a calendar long session is
    # also judged by (calendar_stand_ins), and what decided `hard` ("steps" or "name"; "" when not classified)
    km: Optional[float] = None
    basis: str = ""


@dataclasses.dataclass(frozen=True)
class ActivityLoad:
    """One recorded activity of the recent activity list: its day, sport group, duration and Garmin's
    training load (the planned-load model's per-sport load per minute comes from these)."""

    date: dt.date
    sport: str
    seconds: Seconds
    load: float
    meters: Meters = Meters(0.0)


@dataclasses.dataclass(frozen=True)
class SwimActivity:
    """v4 (step C): one recorded swim of the recent activity list (plan_swim reads its volume, threshold pace and
    pool from these): its day, metres, moving seconds, whether it was in a pool (lap swimming; else open water)
    and the pool's length in metres (None: not a pool swim or not recorded)."""

    date: dt.date
    meters: float
    moving_s: float
    pool: bool = True
    pool_length_m: Optional[float] = None


@dataclasses.dataclass(frozen=True)
class GarminLoad:
    """Garmin's reported acute and chronic training load on one day (its training status)."""

    date: dt.date
    acute: float
    chronic: float


@dataclasses.dataclass(frozen=True)
class Climb:
    start_m: Meters
    end_m: Meters
    gain_m: Meters


@dataclasses.dataclass(frozen=True)
class Course:
    """A race course as course_profile.analyze_course reads it: its length and climbs (no names)."""

    distance_m: Meters
    climbs: Tuple[Climb, ...] = ()


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """The athlete's numbers on `today` (plan_tools.fetch_snapshot reads them from Garmin)."""

    today: dt.date
    week_m: Tuple[Meters, ...] = ()  # run distance of the last full weeks, oldest first
    week_runs: Tuple[int, ...] = ()
    longest_run_8w_m: Optional[Meters] = None
    lt_speed_mps: Optional[MetersPerSecond] = None
    vo2max: Optional[float] = None
    prediction_s: Tuple[Tuple[str, int], ...] = ()  # (distance, seconds): Garmin's race predictions
    acwr: Optional[float] = None
    fixed: Tuple[FixedSession, ...] = ()
    activity_load: Tuple[ActivityLoad, ...] = ()  # every sport, the history weeks up to today
    garmin_load: Tuple[GarminLoad, ...] = ()  # Garmin's acute/chronic on the check days
    course: Optional[Course] = None  # the A race's course (plan_preview course_id)
    # v4 bike (read only when a plan schedules rides): ride seconds of the last full weeks (oldest first), rides
    # per week, the longest ride of the last 8 weeks (s), the cycling FTP (W) and the cycling threshold heart rate
    # (bpm) or whether cycling heart-rate zones are set (the watch's own zones are the targets then)
    bike_week_s: Tuple[Seconds, ...] = ()
    bike_week_rides: Tuple[int, ...] = ()
    longest_ride_8w_s: Optional[Seconds] = None
    ftp_w: Optional[int] = None
    bike_lthr: Optional[int] = None
    bike_hr_zones: bool = False
    swims: Tuple[SwimActivity, ...] = ()  # v4 (step C): every recorded swim, the history weeks up to today

    def prediction(self, distance: str) -> Optional[int]:
        return next((s for d, s in self.prediction_s if d == distance), None)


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


# --- steps and sessions ---------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Step:
    """One workout step: kind warmup | interval | recovery | cooldown | repeat. end distance | time; value in
    metres or seconds. band names the pace band of its target (None: no target). A repeat holds children."""

    kind: str
    end: str = "distance"
    value: float = 0.0
    band: Optional[str] = None
    times: int = 1
    children: Tuple["Step", ...] = ()


@dataclasses.dataclass
class Session:
    key: str
    date: dt.date
    role: str
    distance: Meters
    steps: Tuple[Step, ...] = ()
    note: str = ""
    advice: str = ""  # a fixed server text for the athlete (rule 7), the session's "note" in the answer
    # an existing plan rebuilt (build_plan(history=...)): the stored version's session JSON of a day up to today,
    # answered as it is (history: never planned, moved or cut again)
    raw: Optional[Dict[str, Any]] = None
    # v4: the session's sport (plan_sports.SPORTS); written in the answer only when it is not a run
    sport: str = "run"

    @property
    def history(self) -> bool:
        return self.raw is not None

    @property
    def hard_or_long(self) -> bool:
        return self.role in HARD_ROLES

    @property
    def is_run(self) -> bool:
        return self.sport == "run" and self.role not in ("b_race",)

    @property
    def counts(self) -> bool:
        """Counted in the week's km (the races are not)."""
        return self.role not in ("race", "b_race")


class Paces:
    """The pace bands of one plan: fractions of the LT speed, marathon pace from the goal or the prediction,
    and the intervals and threshold bands from Garmin's 5K/10K predictions when there are some (anchored)."""

    def __init__(
        self,
        lt: Optional[MetersPerSecond],
        mp: Optional[MetersPerSecond],
        rules: Mapping[str, Any],
        easy_slowdown: float = 0.0,
        anchored: Optional[Mapping[str, Tuple[float, float]]] = None,
        mp_estimate: Optional[float] = None,
    ):
        self.lt = lt
        self.mp = mp
        # a race-pace speed for time estimates only (never a pace target): feasibility's corrected goal, set by
        # context(); hard_seconds() times MP work with it when there is no MP (no goal and no prediction)
        self.mp_estimate = mp_estimate
        self.rules = rules
        self.easy_slowdown = easy_slowdown  # the easy and long bands this share slower (Stage 4, rule A4)
        self.anchored: Dict[str, Tuple[float, float]] = dict(anchored or {})  # anchored_bands()
        # how the structure text names the "mp" band: a marathon's marathon pace; any other race's race pace
        # (context() sets it; a 5K, 10K, half or triathlon run trains and races at its own race pace, not a
        # marathon's: 1.2.0 app test, "mp" in a 10K's race step)
        self.mp_label = "mp"
        lo, hi = rules["speed_limits_mps"]
        self.limits = (float(lo), float(hi))

    def band(self, name: Optional[str]) -> Optional[Tuple[MetersPerSecond, MetersPerSecond]]:
        """The band in m/s (3 decimals), or None: no LT speed or MP, or outside speed_limits_mps (see
        out_of_limits())."""
        raw = self.raw_band(name)
        if raw is None or raw[0] < self.limits[0] or raw[1] > self.limits[1]:
            return None
        return MetersPerSecond(round(raw[0], 3)), MetersPerSecond(round(raw[1], 3))

    def out_of_limits(self, name: Optional[str]) -> bool:
        """The band is known but outside speed_limits_mps, so its steps carry no pace target."""
        raw = self.raw_band(name)
        return raw is not None and (raw[0] < self.limits[0] or raw[1] > self.limits[1])

    def raw_band(self, name: Optional[str]) -> Optional[Tuple[float, float]]:
        """The band before the speed limits; None without an LT speed (or MP for "mp")."""
        if name is None or self.lt is None:
            return None
        if name in self.anchored:
            low, high = self.anchored[name]
        elif name == "mp":
            if self.mp is None:
                return None
            w = float(self.rules["mp_band"])
            low, high = self.mp * (1 - w), self.mp * (1 + w)
        else:
            f_lo, f_hi = self.rules["bands_of_lt"][name]
            low, high = self.lt * f_lo, self.lt * f_hi
        if name in ("easy", "long"):
            if self.mp is not None:  # the fast end at least easy/long_min_s_slower_than_mp s/km slower than MP
                gap = float(self.rules["pace_anchors"][f"{name}_min_s_slower_than_mp"])
                cap = 1000.0 / (1000.0 / self.mp + gap)
                if high > cap:
                    low, high = min(low, cap * low / high), cap
            if self.easy_slowdown:
                low, high = low * (1 - self.easy_slowdown), high * (1 - self.easy_slowdown)
        return float(low), float(high)

    def mid(self, name: Optional[str]) -> Optional[MetersPerSecond]:
        b = self.band(name)
        return None if b is None else MetersPerSecond((b[0] + b[1]) / 2)

    def jog(self) -> MetersPerSecond:
        return self.mid("easy") or FALLBACK_JOG_MPS


def step_distance(step: Step, paces: Paces) -> Meters:
    if step.kind == "repeat":
        return Meters(step.times * sum(step_distance(c, paces) for c in step.children))
    if step.end == "distance":
        return Meters(step.value)
    return Meters(step.value * (paces.mid(step.band) or paces.jog()))


def step_seconds(step: Step, paces: Paces) -> Optional[Seconds]:
    """Estimated time at the band's middle; None without the LT speed."""
    if step.kind == "repeat":
        parts = [step_seconds(c, paces) for c in step.children]
        if any(p is None for p in parts):
            return None
        return Seconds(step.times * sum(p for p in parts if p is not None))
    if step.end == "time":
        return Seconds(step.value)
    speed = paces.mid(step.band or "easy")
    return None if speed is None else Seconds(step.value / speed)


def session_seconds(s: Session, paces: Paces) -> Optional[Seconds]:
    parts = [step_seconds(st, paces) for st in s.steps]
    if not parts or any(p is None for p in parts):
        return None
    return Seconds(sum(p for p in parts if p is not None))


def _estimated_seconds(st: Step, paces: Paces) -> Optional[Seconds]:
    """step_seconds(), and for a distance step whose band has no pace target its time at the middle of the band
    before the speed limits (a band outside them), or, for marathon-pace work without an MP (no goal, no
    prediction), at paces.mp_estimate (else the marathon's corrected goal, 0.93 x LT): so a session's work and
    its total are both in seconds. None without an LT speed."""
    secs = step_seconds(st, paces)
    if secs is None and st.end == "distance" and paces.lt is not None:
        raw = paces.raw_band(st.band or "easy")
        speed = (raw[0] + raw[1]) / 2 if raw is not None else None
        if speed is None and st.band == "mp":
            speed = paces.mp_estimate or paces.lt * float(paces.rules["feasibility"]["marathon"]["corrected_of_lt"])
        if speed:
            secs = Seconds(st.value / speed)
    return secs


def hard_seconds(s: Session, paces: Paces) -> Tuple[float, float]:
    """(seconds at quality pace, total seconds) of a session: the interval steps of a quality role count. Both
    in metres instead when there is no LT speed (no time can be estimated)."""

    def walk(steps: Iterable[Step], times: int) -> Tuple[float, float]:
        hard = total = 0.0
        for st in steps:
            if st.kind == "repeat":
                h, t = walk(st.children, times * st.times)
            else:
                secs = _estimated_seconds(st, paces)
                t = float(secs if secs is not None else step_distance(st, paces)) * times
                h = t if st.kind == "interval" and st.band in ("threshold", "intervals", "mp") else 0.0
            hard += h
            total += t
        return hard, total

    if paces.lt is None:  # by distance when no time can be estimated

        def walk_m(steps: Iterable[Step], times: int) -> Tuple[float, float]:
            hard = total = 0.0
            for st in steps:
                if st.kind == "repeat":
                    h, t = walk_m(st.children, times * st.times)
                else:
                    t = float(step_distance(st, paces)) * times
                    h = t if st.kind == "interval" and s.role in QUALITY_ROLES else 0.0
                hard += h
                total += t
            return hard, total

        return walk_m(s.steps, 1)
    return walk(s.steps, 1)


def easy_steps(distance: Meters) -> Tuple[Step, ...]:
    return (Step("interval", "distance", float(distance), "easy"),)


def long_steps(distance: Meters) -> Tuple[Step, ...]:
    return (Step("interval", "distance", float(distance), "long"),)


def strides_steps(distance: Meters, rules: Mapping[str, Any], paces: Paces) -> Tuple[Step, ...]:
    sr = rules["strides"]
    reps = Step(
        "repeat",
        times=int(sr["reps"]),
        children=(
            Step("interval", "distance", float(sr["m"]), "strides"),
            Step("recovery", "time", float(sr["jog_s"]), None),
        ),
    )
    rest = Meters(max(1000.0, float(distance) - step_distance(reps, paces)))
    return (Step("interval", "distance", float(_floor_m(rest)), "easy"), reps)


def quality_steps(role: str, work: Meters, rep: Meters, rules: Mapping[str, Any]) -> Tuple[Step, ...]:
    warm = Step("warmup", "distance", float(rules["warmup_m"]), "easy")
    cool = Step("cooldown", "distance", float(rules["cooldown_m"]), "easy")
    if role == "mp":
        return (warm, Step("interval", "distance", float(work), "mp"), cool)
    jog = float(rules["threshold_jog_s"] if role == "threshold" else rules["intervals_jog_s"])
    times = max(1, int(round(work / rep)))
    if times == 1:
        return (warm, Step("interval", "distance", float(rep), role), cool)
    return (
        warm,
        Step(
            "repeat",
            times=times,
            children=(Step("interval", "distance", float(rep), role), Step("recovery", "time", jog, None)),
        ),
        cool,
    )


def quality_work(
    role: str, target: Meters, rules: Mapping[str, Any], short: bool = False
) -> Optional[Tuple[Meters, Meters]]:
    """(work, rep length) for a quality session in a week of `target` metres, inside the dose caps; None
    when the week is too small for it. short ("<role>_short", a taper or race-week session): marathon pace at most
    taper_mp_km; threshold in 1 km reps, at most 3; intervals in 400 m reps, 3 to 6."""
    cap = target * float(rules["dose_caps"][role])
    if role == "threshold":
        rep = Meters(2000.0) if cap >= 4000 and not short else Meters(1000.0)
        reps = min(3 if short else 5, int(cap // rep))
        return (Meters(reps * rep), rep) if reps >= 1 else None
    if role == "intervals":
        for rep_m, lo, hi in ((400.0, 3, 6),) if short else ((1000.0, 3, 8), (400.0, 3, 10)):
            reps = int(cap // rep_m)
            if reps >= lo:
                return Meters(min(reps, hi) * rep_m), Meters(rep_m)
        return None
    top = float(rules["taper_mp_km"] if short else rules["mp_max_km"]) * 1000
    work = Meters(min(top, math.floor(cap / 1000.0) * 1000.0))
    return (work, work) if work >= float(rules["mp_min_km"]) * 1000 else None


SESSION_SLOTS = plan_sports.SESSION_SLOTS


def session_key(day: dt.date, slot: str = "run") -> str:
    """A session's key: the day the plan places it and its slot, "YYYYMMDD-run" (a run), "-race" (the A race) or
    "-b" (a B race); v4 adds "-bike", "-swim" and "-brick" (the run of a brick) for the multisport plans of later
    steps (plan_sports.SESSION_SLOTS; plan_store.SESSION_KEY_RE). A run plan has at most one session a day
    (one_run_per_day; no run on a race day), so the key is unique, and it does not depend on today: a plan
    rebuilt on a later day gives the same planned session the same key, and the stored rows, links and feedback (matched by key) still name the same
    session. An override that moves a session keeps its key (the day it was planned on)."""
    if slot not in SESSION_SLOTS:
        raise ValueError("plan_engine: unknown session slot")
    return f"{day.strftime('%Y%m%d')}-{slot}"


def make_session(
    key: str,
    date: dt.date,
    role: str,
    distance: Meters,
    paces: Paces,
    rules: Mapping[str, Any],
    work: Optional[Tuple[Meters, Meters]] = None,
) -> Session:
    if role == "long":
        steps = long_steps(distance)
    elif role == "strides":
        steps = strides_steps(distance, rules, paces)
    elif role in QUALITY_ROLES and work is not None:
        steps = quality_steps(role, work[0], work[1], rules)
    else:
        steps = easy_steps(distance)
    s = Session(key, date, role, distance, steps)
    s.distance = Meters(round(sum(step_distance(st, paces) for st in steps), 0))
    return s


# --- multisport: one sport's weekly volume (v4) ---------------------------------------------------------------
# The shared weekly-volume pieces of the sports the run planner does not plan: SportWeek (Week.volumes) and
# assign_targets_for (the one weekly-volume chain of plan_swim's swims and plan_multi's rides).


@dataclasses.dataclass
class SportWeek:
    """v4: one week's volume of a sport other than the run planner's (plan_multi), in the sport's unit
    (plan_sports: "s" for a bike, "m" for a swim): the target, the long session's target, the long session the
    step counts from (normal week) or it scales (reduced week), and the base the next weeks grow from.
    review_cap, review_from: plan_review's accepted cap of the week in the review's unit (minutes for a ride,
    metres for a swim) and the review day: a rebuilt plan cuts the week's days after it to the cap
    (plan_sport_overrides.apply_review_cap), as Week.review_cap does for the runs.
    credit (1.2.0 app test): volume the week counts as placed though it is not (rule 2, no shortfall), as the
    run counts a calendar week's capacity: the share of the sport's days of the week the calendar took (a blocked
    date, a fixed session of the sport, a day on or before the day the plan opens) and a leftover under the
    sport's shortest session with a day of the sport still free. Without it one week the calendar emptied, or one
    leftover too small for another session, held every later week at what that week placed (its one long ride
    and nothing else, week after week)."""

    unit: str = "m"
    target: float = 0.0
    long_target: float = 0.0
    long_ref: float = 0.0
    base: float = 0.0
    review_cap: Optional[float] = None
    review_from: Optional[dt.date] = None
    credit: float = 0.0
    # D-cal (1.2.0 app test 1.5): the long target a long calendar session of the sport stands in for (part of
    # credit for a ride; the load cap's floor is min_keep_of_target x the target less it)
    cal_credit: float = 0.0
    # L1: what the week counts as placed for the chain but did not place or credit (the swims' metres the long swim
    # holds back): not what a deload after it stays under
    withheld: float = 0.0


def assign_targets_for(
    spec: plan_sports.SportSpec,
    weeks: Sequence["Week"],
    rules: Mapping[str, Any],
    *,
    start: float,
    ceiling: float,
    longest: float,
    race_date: dt.date,
    long_day: Callable[["Week"], dt.date],
    long_limit: Callable[["Week", float, float], float],
    window_factor: Callable[[dt.date], Optional[float]],
    place: Callable[["Week"], Tuple[float, int, float]],
    late_days: int,
    late_of_peak: float,
    new_step: Optional[float] = None,
    rounding: float = 100.0,
    round_target: Optional[Callable[[float], float]] = None,
    round_long: Optional[Callable[[float], float]] = None,
    late_cap: Optional[Callable[["Week"], Optional[float]]] = None,
    on_capped: Optional[Callable[["Week"], None]] = None,
    floor: float = 0.0,
    week_ceiling: Optional[Callable[["Week"], float]] = None,
) -> Optional[dt.date]:
    """Rule 2's weekly volumes and rule 3's long-session targets for one sport (Week.volumes[spec.sport]), with
    the same growth, deload, B-week, taper and race-week factors as the run's (assign_targets): a normal week
    grows from the last normal week's base by growth_max (a new sport: by new_step instead), never above
    `ceiling`; a deload x deload_factor of it, a B week by its days' window factors, the taper and race week of
    the peak (the race week pro rata to its days before the race, no long session). long_limit(week, target,
    step_ref) caps a normal week's long session; a reduced week scales the peak long session so far; within
    late_days of the race no long session above late_of_peak x the peak one. place(week) fills the week and
    gives (the volume it counts as placed, its sessions, its long session or 0). Returns the first week the
    ceiling held, or None.

    The one generic chain of every sport but the run (plan_swim, plan_bike through plan_multi). Hooks for a
    sport whose numbers round differently: round_target and round_long (default: down to `rounding` metres for
    a sport counted in metres, to the second otherwise), late_cap(week) (the late-long limit of the week, in
    place of late_of_peak x the peak long session; place() then gives 0 for a long session that must not move
    the step) and on_capped(week) (called on the first week the ceiling holds).

    floor (1.2.0 app test): rule 2's floor of the run (base_floor): a normal week's base is never under `floor`
    (at most the week's own target), so one week the calendar or a fallback emptied does not hold every later
    week far under the athlete's recent volume. The sports pass base_floor_of_km0 x their start.

    week_ceiling(week) (1.2.0 live test B4): a normal week's own ceiling under `ceiling` (a triathlon's ramp from
    the start to the peak, MultiLayout.week_ceiling), never under the last normal week's base, so the build
    spreads over the base and build weeks instead of reaching the peak in the first weeks and holding it."""
    growth = 1 + float(rules["growth_max"])
    last, peak, last_long, peak_long = float(start), 0.0, float(longest), 0.0
    capped: Optional[dt.date] = None
    # L1 (1.2.0 decision): what the week before placed and counts (place's `got`: the sessions and their credit,
    # the calendar's and the blocked days' share) when it was a normal week, else None; a deload stays under it
    prev_got: Optional[float] = None

    def rounded(value: float) -> float:
        return float(_floor_m(value, rounding)) if spec.unit == "m" else float(round(value))

    r_target = round_target or rounded
    r_long = round_long or rounded
    for w in weeks:
        sw = w.volumes.setdefault(spec.sport, SportWeek(unit=spec.unit))
        ref_long = peak_long if peak_long > 0 else float(long_limit(w, last, last_long))
        if late_cap is not None:
            late, cap_late = False, late_cap(w)
        else:
            late = (race_date - long_day(w)).days < late_days
            top = peak_long if peak_long > 0 else max(last_long, float(longest))
            cap_late = top * late_of_peak if late and top > 0 else None
        sw.long_ref = last_long if w.kind == "normal" else ref_long
        if w.kind == "normal":
            target = last + float(new_step) if new_step else last * growth
            over = target > ceiling
            if over:
                target = ceiling
            if week_ceiling is not None and not w.history:
                target = min(target, max(last, float(week_ceiling(w))))
            # 1.2.0 final review V2-3: the ceiling holds the first week whose target (after the ramp) is the
            # ceiling, not the first week growth alone would pass it (the ramp may hold that week far under it)
            if over and target >= ceiling - 1e-6 and capped is None:
                if on_capped is not None:
                    on_capped(w)
                capped = w.start
            target = r_target(target)
            long_t = float(long_limit(w, target, last_long))
        elif w.kind == "deload":
            w.factor = float(rules["deload_factor"])
            target, long_t = last * w.factor, ref_long * w.factor
            if prev_got is not None and not w.history:  # L1: lower than the normal week before it as placed
                target = min(target, max(0.0, prev_got - float(rounding)))
        elif w.kind == "b_race":
            factors = [window_factor(d) for d in w.days()]
            w.factor = sum(1.0 if f is None else f for f in factors) / 7.0
            target, long_t = last * w.factor, ref_long * w.factor
        elif w.kind == "taper":
            w.factor = float(rules["taper_factor"])
            target, long_t = (peak or last) * w.factor, ref_long * w.factor
        else:  # race week: pro rata to its days before the race, no long session
            w.factor = float(rules["race_week_factor"])
            target, long_t = (peak or last) * w.factor * (race_date - w.start).days / 7.0, 0.0
        long_t = min(long_t, target)
        if cap_late is not None:
            long_t = min(long_t, cap_late)
        sw.target, sw.long_target = r_target(target), r_long(long_t)
        got, n_got, placed_long = place(w)
        prev_got = float(got) - float(sw.withheld) if w.kind == "normal" else None
        if w.kind == "normal":
            if not (w.history and sw.base > 0):
                sw.base = sw.target if got >= sw.target - rounding * max(1, n_got) else min(sw.target, got)
                sw.base = max(sw.base, min(sw.target, float(floor)))
            last = sw.base
            peak = max(peak, sw.base)
            if placed_long > 0 and not late:
                last_long = placed_long
                peak_long = max(peak_long, placed_long)
    return capped


# --- the plan's skeleton: weeks, phases, B windows ------------------------------------------------------------


@dataclasses.dataclass
class Week:
    number: int
    start: dt.date
    phase: str  # base, build, peak, taper, race, b_race
    kind: str  # normal, deload, b_race, taper, race, week0
    target: Meters = Meters(0.0)
    long_target: Meters = Meters(0.0)
    # its long-run target as it would be without rule 3's gap (no step after a gap week; a reduced week: its
    # factor of the peak long run without the gap): rule 7's cut counts from it, so a blocked date that lowers a
    # long run rule 7 holds anyway raises no week
    long_full: Meters = Meters(0.0)
    factor: float = 1.0
    long_ref: Meters = Meters(
        0.0
    )  # normal week: the longest long run before it (the 2 km step); reduced week: the long run it scales
    base: Meters = Meters(0.0)  # normal week: the km the next weeks grow from (assign_targets)
    # normal week whose base rule 2's floor lifted: the base before it, what the reduced weeks scale (None: base)
    base_placed: Optional[Meters] = None
    acwr_from: Tuple[float, int] = (0.0, 0)  # (metres, sessions) before an ACWR cut (item 12), 0 without one
    acwr_held: bool = False  # item 12: a ratio stays above the cap and nothing is left to cut
    # item 12: what the cuts changed, key -> [role, metres before, metres now (0: dropped), date], and the first
    # (day, ratio) above the cap that made the week cut
    acwr_ops: Dict[str, List[Any]] = dataclasses.field(default_factory=dict)
    acwr_first: Optional[Tuple[dt.date, float]] = None
    b_cut: float = 0.0  # rule 7: metres a B-race long-run limit took off (not made up, no shortfall)
    # normal week of a multisport plan (release review RL-4): the metres its quality runs are shorter than the easy
    # runs their days would hold, counted toward its base as placed (quality_credit), never toward what deloads scale
    q_credit: float = 0.0
    # D-cal (1.2.0 app test 1.5): the long target the calendar's long run stands in for (no easy run takes it; the
    # load cap's floor is min_keep_of_target x the target less it)
    cal_credit: float = 0.0
    quality: Tuple[str, ...] = ()
    sessions: List[Session] = dataclasses.field(default_factory=list)
    # an existing plan rebuilt: a week that ended by today, the stored version's (raw: its JSON, answered as it
    # is); base_known: its base came with the stored plan (plan_basis), so the weeks after it grow from it
    history: bool = False
    raw: Optional[Dict[str, Any]] = None
    base_known: bool = False
    # plan_review's accepted cap of this week (plan_basis "cap_m", the days after "cap_from" cut to it): a rebuilt
    # week keeps it, and review_cut (the metres it took off) counts as planned, so the weeks after grow from the
    # week at its cut size
    review_cap: Optional[Meters] = None
    review_from: Optional[dt.date] = None
    # rules v5 (owner's decision 4): the easy runs a triathlon's week plans fewer than its free run days and km
    # would hold at the easy minimum (_easy_run_count; 0: none), for the warning fewer_run_days
    easy_runs_fewer: int = 0
    # rules v7 (1.2.4): the free run days of a week left without an easy run because its easy km split over them
    # would be under the easy minimum (fill_week; 0: none), for the warning fewer_run_days of every plan with runs
    # (a triathlon's one names them beside easy_runs_fewer's, plan_multi.fewer_run_days)
    easy_runs_merged: int = 0
    # rule 11: the easy and strides runs a blocked date took off this week, (date, role, metres), as the same
    # week without blocked dates has them (fill_week), for the warning blocked_run_dropped
    blocked_lost: List[Tuple[dt.date, str, float]] = dataclasses.field(default_factory=list)
    # the same week without blocked dates as filled (fill_week), and what the load cap would leave of each run
    # of blocked_lost there when it would cut it: its metres, 0.0 for a run it would drop (_lost_after_cap)
    blocked_dry: Optional[List["Session"]] = None
    blocked_capped: Dict[dt.date, float] = dataclasses.field(default_factory=dict)
    # rule 11: how the week's layout changed around a quality run of blocked_lost dropped with q2_dropped, by that
    # run's date (_quality_moves), said after it in blocked_run_dropped
    blocked_moves: Dict[dt.date, str] = dataclasses.field(default_factory=dict)
    review_cut: float = 0.0
    # v4: the other sports' volumes (plan_multi), sport -> SportWeek; written as "sports" only when not empty
    volumes: Dict[str, "SportWeek"] = dataclasses.field(default_factory=dict)

    @property
    def end(self) -> dt.date:
        return self.start + dt.timedelta(days=6)

    def days(self) -> List[dt.date]:
        return [self.start + dt.timedelta(days=i) for i in range(7)]

    @property
    def reduced(self) -> bool:
        return self.kind != "normal"


def phase_counts(n: int, rules: Mapping[str, Any] = RULES) -> Dict[str, int]:
    taper = 2 if n >= int(rules["taper_weeks"]["n_min_2"]) else 1
    peak = 2 if n >= int(rules["peak_weeks"]["n_min_2"]) else (1 if n >= int(rules["peak_weeks"]["n_min_1"]) else 0)
    rest = max(0, n - taper - peak)
    base = int(rest * float(rules["base_share_of_rest"]) + 0.5)
    return {"base": base, "build": rest - base, "peak": peak, "taper": taper}


@dataclasses.dataclass(frozen=True)
class BWindow:
    race: BRace
    mini: Tuple[dt.date, ...]
    recovery: Tuple[dt.date, ...]

    def factor(self, day: dt.date, rules: Mapping[str, Any]) -> Optional[float]:
        if day == self.race.date:
            return 0.0
        if day in self.mini:
            return float(rules["b_mini_factor"])
        if day in self.recovery:
            return float(rules["b_recovery_factor"])
        return None

    def days(self) -> Tuple[dt.date, ...]:
        return self.mini + (self.race.date,) + self.recovery


def b_windows(
    inputs: PlanInputs, first: dt.date, rules: Mapping[str, Any]
) -> Tuple[List[BWindow], List[Dict[str, Any]]]:
    out, warnings = [], []
    for b in sorted(inputs.b_races, key=lambda r: r.date):
        # only a B race in the A-race week itself (or before week 1) is not planned around; one in the taper
        # week is (its window may reach into the race week; the A taper does not move: b_race_in_taper)
        if not first <= b.date < monday(inputs.race_date):
            warnings.append(
                {
                    "id": "b_race_ignored",
                    "dates": [b.date.isoformat()],
                    "detail": "a B race before week 1 or in the A-race week is not planned around",
                }
            )
            continue
        if not any(b_race_blocks(b.kind, sport) for sport in inputs.sports):  # v4 (step E): D5
            warnings.append(
                {
                    "id": "b_race_other_sport",
                    "dates": [b.date.isoformat()],
                    "detail": f"{a_an(B_KIND_TEXT.get(b.kind, b.kind))} B race does not change the "
                    f"{'/'.join(inputs.sports)} sessions: a swim race shapes only the swims, a "
                    f"run, bike or triathlon race the runs and rides; it is not planned around, "
                    f"so block its date (blocked_dates) to keep that day free",
                }
            )
            continue
        mini_days = (rules.get("b_race_v4") or {}).get("mini_taper_days", {}).get(b.kind, rules["b_mini_taper_days"])
        mini = tuple(b.date - dt.timedelta(days=i) for i in range(int(mini_days), 0, -1))
        rec_days = int(rules["b_recovery_days"].get(b.kind, 6))
        recovery = tuple(b.date + dt.timedelta(days=i) for i in range(1, rec_days + 1))
        out.append(BWindow(b, mini, recovery))
        if b.kind == "tri_full":
            warnings.append(
                {
                    "id": "b_race_long_recovery",
                    "dates": [b.date.isoformat()],
                    "detail": f"a full-distance triathlon: {rec_days} easy days after it",
                }
            )
    return out, warnings


def b_races_answer(windows: Sequence[BWindow]) -> List[Dict[str, Any]]:
    """v4 (step E): the answer's "b_races" (each planned-around B race, its mini-taper and recovery days)."""
    return [
        {
            "date": w.race.date.isoformat(),
            "kind": w.race.kind,
            "mini_taper": [w.mini[0].isoformat(), w.mini[-1].isoformat()],
            "recovery": [w.recovery[0].isoformat(), w.recovery[-1].isoformat()],
        }
        for w in windows
    ]


def b_race_loads(windows: Sequence[BWindow], model: "LoadModel", rules: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """v4 (step E): the acwr block's "b_races" (each B race's estimated minutes and load)."""
    rate = model.lpm.get("all")
    out = []
    for bw in windows:
        mins = b_race_minutes(bw.race, model, rules)
        out.append(
            {
                "date": bw.race.date.isoformat(),
                "kind": bw.race.kind,
                "minutes": int(round(mins)),
                "load": int(round(mins * rate)) if rate is not None else None,
            }
        )
    return out


def windows_for(windows: Sequence[BWindow], sport: str) -> List[BWindow]:
    """v4 (step E): the B windows that shape `sport`'s sessions in a plan of several sports (D5, b_race_blocks)."""
    return [w for w in windows if b_race_blocks(w.race.kind, sport)]


# The week kinds a deload is never placed directly before: a B week (it and its recovery are the easier week), and,
# rules v5 (1.2.2, owner's decision 2), the taper: the reduced week would be followed by the taper's reduced
# weeks, two or more in a row before the race. Such a week is a normal week, so the run of normal weeks before
# it may be one longer (deload_cadence, in every planner, allows it).
NO_DELOAD_BEFORE = ("b_race", "taper")


def skeleton(
    inputs: PlanInputs,
    today: dt.date,
    rules: Mapping[str, Any],
    first: Optional[dt.date] = None,
) -> Tuple[List[Week], List[BWindow], List[Dict[str, Any]]]:
    """The weeks from `first` (default: week 1 of a plan built today) to the race week."""
    if rules.get("fitness") is not None:  # 1.2.2: a fitness plan's block (no taper, peak or race week)
        return _planner("fitness").skeleton(inputs, today, rules, first)
    first = first or week1_start(today)
    last = monday(inputs.race_date)
    if inputs.race_date <= today or last < first:
        raise PlanError("race_date must be after the end of this week")
    n = (last - first).days // 7 + 1
    counts = phase_counts(n, rules)
    phases = (
        ["base"] * counts["base"]
        + ["build"] * counts["build"]
        + ["peak"] * counts["peak"]
        + ["taper"] * (counts["taper"] - 1)
        + ["race"]
    )
    windows, warnings = b_windows(inputs, first, rules)
    bdays = {d for w in windows for d in w.days()}
    weeks = []
    for i, phase in enumerate(phases):
        start = first + dt.timedelta(days=7 * i)
        days = {start + dt.timedelta(days=k) for k in range(7)}
        kind = "normal"
        if phase in ("taper", "race"):
            kind = phase
            if days & bdays:
                warnings.append(
                    {
                        "id": "b_race_in_taper",
                        "dates": [start.isoformat()],
                        "detail": "a B race or its recovery falls in the A taper, which does not move",
                    }
                )
        elif days & bdays:
            kind = "b_race"
            if phase == "peak":
                warnings.append(
                    {
                        "id": "b_race_in_peak",
                        "dates": [start.isoformat()],
                        "detail": "the B race or its recovery takes a peak week",
                    }
                )
        weeks.append(Week(i + 1, start, phase if kind != "b_race" else "b_race", kind))
    # Deloads: after 3 normal weeks; a B week counts as one, so a deload due just before it is skipped, and so
    # is one due in the week before the taper (NO_DELOAD_BEFORE).
    run = 0
    limit = int(rules["normal_weeks_before_deload"])
    for i, w in enumerate(weeks):
        if w.kind != "normal":
            run = 0
            continue
        nxt = weeks[i + 1].kind if i + 1 < len(weeks) else None
        if run >= limit and nxt not in NO_DELOAD_BEFORE:
            w.kind = "deload"
            run = 0
        else:
            run += 1
    return weeks, windows, warnings


# --- the plan --------------------------------------------------------------------------------------------------


@dataclasses.dataclass
class Context:
    inputs: PlanInputs
    snapshot: Snapshot
    rules: Mapping[str, Any]
    paces: Paces
    km0: Meters
    longest: Meters
    windows: List[BWindow]
    fixed: Dict[dt.date, List[FixedSession]]
    warnings: List[Dict[str, Any]]
    missing: List[str]
    peak_long: Meters = Meters(0.0)  # the longest long run placed >= 21 days out (before any override)
    # peak_long as it would be without rule 3's gap (no step after a gap week): rule 7's cut counts from it
    peak_full: Meters = Meters(0.0)
    load: Optional["LoadModel"] = None  # the planned-load model (item 12)
    all_weeks: List["Week"] = dataclasses.field(default_factory=list)  # week 0 and weeks 1.., as placed
    # rule 7's reference, frozen once the plan is built (before any override): (key, date, metres, peak-able)
    # of every long run, so an override that shortens an earlier long run never tightens a later limit
    built_longs: Optional[Tuple[Tuple[str, dt.date, float, bool], ...]] = None
    # an existing plan rebuilt (build_plan(born=...)): this week is planned from the day after this one, as it
    # was first planned; the days up to today are then the stored version's (the caller keeps them). None: today.
    opens_after: Optional[dt.date] = None
    # item 12: the plan as the ratio cap counts it after reduce-only overrides (_cap_sessions): key -> the
    # session before such an override changed it, and key -> (week, session) of the runs such an override removed
    cap_as: Dict[str, "Session"] = dataclasses.field(default_factory=dict)
    cap_ghosts: Dict[str, Tuple["Week", "Session"]] = dataclasses.field(default_factory=dict)
    # the overrides apply_overrides applied, in order (plan_tools stores only these with a plan version)
    applied_overrides: List[Override] = dataclasses.field(default_factory=list)
    # an existing plan rebuilt (build_plan(history=...)): the peak ceiling and biggest week of the plan as first
    # built (plan_ceiling; None: from this snapshot), and the stored version's session key of each day after today
    ceiling: Optional[Tuple[Meters, Meters]] = None
    # 1.2.0 app test: a multisport plan whose triathlon peak split lowered the run ceiling: what holds it (the
    # peak_capped warning says it instead of the run's own rule, which it does not apply)
    ceiling_note: Optional[str] = None
    keys_after: Dict[dt.date, str] = dataclasses.field(default_factory=dict)
    # a plan stored before plan_basis: the stored version's (kind, target km) of each week, which a past week's
    # base is derived from (_derived_base), and the first week plan_review changed (no derivation from it on)
    stored_targets: Dict[dt.date, Tuple[str, float]] = dataclasses.field(default_factory=dict)
    derive_until: Optional[dt.date] = None
    born: Optional[dt.date] = None  # the day the plan counts as first built (its week grid; plan_basis stores it)
    rebuilt: bool = False  # build_plan(history=...): invariants are merged_invariants'
    swim: Optional[Any] = None  # v4 (step C): a swim plan's plan_swim.SwimSetup (pool, threshold, speeds)
    # v4 multisport (step D): plan_multi's week layout when another sport shares the days (None: a single-sport
    # plan, every rule as before). It fixes the long and quality days per week (place_week) and which days are
    # still free for an easy session (open_day: at most 2 sessions a day, one per sport).
    layout: Optional[Any] = None
    # D-long (owner's Claude-app test): a triathlon's run leg. long_need: the most its long run needs for the
    # race (the leg, at most max_long_m and the long run's time cap), which the history floor never passes;
    # long_share_max: the long run's largest share of its week (rules tri_long_share_max). None: a plan alone.
    long_need: Optional[Meters] = None
    long_share_max: Optional[float] = None

    def window_factor(self, day: dt.date) -> Optional[float]:
        for w in self.windows:
            f = w.factor(day, self.rules)
            if f is not None:
                return f
        return None

    def b_race_on(self, day: dt.date) -> Optional[BRace]:
        return next((w.race for w in self.windows if w.race.date == day), None)

    def fixed_hard(self, day: dt.date) -> bool:
        return any(f.hard or f.long for f in self.fixed.get(day, ()))

    def fixed_run(self, day: dt.date) -> bool:
        return any(f.sport == "run" for f in self.fixed.get(day, ()))

    def open_day(self, day: dt.date) -> bool:
        """A run day of the plan, blocked or not."""
        i = self.inputs
        return (
            day.weekday() in i.run_days
            and day.weekday() not in i.rest_days
            and not self.fixed_run(day)
            and day != i.race_date
            and self.b_race_on(day) is None
            and (self.opens_after or self.snapshot.today) < day < i.race_date
            and (self.layout is None or self.layout.easy_ok("run", day))
        )

    def runnable(self, day: dt.date) -> bool:
        return self.open_day(day) and day not in self.inputs.blocked_dates

    def event_hard(self, day: dt.date) -> bool:
        """Hard-or-long days the plan does not place: fixed sessions and the races."""
        return self.fixed_hard(day) or day == self.inputs.race_date or self.b_race_on(day) is not None


def long_time_cap(paces: Paces, rules: Mapping[str, Any], slowdown: float = 0.0) -> Optional[Meters]:
    """long_max_s (3 h; a 10K 1:45, a 5K 1:30) at the long band's slow edge: the slower of 0.70 x LT and the
    slow edge of the band the plan shows (the marathon prediction may anchor it, MP may hold its fast end), at
    that pace or at the pace as shown (whole seconds per km), whichever is slower. So a long run fits its cap
    when run at the slow edge the answer shows (1.2.0 app test: a 10K's 17.7 km at an anchored 6:04/km was
    1:47, over 1:45, as the cap read 0.70 x LT, 5:57/km). From the LT speed even when the band itself is
    outside the speed limits (a slow runner keeps the cap). None without an LT speed. `slowdown`: the plan's
    easy_band_slowdown (plan_review A4), whose long band the answer shows that much slower: the cap reads that
    slow edge, so a long run fits long_max_s at the band shown (1.2.0 app test: A4 kept the long run's km and
    its minutes at the slower band's slow edge went over the cap)."""
    lt = paces.lt
    if lt is None:
        return None
    if slowdown:
        paces = Paces(lt, paces.mp, paces.rules, slowdown, paces.anchored, paces.mp_estimate)
    slow = lt * float(rules["bands_of_lt"]["long"][0])
    raw = paces.raw_band("long")
    if raw is not None:
        slow = min(slow, raw[0])
    pace_s = max(1000.0 / slow, float(round(1000.0 / round(slow, 3))))
    return Meters(float(rules["long_max_s"]) * 1000.0 / pace_s)


def long_floor(ctx: Context) -> Meters:
    """Rule 3's history floor: the longest run of the last 8 weeks; a triathlon's run leg never more than what
    the race needs (Context.long_need, D-long: a 70.3 triathlete whose longest recent run was well over the
    half's 21.1 km had every long run at it, the whole plan long, at most of the week's run km)."""
    if ctx.long_need is None:
        return ctx.longest
    return Meters(min(float(ctx.longest), float(ctx.long_need)))


def long_room(ctx: Context, target: float) -> float:
    """Rule 3's share part of a normal week's long run: the larger of long_share x the week's km and the history
    floor (long_floor); a triathlon's run (D-long) never over max(long_share, tri_long_share_max) x the week."""
    room = max(ctx.inputs.long_share * float(target), float(long_floor(ctx)))
    if ctx.long_share_max is not None:
        room = min(room, max(ctx.inputs.long_share, ctx.long_share_max) * float(target))
    return room


def long_step_start(ctx: Context) -> Meters:
    """Rule 3: the long run the first +2 km step counts from: the longest run of the last 8 weeks (a triathlon's
    run: long_floor), never under the easy minimum (no recorded long run, or a short one, would start the long
    runs under the shortest run the plan plans, and a long run under it is not planned)."""
    return Meters(max(float(long_floor(ctx)), float(ctx.rules["easy_min_km"]) * 1000.0))


def long_cap(ctx: Context, target: Meters, last_long: Meters, step: Optional[float] = None) -> Meters:
    """Rule 3's cap of a normal week's long run; `step` 0: the first normal week after a gap (no growth)."""
    r = ctx.rules
    step_m = float(r["long_step_m"]) if step is None else step
    caps = [long_room(ctx, target), last_long + step_m, max_long_m(ctx)]
    t = long_time_cap(ctx.paces, r, ctx.inputs.easy_band_slowdown)
    if t is not None:
        caps.append(t)
    return Meters(min(caps))


def late_long_limit(
    ctx: Context, day: dt.date, weeks: Optional[Sequence[Week]] = None, skip: Optional[Session] = None
) -> Optional[Meters]:
    """Rule 3: the most a long run on `day` may be when `day` is within 21 days of the A race, else None.
    0.80 x the peak long run; before one (ctx.peak_long 0: no normal week's long run >= 21 days out), 0.80 x
    the longest long run so far: the longest placed before `day` (in `weeks`, default the plan so far; `skip`
    left out) or the longest run of the last 8 weeks, whichever is longer (the long-run step starts from it
    too, and a late long run itself never sets it: it is already under 0.80 x it). None when both are 0."""
    r = ctx.rules
    if (ctx.inputs.race_date - day).days >= int(r["late_long_days"]):
        return None
    ref = float(ctx.peak_long)
    if ref <= 0:
        ref = max(
            [
                float(s.distance)
                for w in (ctx.all_weeks if weeks is None else weeks)
                for s in w.sessions
                if s.role == "long" and s.date < day and s is not skip
            ]
            + [float(ctx.longest)]
        )
    if ref <= 0:
        return None
    return Meters(ref * float(r["late_long_of_peak"]))


def late_full_limit(ctx: Context, day: dt.date) -> Optional[Meters]:
    """late_long_limit for the long run without rule 3's gap (Week.long_full): 0.80 x the peak long run as it
    would be without the gap (ctx.peak_full), so a blocked date that lowers the peak moves no km to the easy
    runs of a late week; late_long_limit itself otherwise."""
    cap = late_long_limit(ctx, day)
    if cap is None or ctx.peak_long <= 0 or ctx.peak_full <= ctx.peak_long + EPS_M:
        return cap
    return Meters(float(ctx.peak_full) * float(ctx.rules["late_long_of_peak"]))


def _longs(weeks: Sequence[Week], ctx: Context) -> Tuple[Tuple[str, dt.date, float, bool], ...]:
    """(key, date, metres, peak-able) of every long run in `weeks`; peak-able: in a normal week, 21 days or
    more before the A race (rule 3's peak long run)."""
    late = int(ctx.rules["late_long_days"])
    return tuple(
        (s.key, s.date, float(s.distance), w.kind == "normal" and (ctx.inputs.race_date - s.date).days >= late)
        for w in weeks
        for s in w.sessions
        if s.role == "long"
    )


def b_long_ref(ctx: Context, day: dt.date, weeks: Sequence[Week], skip: Optional[Session] = None) -> float:
    """Rule 7's long-run reference on `day`, rule 3's peak long run as the plan is built: the longest long run
    of a normal week 21 days or more before the A race placed before `day` (`skip` left out); before one, the
    longest run so far (the longest of the last 8 weeks or a long run placed before `day`). From the plan as
    built (ctx.built_longs) once there is one, else from `weeks`, so the engine and check_invariants agree."""
    longs = ctx.built_longs if ctx.built_longs is not None else _longs(weeks, ctx)
    before = [(m, peak) for key, d, m, peak in longs if d < day and (skip is None or key != skip.key)]
    top = max((m for m, peak in before if peak), default=0.0)
    if top > 0:
        return top
    return max([m for m, _p in before] + [float(ctx.longest)])


def b_last_long(ctx: Context, race_day: dt.date, weeks: Sequence[Week], skip: Optional[Session] = None) -> float:
    """The last long run before `race_day` in `weeks` as they are now (`skip` left out), in metres; before
    any, the longest run of the last 8 weeks. Rule 7's reference after a half-distance triathlon: from the
    plan's real sequence, so an override that shortens that long run lowers the first one after it too."""
    before = [s for w in weeks for s in w.sessions if s.role == "long" and s.date < race_day and s is not skip]
    if not before:
        return float(ctx.longest)
    return float(max(before, key=lambda s: (s.date, s.key)).distance)


def b_first_long_day(ctx: Context, bw: BWindow) -> dt.date:
    """Rule 7: the first long-run day after a B race (the long-run weekday, rule 6) that its kind allows a long
    run on: the first one after its recovery days, and 10 or more days after a full-distance triathlon."""
    return first_long_day_after(ctx.rules, bw, long_run_weekday(ctx.inputs))


def first_long_day_after(rules: Mapping[str, Any], bw: BWindow, long_wd: int) -> dt.date:
    """b_first_long_day with the rules and the long-run weekday given (a stored plan: stored_run_steps)."""
    b = bw.race
    gap = max(1, int(rules["b_race"]["long_after_min_days"][b.kind]))
    first = max(b.date + dt.timedelta(days=gap), (bw.recovery[-1] if bw.recovery else b.date) + dt.timedelta(days=1))
    return first + dt.timedelta(days=(long_wd - first.weekday()) % 7)


def b_window_side(rules: Mapping[str, Any], bw: BWindow, day: dt.date, long_wd: int) -> Optional[str]:
    """Rule 7's dates for a long run on `day` around the B race of `bw` (b_long_limit's and b_long_reason's
    windows): "before" 5-13 days before a B race that races a run (b_race_runs), "after" after the race up to
    the day after its first long-run day after it (b_first_long_day; it may move a day), None outside both."""
    lo, hi = (int(x) for x in rules["b_race"]["long_before_days"])
    before = (bw.race.date - day).days
    if lo <= before <= hi and b_race_runs(bw.race.kind):
        return "before"
    if before < 0 and day <= first_long_day_after(rules, bw, long_wd) + dt.timedelta(days=1):
        return "after"
    return None


def b_long_limit(
    ctx: Context, day: dt.date, weeks: Optional[Sequence[Week]] = None, skip: Optional[Session] = None
) -> Tuple[Optional[Meters], Optional[BRace]]:
    """Rule 7 for a long run on `day`: (the most it may be, or None; the B race it is too soon after, or None).
    A long run 5-13 days before a B race that races a run (b_race_runs: a run B race or a triathlon, not a bike
    one): <= 0.70 x b_long_ref; the first long run after a B race, the one of
    its first long-run day after the recovery days (b_first_long_day; it may move a day: up to the day after
    it), whether or not a long run is placed that day: <= 0.70 x it (0.60 after a full-distance triathlon); a full-distance triathlon's
    long runs under 10 days after it are easy runs (the B race is returned), its first long-run day the first
    one 10 or more days after it; after a half-distance triathlon also <= 0.75 x the last long run before the
    race (b_last_long). Dates only, so the cap always ends and a rebuild applies it the same way; `weeks`
    (default the plan so far, `skip` left out) give the references."""
    br = ctx.rules["b_race"]
    weeks = ctx.all_weeks if weeks is None else weeks
    long_wd = long_run_weekday(ctx.inputs)
    limit: Optional[Meters] = None
    soon: Optional[BRace] = None
    ref: Optional[float] = None
    for bw in ctx.windows:
        b = bw.race
        before = (b.date - day).days
        side = b_window_side(ctx.rules, bw, day, long_wd)
        if side == "before":
            f = float(br["long_before_of_peak"])
        elif side == "after":
            f = float(br["long_after_of_peak"][b.kind])
            if soon is None and -before < int(br["long_after_min_days"][b.kind]):
                soon = b
            of_last = (br.get("long_after_of_last") or {}).get(b.kind)
            if of_last is not None:  # a half-distance triathlon: <= 0.75 x the last long run before it
                last = b_last_long(ctx, b.date, weeks, skip)
                if last > 0:
                    cap = last * float(of_last)
                    limit = Meters(cap if limit is None else min(limit, cap))
        else:
            continue
        if ref is None:
            ref = b_long_ref(ctx, day, weeks, skip)
        if ref > 0:
            limit = Meters(ref * f if limit is None else min(limit, ref * f))
    return limit, soon


B_KIND_TEXT = {
    "tri_full": "full-distance triathlon",
    "tri_half": "half-distance triathlon",
    "tri_olympic": "olympic triathlon",
    "tri_sprint": "sprint triathlon",
    "run": "run",
    "bike": "bike",
    "swim": "swim",
}


def b_long_reason(ctx: Context, day: dt.date) -> str:
    """The B race rule 7 holds a long run on `day` for, as warning text ("6 days before the bike B race on
    2027-02-13", "the first long run after the run B race on 2028-02-06"): of the B races that limit the day
    (b_long_limit's windows), the one with the smaller share of the peak; "" when none does. 1.2.0 app test: a 10K
    plan's long runs 13 and 6 days before its bike B race read "held around a B race" beside a swim B race (not
    planned around, D5), and were taken for the swim race's."""
    br = ctx.rules["b_race"]
    long_wd = long_run_weekday(ctx.inputs)
    best: Optional[Tuple[float, str]] = None
    for bw in ctx.windows:
        b = bw.race
        before = (b.date - day).days
        what = f"{B_KIND_TEXT.get(b.kind, b.kind)} B race on {b.date.isoformat()}"
        side = b_window_side(ctx.rules, bw, day, long_wd)
        if side == "before":
            f, text = float(br["long_before_of_peak"]), f"{before} days before the {what}"
        elif side == "after":
            f, text = float(br["long_after_of_peak"][b.kind]), f"the first long run after the {what}"
        else:
            continue
        if best is None or f < best[0]:
            best = (f, text)
    return best[1] if best is not None else ""


def easy_cap(paces: Paces, rules: Mapping[str, Any]) -> Meters:
    """The longest easy run: 14 km, or 74 minutes at the middle of the easy band when that is shorter."""
    cap = float(rules["easy_max_km"]) * 1000.0
    mid = paces.mid("easy")
    if mid is not None:
        cap = min(cap, mid * float(rules["easy_max_min"]) * 60.0)
    return Meters(cap)


def peak_ceiling(
    snap: Snapshot, km0: Meters, rules: Mapping[str, Any], distance: str = "marathon"
) -> Tuple[Meters, Meters]:
    """(ceiling, biggest week): no weekly target above max(1.3 x the biggest full week of the last 8 weeks,
    km0 + 25 km); a half marathon's own numbers (rules "by_distance") are lower."""
    pc = by_distance(rules, distance, "peak_ceiling")
    biggest = Meters(max(list(snap.week_m)[-int(rules["history_weeks"]) :], default=0.0))
    return Meters(max(float(pc["of_max_week"]) * biggest, km0 + float(pc["over_km0_km"]) * 1000.0)), biggest


def plan_ceiling(ctx: "Context", rules: Optional[Mapping[str, Any]] = None) -> Tuple[Meters, Meters]:
    """peak_ceiling of the plan: a rebuilt plan keeps the one it was first built with (ctx.ceiling), so the
    weeks it planned itself and the athlete then ran never raise it."""
    if ctx.ceiling is not None:
        return ctx.ceiling
    return peak_ceiling(ctx.snapshot, ctx.km0, ctx.rules if rules is None else rules, ctx.inputs.rules_distance)


def calendar_week(w: Week, ctx: Context) -> bool:
    """A week with a blocked date or a fixed calendar session, or (D-cal, 1.2.0 app test 1.5) a day within
    CALENDAR_LONG_GAP_DAYS of another week's long calendar run (its long run may have no day): what it loses to
    them is not a cap."""
    return any(d in ctx.inputs.blocked_dates or d in ctx.fixed for d in w.days()) or any(
        near_calendar_long(ctx.fixed, "run", d, w, float(w.long_target)) is not None
        for d in (w.start, w.start + dt.timedelta(days=1), w.end - dt.timedelta(days=1), w.end)
    )


# --- calendar stand-ins (1.2.0 app test 1.5, owner decision D-cal) --------------------------------------------
# A long calendar session of a sport is the week's long session of that sport, and a hard one one of its quality
# sessions: the planners (the run's fill_week, plan_ride.fill_week for the rides, plan_swim.fill_week) place no
# other long session of the sport that week nor within CALENDAR_LONG_GAP_DAYS of it, and one quality session fewer
# per hard calendar session, each said in a warning that names the calendar date (calendar_long, calendar_quality).
# The long session's share of the week stays off the easy sessions (the calendar one stands in for it). Before, a
# 10K placed its long run on the Sunday of a week whose calendar already held three long runs, and no word.
CALENDAR_LONG_OF_TARGET = 0.8  # a calendar session this big (x the week's long target, in its unit) is long too
CALENDAR_LONG_GAP_DAYS = 2  # no plan long session of the sport this near a calendar one (another week's)
CALENDAR_NOUN = {"run": "run", "bike": "ride", "swim": "swim"}


def calendar_volume(f: FixedSession, sport: str) -> Optional[float]:
    """A calendar session's volume in `sport`'s unit (plan_sports: metres for a run or swim, seconds for a ride);
    None when the calendar gives none."""
    if sport == "bike":
        return f.minutes * 60.0 if f.minutes else None
    return f.km * 1000.0 if f.km else None


def calendar_credit(
    fixed: Mapping[dt.date, Sequence[FixedSession]],
    sport: str,
    w: "Week",
    after: dt.date,
    before: dt.date,
    long_target: float,
    day_share: float,
    estimate: Optional[Callable[[FixedSession], Optional[float]]] = None,
) -> Tuple[float, List[FixedSession]]:
    """C1 (1.2.0 coach review of D-cal, "a calendar session counts toward the week"): the volume week w's calendar
    sessions of `sport` (days after `after`, before `before`) count toward its target, in the sport's unit, and
    those sessions. Each one's own volume (calendar_volume), else estimate(f) (a run's minutes at the easy
    pace), else the week's long target for a long one, else one day's share of the week (day_share). The planner
    sizes its own sessions of the week from the target less this (never under 0), so the calendar's km, minutes
    or metres are no longer added on top of a full week (a 10K's week of 42.9 km held 65 km of calendar runs and
    16.8 km of the plan's)."""
    total = 0.0
    used: List[FixedSession] = []
    for d in w.days():
        if not after < d < before:
            continue
        for f in fixed.get(d, ()):
            if f.own or f.sport != sport:
                continue
            v = calendar_volume(f, sport)
            if v is None and estimate is not None:
                v = estimate(f)
            if v is None:
                v = long_target if calendar_long(f, sport, long_target) else day_share
            total += max(0.0, float(v))
            used.append(f)
    return total, used


def acwr_calendar_clause(fixed: Iterable[FixedSession], days: Iterable[dt.date], acute_days: int) -> str:
    """C1: acwr_floor's clause naming the Garmin calendar's sessions in the acute days ending on the held `days`
    (they count in the planned load and the plan never cuts them); "" when there are none."""
    held = sorted(set(days))
    if not held:
        return ""
    lo, hi = held[0] - dt.timedelta(days=acute_days - 1), held[-1]
    cal = sorted(
        {
            f.date
            for f in fixed
            if not f.own
            and lo <= f.date <= hi
            and any(d - dt.timedelta(days=acute_days - 1) <= f.date <= d for d in held)
        }
    )
    if not cal:
        return ""
    on = [d.isoformat() for d in cal]
    named = on[0] if len(on) == 1 else ", ".join(on[:-1]) + f" and {on[-1]}"
    return (
        f"; the Garmin calendar's session{'' if len(on) == 1 else 's'} on {named} count"
        f"{'s' if len(on) == 1 else ''} in that load and the plan never cuts "
        f"{'it' if len(on) == 1 else 'them'}"
    )


def calendar_volume_warning(
    sport: str, used: Sequence[FixedSession], counted: float, target: float, long_gone: bool
) -> Dict[str, Any]:
    """calendar_volume (C1): the calendar sessions of `sport` that count toward the week, what they count
    (`counted`, in the sport's unit), the week's target and what they leave of it to the plan's own sessions (a
    target, so a later cut of those sessions, said in its own warning, leaves the text true)."""
    noun = CALENDAR_NOUN.get(sport, sport)
    left = target - counted
    days = [f.date.isoformat() for f in used]
    on = days[0] if len(days) == 1 else ", ".join(days[:-1]) + f" and {days[-1]}"
    text = (
        f"the {noun}{'' if len(days) == 1 else 's'} on the calendar on {on} count"
        f"{'s' if len(days) == 1 else ''} toward this week's {calendar_volume_text(sport, target)} "
        f"({calendar_volume_text(sport, counted)}): "
        + (
            f"they leave {calendar_volume_text(sport, left)} of it to the plan's own {noun}s"
            if left > 0
            else f"they leave nothing of it, so the plan places no {noun} of its own this week"
        )
    )
    if long_gone:
        text += f"; no long {noun} of the plan this week, the {noun}s left are too small for one"
    return {"id": "calendar_volume", "dates": days, "detail": text}


def calendar_long(f: FixedSession, sport: str, long_target: float) -> bool:
    """f is a long calendar session of `sport`: classified long (get_daily_status's rule), or at least
    CALENDAR_LONG_OF_TARGET x the week's long target (long_target, in the sport's unit). Never the plan's own."""
    if f.own or f.sport != sport:
        return False
    if f.long:
        return True
    v = calendar_volume(f, sport)
    return v is not None and long_target > 0 and v >= CALENDAR_LONG_OF_TARGET * long_target


@dataclasses.dataclass(frozen=True)
class CalendarStandIns:
    """What week w's calendar holds of a sport: its long sessions (long: the first) and its hard sessions."""

    long: Optional[FixedSession]
    hard: Tuple[FixedSession, ...]
    longs: Tuple[FixedSession, ...] = ()


def calendar_stand_ins(
    fixed: Mapping[dt.date, Sequence[FixedSession]], sport: str, w: "Week", long_target: float
) -> CalendarStandIns:
    inweek = [f for d in w.days() for f in fixed.get(d, ()) if not f.own and f.sport == sport]
    longs = tuple(f for f in inweek if calendar_long(f, sport, long_target))
    return CalendarStandIns(longs[0] if longs else None, tuple(f for f in inweek if f.hard), longs)


def near_calendar_long(
    fixed: Mapping[dt.date, Sequence[FixedSession]], sport: str, day: dt.date, w: "Week", long_target: float
) -> Optional[FixedSession]:
    """A long calendar session of `sport` outside week w within CALENDAR_LONG_GAP_DAYS of `day` (a long session of
    the plan may not go on `day`), or None."""
    for k in range(-CALENDAR_LONG_GAP_DAYS, CALENDAR_LONG_GAP_DAYS + 1):
        d = day + dt.timedelta(days=k)
        if w.start <= d <= w.end:
            continue
        hit = next((f for f in fixed.get(d, ()) if calendar_long(f, sport, long_target)), None)
        if hit is not None:
            return hit
    return None


def calendar_quality_left(
    quality: Sequence[str], hard: Sequence[FixedSession], is_hard: Callable[[str], bool]
) -> Tuple[Tuple[str, ...], List[FixedSession]]:
    """(the week's quality kinds less one hard kind, the last first, per hard calendar session; the calendar
    sessions that took one)."""
    kinds = list(quality)
    used: List[FixedSession] = []
    for f in hard:
        k = next((i for i in range(len(kinds) - 1, -1, -1) if is_hard(kinds[i])), None)
        if k is None:
            break
        del kinds[k]
        used.append(f)
    return tuple(kinds), used


def calendar_volume_text(sport: str, v: float) -> str:
    """A volume in `sport`'s unit as the plan says it: km for a run, min for a ride, m for a swim."""
    if sport == "bike":
        return f"{int(round(v / 60.0))} min"
    if sport == "swim":
        return f"{int(round(v))} m"
    return f"{round(v / 1000.0, 1)} km"


def calendar_long_warning(sport: str, longs: Sequence[FixedSession], credit: float = 0.0) -> Dict[str, Any]:
    """calendar_long for the week of the long calendar sessions `longs` (every one of the week, by date);
    credit: the week's long target they stand in for (in the sport's unit), which the plan's other sessions of
    the sport do not take."""
    noun = CALENDAR_NOUN.get(sport, sport)
    share = (
        f" (the {calendar_volume_text(sport, credit)} of the week's long-{noun} target stay off its other {noun}s)"
        if credit > 0
        else ""
    )
    days = [f.date.isoformat() for f in longs]
    said = (
        f"the long {noun} on the calendar on {days[0]} is"
        if len(days) == 1
        else f"the long {noun}s on the calendar on {', '.join(days[:-1])} and {days[-1]} stand in for"
    )
    return {
        "id": "calendar_long",
        "dates": days,
        "detail": f"{said} this week's long {noun}: the plan places no other long {noun} this week{share}",
    }


def calendar_near_warning(sport: str, f: FixedSession, w: "Week") -> Dict[str, Any]:
    noun = CALENDAR_NOUN.get(sport, sport)
    return {
        "id": "calendar_long",
        "dates": [w.start.isoformat(), w.end.isoformat()],
        "detail": f"no long {noun} this week: its days for one are within {CALENDAR_LONG_GAP_DAYS} days of the "
        f"long {noun} on the calendar on {f.date.isoformat()}",
    }


def calendar_quality_warning(sport: str, used: Sequence[FixedSession]) -> Dict[str, Any]:
    noun = CALENDAR_NOUN.get(sport, sport)
    days = ", ".join(f.date.isoformat() for f in used)
    n = len(used)
    return {
        "id": "calendar_quality",
        "dates": [f.date.isoformat() for f in used],
        "detail": (
            f"the hard {noun} on the calendar on {days} counts as one of this week's quality sessions: "
            f"the plan places one fewer"
            if n == 1
            else f"the hard {noun}s on the calendar on {days} count as {n} of this week's quality sessions: "
            f"the plan places {n} fewer"
        ),
    }


def calendar_race_warnings(
    fixed: Iterable[FixedSession],
    weeks: Sequence["Week"],
    inputs: PlanInputs,
    windows: Sequence["BWindow"],
    today: dt.date,
) -> List[Dict[str, Any]]:
    """Rules v5 (V2-F6): the long and hard calendar sessions (not the plan's own) in the A race's taper and race
    weeks (calendar_in_taper) and on a B race's mini-taper or recovery days, of a sport that race shapes
    (calendar_in_b_window). The plan keeps calendar sessions as they are and shapes only its own sessions there,
    so an 18 km calendar run on the Wednesday of race week, or a long calendar run two days after a B race,
    stood in a tapered week with no word."""
    kind_of = {w.start: w.kind for w in weeks}
    late: List[FixedSession] = []
    near: Dict[dt.date, List[FixedSession]] = {}
    for f in sorted(fixed, key=lambda x: (x.date, x.sport)):
        if f.own or not (f.long or f.hard) or not today < f.date < inputs.race_date:
            continue
        if kind_of.get(monday(f.date)) in ("taper", "race"):
            late.append(f)
            continue
        bw = next(
            (x for x in windows if (f.date in x.mini or f.date in x.recovery) and b_race_blocks(x.race.kind, f.sport)),
            None,
        )
        if bw is not None:
            near.setdefault(bw.race.date, []).append(f)

    def items(fs: Sequence[FixedSession]) -> str:
        parts = [
            f"the {'long' if f.long else 'hard'} {CALENDAR_NOUN.get(f.sport, 'session')} on {f.date.isoformat()}"
            for f in fs
        ]
        return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]

    out: List[Dict[str, Any]] = []
    if late:
        first = min(late, key=lambda f: f.date)
        out.append(
            {
                "id": "calendar_in_taper",
                "dates": [f.date.isoformat() for f in late],
                "detail": (
                    f"on the calendar, {items(late)} {'is' if len(late) == 1 else 'are'} in the taper before the race (from "
                    f"{(inputs.race_date - first.date).days} days before it): the plan tapers its own sessions and keeps "
                    f"the calendar's as they are, so shorten or move {'it' if len(late) == 1 else 'them'} yourself to "
                    f"reach the race rested"
                ),
            }
        )
    for bw in windows:
        fs = near.get(bw.race.date)
        if not fs:
            continue
        before = [f for f in fs if f.date < bw.race.date]
        where = (
            "mini-taper days before"
            if len(before) == len(fs)
            else "recovery days after"
            if not before
            else "mini-taper and recovery days around"
        )
        out.append(
            {
                "id": "calendar_in_b_window",
                "dates": [f.date.isoformat() for f in fs],
                "detail": (
                    f"on the calendar, {items(fs)} {'is' if len(fs) == 1 else 'are'} on the {where} the "
                    f"{B_KIND_TEXT.get(bw.race.kind, bw.race.kind)} B race on {bw.race.date.isoformat()}: the plan keeps "
                    f"its own sessions easy on those days (rule 7) and the calendar's as they are, so shorten or move "
                    f"{'it' if len(fs) == 1 else 'them'} yourself"
                ),
            }
        )
    return out


CALENDAR_REST_NAMED = 4  # calendar_on_rest_day names up to this many sessions, then counts the rest


def calendar_rest_day_warnings(
    fixed: Iterable[FixedSession], weeks: Sequence["Week"], inputs: PlanInputs, today: dt.date
) -> List[Dict[str, Any]]:
    """Rules v5 (owner's decision 3): calendar_on_rest_day, one warning for the calendar sessions (not the plan's
    own) of a sport the plan schedules that are on one of the plan's rest days (rest_days, which every planned
    sport's week layout keeps free of its own sessions). The plan keeps calendar sessions as they are, so that
    week the day is no rest day, and nothing said so. Report only: no session changes. The text has no race
    term, so a fitness plan says it as it is."""
    starts = {w.start for w in weeks}
    on = [
        f
        for f in sorted(fixed, key=lambda x: (x.date, x.sport))
        if not f.own
        and f.sport in inputs.sports
        and f.date.weekday() in inputs.rest_days
        and today < f.date < inputs.race_date
        and monday(f.date) in starts
    ]
    if not on:
        return []
    parts = [
        f"the {CALENDAR_NOUN.get(f.sport, 'session')} on {f.date.isoformat()} ({WEEKDAYS[f.date.weekday()]})"
        for f in on
    ]
    more = len(parts) - (CALENDAR_REST_NAMED - 1) if len(parts) > CALENDAR_REST_NAMED else 0
    if more:
        parts = parts[: CALENDAR_REST_NAMED - 1] + [f"{more} more calendar sessions"]
    one = len(on) == 1
    named = parts[0] if one else ", ".join(parts[:-1]) + " and " + parts[-1]
    return [
        {
            "id": "calendar_on_rest_day",
            "dates": [f.date.isoformat() for f in on],
            "detail": (
                f"on the calendar, {named} {'is on a rest day' if one else 'are on rest days'} of the plan: the plan places "
                f"no session of its own there and keeps the calendar's as {'it is' if one else 'they are'}, so it does not "
                f"count on {'that day' if one else 'those days'} as rest; move {'it' if one else 'them'} to another day to "
                f"keep the rest {'day' if one else 'days'}"
            ),
        }
    ]


def calendar_warnings(
    fixed: Iterable[FixedSession],
    weeks: Sequence["Week"],
    inputs: PlanInputs,
    windows: Sequence["BWindow"],
    today: dt.date,
) -> List[Dict[str, Any]]:
    """The report-only warnings about the calendar's own sessions that every plan builder adds once its weeks
    are final: calendar_in_taper and calendar_in_b_window (calendar_race_warnings), then calendar_on_rest_day."""
    fixed = list(fixed)
    return calendar_race_warnings(fixed, weeks, inputs, windows, today) + calendar_rest_day_warnings(
        fixed, weeks, inputs, today
    )


def calendar_counted_problems(
    weeks: Sequence["Week"], fixed: Iterable[FixedSession], long_target: Optional[Callable[["Week", str], float]] = None
) -> List[str]:
    """The invariant calendar_counted: no long session of the plan in a week whose calendar holds a long session of
    its sport, nor within CALENDAR_LONG_GAP_DAYS of one. long_target(week, sport): the week's long target in the
    sport's unit, for the size rule (None: only sessions classified long count)."""
    cal = [f for f in fixed if not f.own]
    out: List[str] = []
    for w in weeks:
        for s in w.sessions:
            if s.role != "long" or s.history:
                continue
            sport = s.sport
            lt = long_target(w, sport) if long_target is not None else 0.0
            hit = next(
                (
                    f
                    for f in cal
                    if (w.start <= f.date <= w.end or abs((f.date - s.date).days) <= CALENDAR_LONG_GAP_DAYS)
                    and calendar_long(f, sport, lt)
                ),
                None,
            )
            if hit is not None:
                noun = CALENDAR_NOUN.get(sport, sport)
                out.append(
                    f"week {w.number}: a long {noun} on {s.date.isoformat()} beside the long {noun} on the "
                    f"calendar on {hit.date.isoformat()}"
                )
    return out


def closed_days(w: Week, ctx: Context) -> bool:
    """A week with a run day on or before the day the plan opens (today, or a rebuilt plan's opens_after): the
    plan puts no run on it, and like a blocked date what the week loses to it is not a shortfall (rule 2)."""
    bound = ctx.opens_after or ctx.snapshot.today
    run_days = set(ctx.inputs.run_days) - set(ctx.inputs.rest_days)
    return w.start <= bound and any(d <= bound and d.weekday() in run_days for d in w.days())


def step_counts(ctx: Context, s: Session, weeks: Sequence[Week]) -> bool:
    """Rule 3: a normal week's long run (21+ days out) the next +2 km step counts from, unless rule 7 limits
    it (5-13 days before a B race, or the first after one)."""
    return b_long_limit(ctx, s.date, weeks, skip=s)[0] is None


def long_gap(w: Week, ctx: Context) -> bool:
    """Rule 3's gap: a normal or deload week with no long run in the plan that has a blocked run day or no run
    at all (travel, a week off); a blocked run day is none when the week's long run is the calendar's (D-cal) on
    a day not blocked.
    The first normal week's long run after it returns to the last normal week's long run before the gap, with no
    +2 km step (deloads and B-race holds between them change nothing); the step resumes the week after."""
    if w.kind not in ("normal", "deload") or any(s.role == "long" for s in w.sessions):
        return False
    i = ctx.inputs
    run_days = set(i.run_days) - set(i.rest_days)
    if not any(s.counts for s in w.sessions):
        return True
    if not any(d in i.blocked_dates and d.weekday() in run_days for d in w.days()):
        return False
    # a blocked run day leaves no gap when the calendar's long run, on a day not blocked, is the week's (D-cal)
    return not (
        w.cal_credit > 0
        and any(
            f.date not in i.blocked_dates for f in calendar_stand_ins(ctx.fixed, "run", w, float(w.long_target)).longs
        )
    )


def base_floor(ctx: Context) -> float:
    """Rule 2's floor: the km a normal week's successors grow from are never under base_floor_of_km0 x km0
    (at most the week's own target, and at most what a clean week of its run days places at that size)."""
    return float(ctx.rules.get("base_floor_of_km0", 0.0)) * float(ctx.km0)


# warnings that say why a normal week is held under the start (stalled_weeks): the cap on one session, the load
# cap, a dropped long session, blocked days, a calendar long session standing in for the plan's (D-cal)
HOLD_WARNINGS = frozenset(
    {
        "volume_capped",
        "acwr_cut",
        "acwr_floor",
        "acwr_cap",
        "long_dropped",
        "long_swim_dropped",
        "no_runs_blocked",
        "no_rides_blocked",
        "no_swims_blocked",
        "calendar_long",
        "calendar_volume",
    }
)


def stalled_weeks(
    normals: Sequence[Tuple["Week", float, bool]],
    v0: float,
    ceiling: float,
    warnings: Sequence[Mapping[str, Any]],
    unit: str,
    exempt: Callable[["Week"], bool],
) -> List[str]:
    """growth_cap's build-up check (1.2.0 app test): normals are (week, placed, short of its target beyond the
    rounding). A plan of 4 normal weeks or more whose normal weeks all place under 0.9 x the start (never above
    the ceiling) fails, unless each such week that is short of its target is a calendar week (exempt) or carries
    a warning that says why (HOLD_WARNINGS, dated in the week). A plan that never grows from a start below its
    history (a collapsed week 1 every week after followed) cannot pass silently."""
    if len(normals) < 4:
        return []
    need = 0.9 * min(v0, ceiling)
    if max(v for _w, v, _s in normals) >= need - 1e-6:
        return []
    said = {(str(x.get("id")), str(d)) for x in warnings for d in x.get("dates") or []}

    def explained(w: "Week") -> bool:
        days = {d.isoformat() for d in w.days()}
        return exempt(w) or any((h, d) in said for h in HOLD_WARNINGS for d in days)

    silent = [w for w, _v, short in normals if short and not explained(w)]
    if not silent:
        return []
    return [
        f"the normal weeks never reach the start: the biggest places {round(max(v for _w, v, _s in normals))} "
        f"{unit} < 0.9 x {round(min(v0, ceiling))} {unit}, with no warning in week(s) "
        + ", ".join(str(w.number) for w in silent[:5])
    ]


def week_base(target: float, placed: float, n_sessions: int, capacity: Optional[float]) -> Meters:
    """The km the weeks after a normal week grow from: min(target, what the plan placed), where a week with
    calendar items counts what it would have placed without them, and the 100 m rounding of each session is
    not a shortfall."""
    got = placed if capacity is None else max(placed, capacity)
    if got >= target - 100.0 * max(1, n_sessions):
        return Meters(target)
    return Meters(min(target, got))


def quality_credit(w: Week, ctx: Context, got: float) -> float:
    """Release review RL-4: the metres a normal week of a multisport plan (ctx.layout) ends short because its
    quality runs are shorter than the easy runs their days would hold. The layout leaves the run few days beside
    the rides, swims and brick, so its easy runs stop at the easy cap and a quality run (a threshold or interval
    session, shorter than that cap) leaves the week short: without this the weeks after grew from the short week
    and a sprint's targets fell under the start for the rest of the plan. Credited like the swim's and ride's
    SportWeek.credit: the sum of (easy cap - quality run) over the week's quality runs, at most the shortfall
    (target - got), and only when every easy run is at the cap (a week with room on its easy runs was short for
    another reason). 0 outside a multisport plan, in a week the plan does not build (history) or of another kind."""
    if ctx.layout is None or w.kind != "normal" or w.history:
        return 0.0
    cap = float(_floor_m(easy_cap(ctx.paces, ctx.rules)))
    counted = [s for s in w.sessions if s.counts]
    if any(s.role == "easy" and float(s.distance) < cap - 100.0 for s in counted):
        return 0.0
    short = sum(max(0.0, cap - float(s.distance)) for s in counted if s.role in QUALITY_ROLES)
    return max(0.0, min(short, float(w.target) - got))


def assign_targets(
    weeks: List[Week],
    ctx: Context,
    place: Callable[[Week], None],
    capacity: Optional[Callable[[Week], Tuple[float, int]]] = None,
    clean: Optional[Callable[[Week], Callable[[Meters, Meters], float]]] = None,
) -> None:
    """Each week's km and long-run target, then place(week) fills it; the step and the peak long run follow
    the long runs actually placed (a long run that did not fit does not move the step). Weekly km grow from
    what was placed (week_base), so a week the easy-run cap holds below its target does not lift the weeks
    after it. capacity(week) gives (km, sessions) the week would get without its calendar items. clean(week),
    taken before the week is placed, gives the km a clean week of its run days would place at a target and
    long-run target: rule 2's floor (base_floor) is never above it, so the floor lifts a shortfall a fallback
    caused, never one the easy-run cap or the run days repeat every week. Deload, B-race, taper and race weeks
    scale the normal weeks as placed (never the floor above them), and a taper is never above the last normal
    week as placed. A rebuilt plan's past weeks (Week.history) come first: they keep their stored sessions
    (place() only counts them), are never cut, and the chain goes on from them (their stored base when the
    plan carries one)."""
    r = ctx.rules
    ceiling, biggest = plan_ceiling(ctx)
    capped_warned = False
    held: Optional[Dict[str, Any]] = None  # the peak_capped warning that says the ceiling holds the start
    last_normal = ctx.km0
    # the normal weeks as placed (their base before rule 2's floor): what the reduced weeks scale
    last_placed = ctx.km0
    peak_placed = Meters(0.0)
    last_long = long_step_start(ctx)
    gap = False  # a gap week (long_gap) since the last normal week's long run: the next one gets no step
    peak_long = Meters(0.0)
    peak_full = Meters(0.0)  # peak_long as it would be without rule 3's gap: what a reduced week's long_full scales
    prev_week: Optional[Week] = None  # L1: the week before (a deload stays under it, if it was normal)
    for w in weeks:
        if w.kind != "week0" and prev_week is not None and prev_week.kind == "week0":
            prev_week = None
        step_ref = last_long
        w.long_ref = step_ref
        # Reduced weeks scale the longest long run placed so far (before one is placed: what a normal week
        # would allow now), never the longest run of the history, which the caps may have cut.
        ref_long = peak_long if peak_long > 0 else long_cap(ctx, last_normal, step_ref)
        if w.kind != "normal":
            w.long_ref = ref_long
        long_day = w.start + dt.timedelta(days=long_run_weekday(ctx.inputs))
        late = (ctx.inputs.race_date - long_day).days < int(r["late_long_days"])
        late_cap = late_long_limit(ctx, long_day)
        late_full = late_full_limit(ctx, long_day)
        if w.kind == "normal":
            w.target = Meters(last_normal * (1 + float(r["growth_max"])))
            over = w.target > ceiling
            if over:
                w.target = ceiling
            # 1.2.0 live test B4: a triathlon's ramp from the start to the peak (MultiLayout.week_ceiling)
            ramp = getattr(ctx.layout, "week_ceiling", None)
            if ramp is not None and not w.history:
                w.target = Meters(
                    min(float(w.target), max(float(last_normal), float(ramp("run", w, float(ctx.km0), float(ceiling)))))
                )
            # 1.2.0 final review V2-3: peak_capped is dated at the first week the ceiling holds after the ramp
            # (before, the first week growth alone passed it, which the ramp could hold far under it)
            if over and w.target >= ceiling - EPS_M:
                if not capped_warned and ctx.ceiling_note is not None:
                    capped_warned = True
                    ctx.warnings.append(
                        {
                            "id": "peak_capped",
                            "dates": [w.start.isoformat()],
                            "detail": f"weekly km held at {km(ceiling)} km: {ctx.ceiling_note}"
                            + (f", never under the start {km(ctx.km0)} km" if ceiling <= ctx.km0 + EPS_M else "")
                            + "; deloads still apply",
                        }
                    )
                    if ceiling <= ctx.km0 + EPS_M:
                        held = ctx.warnings[-1]
                if not capped_warned:
                    capped_warned = True
                    pc = by_distance(r, ctx.inputs.rules_distance, "peak_ceiling")
                    ctx.warnings.append(
                        {
                            "id": "peak_capped",
                            "dates": [w.start.isoformat()],
                            "detail": f"weekly km held at {km(ceiling)} km, the larger of {pc['of_max_week']} x the "
                            f"biggest week of the last {r['history_weeks']} ({km(biggest)} km) and the start "
                            f"{km(ctx.km0)} km + {pc['over_km0_km']} km; deloads still apply",
                        }
                    )
            long_m = long_cap(ctx, w.target, step_ref, 0.0 if gap else None)
            full_m = long_cap(ctx, w.target, step_ref) if gap else long_m
            if late_cap is not None:
                long_m = Meters(min(long_m, late_cap))
            if late_full is not None:
                full_m = Meters(min(full_m, late_full))
            w.long_target = _floor_m(long_m)
            w.long_full = _floor_m(min(full_m, w.target))
        elif w.kind == "deload":
            w.factor = float(r["deload_factor"])
            w.target = Meters(last_placed * w.factor)
            if (
                prev_week is not None
                and prev_week.kind == "normal"
                and not w.history
                and not any(d in ctx.inputs.blocked_dates for d in prev_week.days())
            ):
                # L1 (1.2.0 decision): under the normal week before it as placed before the load cap's cut
                # (the cap cuts the deload on its own), with what its calendar and rule 7 count
                w.target = Meters(
                    min(
                        float(w.target),
                        max(
                            0.0,
                            _planned(prev_week)
                            + acwr_taken(prev_week)
                            + prev_week.cal_credit
                            + prev_week.b_cut
                            - 100.0,
                        ),
                    )
                )
            w.long_target = _floor_m(ref_long * w.factor)
        elif w.kind == "b_race":
            factors = [ctx.window_factor(d) for d in w.days()]
            w.factor = sum(1.0 if f is None else f for f in factors) / 7.0
            w.target = Meters(last_placed * w.factor)
            w.long_target = _floor_m(ref_long * w.factor)
        elif w.kind == "taper":
            w.factor = float(r["taper_factor"])
            w.target = Meters(min((peak_placed or last_placed) * w.factor, last_placed))
            w.long_target = _floor_m(ref_long * w.factor)
        else:  # race week: no long run
            w.factor = float(r["race_week_factor"])
            # pro rata to the days before the race: no run after it
            w.target = Meters((peak_placed or last_placed) * w.factor * (ctx.inputs.race_date - w.start).days / 7.0)
            w.long_target = Meters(0.0)
        w.long_target = _floor_m(min(w.long_target, w.target))  # never more than the whole week
        if late_cap is not None and w.kind != "normal":
            w.long_target = _floor_m(min(w.long_target, late_cap))
        if w.long_target < float(r["easy_min_km"]) * 1000.0:
            if (
                w.kind == "deload"
                and not w.history
                and w.long_target > 0
                and w.long_ref >= float(r["easy_min_km"]) * 1000.0 - EPS_M
            ):
                # long_said (5.6's sibling, owner's Claude-app test): a deload whose long run the factor takes
                # under the easy minimum says so (the plan's sessions are unchanged)
                ctx.warnings.append(
                    {
                        "id": "long_run_dropped",
                        "dates": [w.start.isoformat()],
                        "detail": (
                            f"week {w.number}: the deload's long run ({km(w.long_target)} km) is under the "
                            f"{km(float(r['easy_min_km']) * 1000.0)} km easy minimum: easy runs instead"
                        ),
                    }
                )
            w.long_target = Meters(0.0)  # no long run under the easy minimum: the easy runs take the week
        if w.kind != "normal":
            w.long_full = w.long_target
            if peak_full > peak_long + EPS_M and w.kind != "race":
                # a gap week lowered the peak long run this week scales: rule 7 cuts from the long run it would
                # scale without the gap (a reduced week left with no long run under the easy minimum included)
                full = Meters(min(peak_full * w.factor, w.target))
                if late_full is not None:
                    full = Meters(min(full, late_full))
                full = _floor_m(full)
                if full >= float(r["easy_min_km"]) * 1000.0:
                    w.long_full = Meters(max(w.long_target, full))
        cap_km: Optional[float] = None
        cap_n = 0
        if (
            w.kind == "normal"
            and capacity is not None
            and not w.history
            and (calendar_week(w, ctx) or closed_days(w, ctx))
        ):
            cap_km, cap_n = capacity(w)
        dry_clean = clean(w) if clean is not None and w.kind == "normal" and not w.history else None
        place(w)
        if not w.history:
            _lost_after_cap(w, ctx)
            enforce_acwr(w, ctx)  # item 12: run km cut (never raised) while the planned ratio passes 1.3
        longs = [s for s in w.sessions if s.role == "long"]
        placed = max((s.distance for s in longs), default=0.0)
        if longs:  # the long run may have moved a day: "late" is decided on the day it is on (fill_week caps it)
            late = (ctx.inputs.race_date - longs[0].date).days < int(r["late_long_days"])
        if w.kind == "normal":
            counted = [s for s in w.sessions if s.counts]
            # an ACWR cut is not a shortfall either (the next week is checked again): the km before it count
            got, n_got = float(sum(s.distance for s in counted)), len(counted)
            if w.acwr_from[0] > got:
                got, n_got = w.acwr_from
            got += w.b_cut  # nor is what rule 7 took off a long run before or after a B race
            # plan_review's cut of a rebuilt week does count: the week grows the next ones at its cut size
            # (review_cut is added back for week_base's rounding allowance, then taken off)
            if not (w.history and w.base_known):
                # (the capacity's own sessions each round down 100 m too: the larger count is the allowance)
                w.base = week_base(w.target, got + w.review_cut, max(n_got, cap_n), cap_km)
                raw = w.base  # the base before the floor: what the reduced weeks scale
                # release review RL-4: a quality run shorter than the easy run its day would hold is no
                # shortfall the weeks after grow from (the base_placed rule: the reduced weeks still scale raw)
                w.q_credit = quality_credit(w, ctx, got) if not w.history else 0.0
                if w.q_credit > 0:
                    w.base = Meters(
                        max(
                            float(w.base),
                            week_base(w.target, got + w.q_credit + w.review_cut, max(n_got, cap_n), cap_km),
                        )
                    )
                floor = min(float(w.target), base_floor(ctx))
                if w.base < floor - EPS_M and dry_clean is not None:
                    # rule 2's floor, at most what a clean week of these run days places at its size: a
                    # shortfall the easy-run cap or the run days would repeat every week is no fallback, and
                    # the weeks after it grow from the km it got
                    long_m = long_cap(ctx, Meters(floor), step_ref, 0.0 if gap else None)
                    if late_cap is not None:
                        long_m = Meters(min(long_m, late_cap))
                    long_m = _floor_m(min(long_m, w.long_target, floor))
                    if long_m < float(r["easy_min_km"]) * 1000.0:
                        long_m = Meters(0.0)
                    floor = min(floor, dry_clean(Meters(floor), long_m))
                w.base = Meters(max(float(w.base), floor))
                if w.review_cut > 0:  # at most what the week has after the cut
                    w.base = Meters(max(0.0, min(w.base - w.review_cut, got)))
                    raw = Meters(max(0.0, min(raw - w.review_cut, got)))
                if w.history and ctx.stored_targets and (ctx.derive_until is None or w.start < ctx.derive_until):
                    w.base = _derived_base(w, ctx, ceiling)
                if not w.history:
                    w.base_placed = Meters(raw) if raw < w.base - EPS_M else None
            # (a stored week keeps the one plan_basis stored with it)
            last_placed = w.base if w.base_placed is None else Meters(min(w.base_placed, w.base))
            last_normal = w.base
            peak_placed = Meters(max(peak_placed, last_placed))
        prev_week = w
        if longs and w.kind == "normal":
            gap = False  # the return week is placed: the +2 km step resumes from it
        elif not longs and long_gap(w, ctx):
            gap = True
        if w.kind == "normal" and not late and longs:
            # the step counts from the last normal week's long run as placed (a cut one included), not the
            # longest so far; one rule 7 holds around a B race is a planned hold, like a reduced week's
            if step_counts(ctx, longs[0], ctx.all_weeks):
                last_long = Meters(placed)
            peak_long = Meters(max(peak_long, placed))
            ctx.peak_long = peak_long
            peak_full = Meters(max(peak_full, placed + max(0.0, float(w.long_full) - float(w.long_target))))
            ctx.peak_full = peak_full
    if held is not None:
        _held_under(held, weeks, ceiling)


def _held_under(held: Dict[str, Any], weeks: Sequence[Week], ceiling: float) -> None:
    """The peak_capped warning of a ceiling held at the start (a triathlon's split under the history) says
    "never under the start", which reads as the weekly km never going under it. When later normal weeks target
    less, following earlier weeks that ended short of their target (volume_capped: the week layout or the run
    days keep them under it, and the weeks after grow from what they placed), the warning names those weeks
    (release review RL-4: a sprint's brick weeks placed less than their target, the later targets fell under the
    start, and the warning still said "held at the start, never under the start"). A quality run shorter than the easy run its day
    would hold is no such shortfall (quality_credit): what is left is the run days the layout leaves, every easy
    run on them at the easy cap."""
    after = held["dates"][0]
    under = [
        w
        for w in weeks
        if w.kind == "normal" and not w.history and w.start.isoformat() > after and w.target < ceiling - 100.0
    ]
    if not under:
        return
    held["detail"] = (
        str(held["detail"]).replace("; deloads still apply", "")
        + f" as a ceiling; {len(under)} normal week(s) from {under[0].start.isoformat()} target less "
        f"(down to {km(min(w.target for w in under))} km): they grow from the weeks before them "
        f"as placed, which ended short of their target with every easy run at the easy cap on the run days "
        f"the week layout leaves (volume_capped; a quality run shorter than an easy run counts as "
        f"placed); deloads still apply"
    )


def quality_base(q: str) -> str:
    """The session role of a quality kind: "<role>_short" -> role."""
    return q[: -len("_short")] if q.endswith("_short") else q


def hard_quality(q: str) -> bool:
    """A quality kind that is a hard session (threshold, intervals, marathon pace, or a short one of them)."""
    return quality_base(q) in QUALITY_ROLES


def assign_quality(weeks: List[Week], ctx: Context) -> None:
    """Each week's quality kinds from the distance's quality_mix (rules v4; the marathon and half table is the
    v3 one): base weeks the first entry for the first half of them, then the second; build and peak weeks the
    entries in turn; taper and race weeks the first. A deload keeps the first kind, a B week none, and
    quality_per_week takes the first ones (race week: its hard kinds; with 0, strides instead).

    A base deload runs the kind of the normal base week before it (the first entry before any; rules v7, the
    owner's 1.2.3 app test, card 3.4): the deload counts in the first half, so with three normal weeks and a
    deload in a base of five or six the change to threshold fell on the deload, the plan's first threshold run in a
    reduced week after three weeks of strides. The normal weeks keep their kinds.

    rotate_one_quality (1.2.0 live test B4, a plan of several sports: plan_multi._run_rules): with one quality
    run a week, a build or peak week takes the phase's threshold and interval kinds in turn (marathon pace stays
    out: a triathlon's run is not run at a standalone race's pace) instead of the first kind every week; before,
    a 70.3's run did the same threshold session every week of its build and peak."""
    mix = ctx.rules["quality_mix"]
    rotate = bool(ctx.rules.get("rotate_one_quality")) and ctx.inputs.quality_per_week == 1
    base_n = sum(1 for w in weeks if w.phase == "base")
    seen = {"base": 0, "build": 0, "peak": 0}
    turn = 0  # the normal build and peak weeks with a quality run so far (rotate_one_quality)
    base_ran: Optional[Tuple[str, ...]] = None  # the kinds of the last normal base week (rules v7)
    for w in weeks:
        q: Tuple[str, ...] = ()
        if w.phase in seen:
            entries = mix[w.phase]
            i = seen[w.phase]
            if w.phase == "base":
                q = tuple(entries[0] if i < (base_n + 1) // 2 or len(entries) < 2 else entries[1])
                if w.kind == "normal":
                    base_ran = q
                elif w.kind == "deload":
                    q = base_ran if base_ran is not None else tuple(entries[0])
            else:
                q = tuple(entries[i % len(entries)])
                kinds = list(dict.fromkeys(k for group in entries for k in group if k in ("threshold", "intervals")))
                if rotate and w.kind == "normal" and len(kinds) > 1:
                    q = (kinds[turn % len(kinds)],)
                    # the turn moves on only in a week whose layout holds a quality run, so a run that takes
                    # turns with the swim week by week still rotates
                    turn += int(getattr(ctx.layout, "week_quality", {}).get(w.start, {}).get("run", 1) > 0)
            seen[w.phase] += 1
        elif w.kind in ("taper", "race"):
            q = tuple(mix[w.kind][0])
        if w.kind == "deload":
            q = q[:1]
        if w.kind == "b_race":
            q = ()
        if w.kind != "race":
            q = q[: max(0, ctx.inputs.quality_per_week)]
        elif any(hard_quality(x) for x in q):
            hard = [x for x in q if hard_quality(x)][: max(0, ctx.inputs.quality_per_week)]
            q = tuple(hard) or ("strides",)
        w.quality = q


def _adjacent_ok(day: dt.date, hard_days: Set[dt.date]) -> bool:
    return (day - dt.timedelta(days=1)) not in hard_days and (day + dt.timedelta(days=1)) not in hard_days


def long_run_weekday(inputs: PlanInputs) -> int:
    """Rule 6: the weekday the long runs go on. The long-run day, or, when it is a rest day or not a run day,
    the run day nearest to it within the week (the later of two equally near)."""
    run_days = set(inputs.run_days) - set(inputs.rest_days)
    if inputs.long_run_day in run_days or not run_days:
        return inputs.long_run_day
    return min(run_days, key=lambda d: (abs(d - inputs.long_run_day), -d))


def long_day_options(w: Week, ctx: Context) -> List[dt.date]:
    """Rule 6: the days of week `w` its long run may go on, best first: the long-run day, the day before, the
    day after. When the long-run day is a rest day or not a run day, every run day of the week, nearest to it
    first (the later of two equally near), so a weekend rest never leaves the plan without long runs."""
    i = ctx.inputs
    pref = w.start + dt.timedelta(days=i.long_run_day)
    if long_run_weekday(i) == i.long_run_day:
        return [pref, pref - dt.timedelta(days=1), pref + dt.timedelta(days=1)]
    run_days = set(i.run_days) - set(i.rest_days)
    days = [w.start + dt.timedelta(days=k) for k in sorted(run_days)]
    return sorted(days, key=lambda d: (abs((d - pref).days), -d.toordinal()))


def place_week(w: Week, ctx: Context, hard_before: Set[dt.date]) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
    """(long run day, [(quality role, day)]) for week `w`: no two hard-or-long days touch, counting fixed
    sessions, the races and `hard_before` (the plan's hard days so far). Fallbacks, in order: drop Q2, move the
    long run one day, turn Q1 into strides, drop the long run; each adds a warning with dates. A multisport plan
    (ctx.layout) takes its days from the week layout instead (plan_multi.MultiLayout.place)."""
    if ctx.layout is not None:
        placed_days: Tuple[Optional[dt.date], List[Tuple[str, dt.date]]] = ctx.layout.place(w, ctx)
        return placed_days
    days = [d for d in w.days() if ctx.runnable(d)]
    if not days and any(ctx.open_day(d) for d in w.days()):
        # every run day of the week is blocked: one warning, not the fallbacks of a week that has days
        ctx.warnings.append(
            {
                "id": "no_runs_blocked",
                "dates": [w.start.isoformat(), w.end.isoformat()],
                "detail": "no runs planned this week: every run day is a blocked date",
            }
        )
        return None, []
    gap = int(ctx.rules["last_quality_days_before_race"])
    free = [d for d in days if ctx.window_factor(d) is None and (ctx.inputs.race_date - d).days >= gap]
    taken = set(hard_before) | {
        d for d in w.days() + [w.start - dt.timedelta(days=1), w.end + dt.timedelta(days=1)] if ctx.event_hard(d)
    }
    want_long = w.long_target > 0
    options = long_day_options(w, ctx)
    if want_long and w.kind == "b_race":
        want_long = any(d in free for d in options[:3])
    pref = options[0]
    # D-cal: never within CALENDAR_LONG_GAP_DAYS of another week's long calendar run
    near = {d: near_calendar_long(ctx.fixed, "run", d, w, float(w.long_target)) for d in options} if want_long else {}
    long_opts: List[Optional[dt.date]] = (
        [d for d in options if d in free and w.start <= d <= w.end and near.get(d) is None] if want_long else [None]
    )
    # rules v5 (V2-F10): a day with no hard or long calendar session first (the order is otherwise rule 6's): the
    # long run shares a calendar session's day only when no other day fits
    long_opts.sort(key=lambda d: d is not None and ctx.fixed_hard(d))
    if want_long and not long_opts:
        hit = next(
            (f for d in options if d in free and w.start <= d <= w.end for f in [near.get(d)] if f is not None), None
        )
        if hit is not None:  # the days a long run had are all near a calendar long run: said, not long_dropped
            ctx.warnings.append(calendar_near_warning("run", hit, w))
            want_long, long_opts = False, [None]
    hard_q = [q for q in w.quality if hard_quality(q)]
    soft_q = [q for q in w.quality if q == "strides"]

    def try_place(long_day: Optional[dt.date], qs: Sequence[str]) -> Optional[List[Tuple[str, dt.date]]]:
        if long_day is not None and not _adjacent_ok(long_day, taken):
            return None
        used = set(taken) | ({long_day} if long_day else set())
        cands = [d for d in free if d != long_day and d not in used]
        for combo in itertools.combinations(cands, len(qs)):
            busy = set(used)
            ok = True
            for d in combo:
                if not _adjacent_ok(d, busy) or d in busy:
                    ok = False
                    break
                busy.add(d)
            if ok:
                return list(zip(qs, combo))
        return None

    attempts: List[Tuple[Optional[dt.date], List[str], str]] = []

    def moved(day: Optional[dt.date]) -> str:
        # off the long-run day, whatever the reason (blocked, a rest or non-run day, a B window, hard days)
        return "long_moved_" if day is not None and day != pref else ""

    if long_opts:
        for alt in long_opts:
            attempts.append((alt, hard_q, moved(alt).rstrip("_")))
            if len(hard_q) > 1:
                attempts.append((alt, hard_q[:1], moved(alt) + "q2_dropped"))
        for alt in long_opts:
            attempts.append((alt, [], moved(alt) + "q1_to_strides" if hard_q else moved(alt).rstrip("_")))
    if not want_long or not long_opts:
        attempts.append((None, hard_q, "long_dropped" if want_long else ""))
        if len(hard_q) > 1:
            attempts.append((None, hard_q[:1], "long_dropped_q2_dropped" if want_long else "q2_dropped"))
        attempts.append(
            (
                None,
                [],
                ("long_dropped_" if want_long else "") + "q1_to_strides"
                if hard_q
                else ("long_dropped" if want_long else ""),
            )
        )
    for long_day, qs, why in attempts:
        placed = try_place(long_day, qs)
        if placed is None:
            continue
        if why:
            for part in _why_parts(why):
                ctx.warnings.append(
                    {
                        "id": part,
                        "dates": [w.start.isoformat(), w.end.isoformat()],
                        "detail": _long_moved_text(pref, ctx, near.get(pref), long_day)
                        if part == "long_moved"
                        else _FALLBACK_TEXT[part],
                    }
                )
        if "q1_to_strides" in why or (len(qs) < len(hard_q) and not qs):
            soft_q = ["strides"] + soft_q
        # strides: on any free run day left
        used = set(d for _, d in placed) | ({long_day} if long_day else set())
        for q in soft_q[:1]:
            spot = next(
                (d for d in days if d not in used and (ctx.window_factor(d) is None or d in _mini_days(ctx))), None
            )
            if spot is not None:
                placed.append((q, spot))
        return long_day, placed
    # no attempt fits (every long-run day next to a hard calendar session or race): said, not a week without its
    # long run and quality and no word (long_said; a run plan beside hard calendar rides every day)
    for part in (["long_dropped"] if want_long else []) + (["q1_dropped"] if hard_q else []):
        ctx.warnings.append(
            {"id": part, "dates": [w.start.isoformat(), w.end.isoformat()], "detail": _FALLBACK_TEXT[part]}
        )
    return None, []


def _long_moved_text(
    pref: dt.date, ctx: Context, near: Optional[FixedSession] = None, day: Optional[dt.date] = None
) -> str:
    """long_moved's reason: the long-run day blocked, closed to a run (a rest day, the calendar's run, a B race)
    or in a B race's window, or (D-cal) near another week's long calendar run; else the hard-day spacing (re-review
    of the owner's second live test: a long run that left its blocked Sunday said "to keep hard days apart").
    Rules v5 (V2-F10): a long run that moved onto the day of a hard or long calendar session (`day`) says that it
    shares the day: a runs-only plan beside long calendar rides on Saturdays moved the long run from Sunday to
    the ride's Saturday "to keep hard days apart"."""
    shared = [f for f in ctx.fixed.get(day, ()) if f.hard or f.long] if day is not None else []
    if shared:
        f = shared[0]
        return (
            f"the long run moved off its day ({pref.isoformat()}) to {day.isoformat() if day else ''}, the day "
            f"of the {'long' if f.long else 'hard'} {CALENDAR_NOUN.get(f.sport, 'session')} on the calendar: no "
            f"other day of the week keeps it a day apart from the hard and long sessions around it"
        )
    if near is not None:
        return (
            f"the long run moved off its day: {pref.isoformat()} is within {CALENDAR_LONG_GAP_DAYS} days of the "
            f"long run on the calendar on {near.date.isoformat()}"
        )
    if pref in ctx.inputs.blocked_dates:
        return f"the long run moved off its day: {pref.isoformat()} is blocked"
    if not ctx.open_day(pref):
        return f"the long run moved off its day: {pref.isoformat()} is not open for a run"
    if ctx.window_factor(pref) is not None:
        return f"the long run moved off its day: {pref.isoformat()} is in a B race's window"
    return _FALLBACK_TEXT["long_moved"]


_FALLBACK_TEXT = {
    "q2_dropped": "the second quality session did not fit without two hard days in a row",
    "long_moved": "the long run moved one day to keep hard days apart",
    "q1_to_strides": "the quality session became strides to keep hard days apart",
    "q1_dropped": "the quality session did not fit without two hard days in a row, and no strides run took its place",
    "long_dropped": "no day for the long run without two hard days in a row (or the days are blocked)",
}


def _why_parts(why: str) -> List[str]:
    out = []
    for part in ("long_dropped", "long_moved", "q2_dropped", "q1_to_strides"):
        if part in why:
            out.append(part)
    return out


def _week_less_blocked(
    w: Week,
    dry: Week,
    ctx: Context,
    dry_ctx: Context,
    blocked: Set[dt.date],
    fixed: Sequence[Session],
    hard_before: Set[dt.date],
) -> None:
    """Rule 11 for a week whose blocked dates hold only easy or strides runs (or no run) in the same week
    without them (`dry`, filled on dry_ctx): w is that week less the runs on its blocked dates, with every
    warning it gave. A blocked date that holds no run there changes nothing, one that holds an easy or strides
    run removes that run alone; rule 4 (80% easy) then runs on what is left."""
    for f in dataclasses.fields(Week):
        setattr(w, f.name, getattr(dry, f.name))
    kept = {id(s) for s in fixed}
    n_warn = len(ctx.warnings)
    ctx.warnings.extend(dry_ctx.warnings)
    gone = [s for s in w.sessions if s.date in blocked and id(s) not in kept]
    if gone:
        w.sessions = [s for s in w.sessions if all(s is not g for g in gone)]
        long_run = next((s for s in w.sessions if s.role == "long"), None)
        held = (
            float(long_run.distance)
            if long_run is not None
            and any(x["id"] == "b_race_capped" and x["dates"] == [long_run.date.isoformat()] for x in dry_ctx.warnings)
            else None
        )
        _limit_easy_share(w, w.sessions, ctx, estimate_rest=False, extra=fixed, held_long=held)
    _q1_said(w, ctx, n_warn, kept)
    for s in w.sessions:
        if s.hard_or_long:
            hard_before.add(s.date)


def _q1_said(w: Week, ctx: Context, n_warn: int, carried_ids: Set[int]) -> None:
    """Q1 turned into strides, but no strides run was planned (no free run day for it, rule 11's ceiling on a
    day the week leaves without a run when nothing is blocked, a blocked strides day, or a week too small):
    the week's warnings from n_warn on say so."""
    if any(s.role == "strides" and id(s) not in carried_ids for s in w.sessions):
        return
    for k in range(n_warn, len(ctx.warnings)):
        if ctx.warnings[k]["id"] == "q1_to_strides":
            ctx.warnings[k] = {
                "id": "q1_dropped",
                "dates": ctx.warnings[k]["dates"],
                "detail": _FALLBACK_TEXT["q1_dropped"],
            }


def fill_week(
    w: Week,
    ctx: Context,
    hard_before: Set[dt.date],
    index: Dict[str, int],
    carried: Optional[Sequence[Session]] = None,
    past_m: float = 0.0,
) -> None:
    """Week w's sessions. carried (a rebuilt plan's current week, rule 1): the stored sessions of its days up to
    today, kept as they are; only the days after today are planned (ctx.opens_after is today then), around them:
    their hard days count for the spacing, a long run or quality kind among them is not planned again, and the
    days after today get the week's target less past_m (the km of the days up to today)."""
    r, paces = ctx.rules, ctx.paces
    w.easy_runs_fewer = w.easy_runs_merged = 0
    # rule 11: a blocked date drops its share and no other day runs more than it would without the block (a
    # blocked day can take the long run's spot, and an even split of the whole week then tops the split of
    # what the long run left); the same week filled with no blocked dates gives each day's ceiling (0 on a day
    # it leaves without a run: a blocked date that keeps the long run off its day moves no km to a free one)
    ceiling: Optional[Dict[dt.date, float]] = None
    dry: Optional[Week] = None
    w.blocked_lost, w.blocked_dry, w.blocked_capped, w.blocked_moves = [], None, {}, {}
    if any(d in ctx.inputs.blocked_dates for d in w.days()):
        dry_ctx = dataclasses.replace(ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), warnings=[])
        dry = dataclasses.replace(w, sessions=[])
        fill_week(dry, dry_ctx, set(hard_before), dict(index), carried, past_m)
        ceiling = {s.date: float(s.distance) for s in dry.sessions if s.counts}
        # rules v5 (item 5 of the edge cases): a blocked date that takes only an easy or strides run of the week
        # without it (or no run) keeps that week: the long run, the quality sessions and the other easy runs
        # stay as they are there (_week_less_blocked). Before v5 the days were laid out again without the
        # blocked one, so blocking the day of a quality slot too small for its session (an easy run there) moved
        # the long run to a day the week without the block leaves free. (1.2.2 review: the first v5 build kept
        # the layout only and filled the week again, with the long run cut to the length it has after it
        # yields to an easy run; the fill then saw enough km left and never placed that easy run, so a blocked
        # date holding no run took an easy run off another day.)
        blocked = {d for d in w.days() if d in ctx.inputs.blocked_dates}
        ours = [s for s in dry.sessions if s.date in blocked and all(s is not c for c in carried or ())]
        free = _free_dry(w, ctx, dry, dry_ctx, hard_before, index, carried, past_m)
        lost = [
            (s.date, s.role, float(s.distance))
            for s in free.sessions
            if s.date in blocked and s.role in EASY_ROLES and all(s is not c for c in carried or ())
        ]
        if ctx.layout is None and {s.role for s in ours} <= set(EASY_ROLES):
            kept = list(dry.sessions)
            _week_less_blocked(w, dry, ctx, dry_ctx, blocked, list(carried or ()), hard_before)
            w.blocked_lost, w.blocked_dry = lost, kept
            return
        w.blocked_lost, w.blocked_dry = lost, list(dry.sessions)
    fixed = list(carried or [])
    quality, long_target = w.quality, w.long_target
    if carried is not None:
        w.quality = quality_left(w.quality, fixed)
        if any(s.role == "long" for s in fixed):
            w.long_target = Meters(0.0)
    # D-cal (1.2.0 app test 1.5): the calendar's long run is the week's long run, each hard calendar run one of its
    # quality runs; the long run's share of the week stays off the easy runs (cal_credit)
    cal = calendar_stand_ins(ctx.fixed, "run", w, float(w.long_target))
    cal_credit = 0.0
    long_credit = 0.0
    if cal.long is not None and w.long_target > 0:
        # the long run without rule 3's gap (long_full): a blocked date that lowers it moves no km to the easy runs
        cal_credit = long_credit = float(max(w.long_target, w.long_full))
        w.long_target = Meters(0.0)
        ctx.warnings.append(calendar_long_warning("run", cal.longs, cal_credit))
    # C1: every calendar run of the week counts toward its km (calendar_credit), not only a long one's share
    bound = ctx.opens_after or ctx.snapshot.today
    nominal = [
        d
        for d in w.days()
        if d.weekday() in ctx.inputs.run_days
        and d.weekday() not in ctx.inputs.rest_days
        and bound < d < ctx.inputs.race_date
    ]
    easy_speed = paces.mid("easy") if paces.lt is not None else None
    cal_vol, cal_counted = calendar_credit(
        ctx.fixed,
        "run",
        w,
        bound,
        ctx.inputs.race_date,
        float(long_target),
        float(w.target) / max(1, len(nominal)),
        lambda f: f.minutes * 60.0 * easy_speed if f.minutes and easy_speed else None,
    )
    if cal_vol > cal_credit:
        cal_credit = min(float(w.target), cal_vol)
    if cal.hard:
        w.quality, cal_used = calendar_quality_left(w.quality, cal.hard, hard_quality)
        if cal_used:
            ctx.warnings.append(calendar_quality_warning("run", cal_used))
    w.cal_credit = cal_credit
    w.sessions = list(fixed)
    n_warn = len(ctx.warnings)
    try:
        long_day, placed = place_week(w, ctx, hard_before)
        near = near_calendar_long(ctx.fixed, "run", long_day, w, float(w.long_target)) if long_day is not None else None
        if near is not None:  # a week layout's long-run day next to another week's calendar long run
            ctx.warnings.append(calendar_near_warning("run", near, w))
            long_day = None
    finally:
        w.quality, w.long_target = quality, long_target
    sessions: List[Session] = []
    w.b_cut = 0.0
    b_rest = 0.0  # a long run rule 7 holds under the easy minimum: the km it keeps, for the easy runs
    held_long: Optional[float] = None  # a long run rule 7 holds: no easy run that week is longer (live test A5)
    long_most: Optional[float] = None  # the longest the long run may grow to take an easy run's excess (rules v7)
    easy_max = Meters(_floor_m(easy_cap(paces, r)))
    cal_room = float(w.target) - past_m - cal_credit  # C1: the km the calendar leaves the plan's own runs
    long_gone = False
    if long_day is not None and cal_credit > long_credit and w.long_target > _floor_m(max(0.0, cal_room)):
        # C1: the long run fits in what the calendar leaves, or there is none (calendar_volume says so)
        if _floor_m(max(0.0, cal_room)) < float(r["easy_min_km"]) * 1000.0:
            long_day, long_gone = None, True
    if long_day is not None:
        # rule 3 on the day the long run landed (it may have moved into the last 21 days): capped before the
        # 80% easy check and the easy runs, which then fill the week's km
        long_m = w.long_target
        if cal_credit > long_credit:
            long_m = Meters(min(long_m, _floor_m(max(0.0, cal_room))))
        late_cap = late_long_limit(ctx, long_day)
        if late_cap is not None:
            long_m = _floor_m(min(long_m, late_cap))
        # rule 7 around a B race: the km it takes off stay off (b_cut), the easy runs do not fill them; the cut
        # counts from the long run the week would have without rule 3's gap (long_full), so a blocked date
        # that lowers this long run moves no km to the easy runs
        late_full = late_full_limit(ctx, long_day)
        full_m = Meters(max(long_m, _floor_m(min(w.long_full, late_full)) if late_full is not None else w.long_full))
        b_cap, soon = b_long_limit(ctx, long_day)
        role, new_m, rule7_m = "long", long_m, full_m
        if soon is not None:
            role, new_m, rule7_m = "easy", Meters(min(long_m, easy_max)), Meters(min(full_m, easy_max))
        elif b_cap is not None:
            new_m, rule7_m = Meters(min(long_m, _floor_m(b_cap))), Meters(min(full_m, _floor_m(b_cap)))
        dropped = new_m < float(r["easy_min_km"]) * 1000.0  # under the easy minimum: no run that day
        w.b_cut = float(full_m - rule7_m)
        if new_m < long_m:
            ctx.warnings.append(
                {
                    "id": "b_race_capped",
                    "dates": [long_day.isoformat()],
                    "detail": (
                        f"the long run is an easy run: under {r['b_race']['long_after_min_days'][soon.kind]} days "
                        f"after the B race on {soon.date.isoformat()}"
                    )
                    if soon is not None and not dropped
                    else f"the long run is held at {km(new_m)} km, "
                    f"{b_long_reason(ctx, long_day) or 'around a B race'}; the km are not made up"
                    if not dropped
                    else f"no long run: around the B race it would be under {km(r['easy_min_km'] * 1000.0)} km; "
                    f"the km it loses are not made up",
                }
            )
        elif dropped and w.kind in ("normal", "deload"):  # long_said: rule 3's late limit took it under the minimum
            ctx.warnings.append(
                {
                    "id": "long_run_dropped",
                    "dates": [w.start.isoformat()],
                    "detail": (
                        f"week {w.number}: the long run ({km(new_m)} km) is under the {km(r['easy_min_km'] * 1000.0)} km "
                        f"easy minimum: within {r['late_long_days']} days of the race a long run is at most "
                        f"{float(r['late_long_of_peak']):g} x the peak long run; easy runs instead"
                    ),
                }
            )
        if not dropped:
            sessions.append(make_session(session_key(long_day), long_day, role, new_m, paces, r))
            if role == "long" and new_m < long_m:
                held_long = float(new_m)
            elif role == "long" and ctx.long_share_max is None:  # (no triathlon: _cap_at_long_run)
                long_most = _long_most(
                    w,
                    ctx,
                    [
                        float(c)
                        for c in (max(0.0, cal_room) if cal_credit > long_credit else None, late_cap, b_cap)
                        if c is not None
                    ],
                )
        else:
            b_rest = float(rule7_m)  # what rule 7 kept of the long run without the gap (new_m with no gap)
    elif w.long_target <= 0 < w.long_full and not w.history:
        # a reduced week whose long run a gap week took under the easy minimum (long_full: the one it would have
        # without the gap): rule 7 still cuts what it would have cut, so the blocked date moves no km to the
        # easy runs
        day = w.start + dt.timedelta(days=long_run_weekday(ctx.inputs))
        b_cap, soon = b_long_limit(ctx, day)
        full_m = w.long_full
        rule7_m = (
            Meters(min(full_m, easy_max))
            if soon is not None
            else Meters(min(full_m, _floor_m(b_cap)))
            if b_cap is not None
            else full_m
        )
        w.b_cut = float(full_m - rule7_m)
        if w.b_cut > 0:
            b_rest = float(rule7_m)
    for role, day in placed:
        if role == "strides":
            continue
        short = role.endswith("_short")
        real = quality_base(role)
        work = quality_work(real, w.target, r, short=short)
        if work is None:
            ctx.warnings.append(
                {
                    "id": "quality_too_small",
                    "dates": [day.isoformat()],
                    "detail": f"the week is too small for {a_an(real)} session",
                }
            )
            continue
        sessions.append(make_session(session_key(day), day, real, Meters(0.0), paces, r, work))
    used = {s.date for s in sessions}
    strides_day = next((d for role, d in placed if role == "strides"), None)
    # Easy days: every runnable day left; mini-taper days carry strides ("strides only").
    # A blocked date keeps its share of the week's km and drops it: the other days do not make it up.
    easy_days = [d for d in w.days() if ctx.open_day(d) and d not in used]
    easy_min = float(r["easy_min_km"]) * 1000.0
    if ceiling is not None:
        # rule 11's ceiling is 0 on a day the week without blocked dates leaves without a run: no easy run goes
        # there, so such a day takes no share of the km either (1.2.3: a blocked quality day moved the quality
        # run onto an easy run's day, the easy km were split over days of ceiling 0 and the week's other easy
        # runs went with them)
        easy_days = [d for d in easy_days if ceiling.get(d, 0.0) >= easy_min]
    _limit_easy_share(w, sessions, ctx, extra=fixed, past_m=past_m, held_long=held_long)
    left = w.target - w.b_cut - sum(s.distance for s in sessions) - past_m - cal_credit
    if b_rest > 0 and easy_days and left < easy_min <= left + w.b_cut:
        # a long run rule 7 holds under the easy minimum leaves the week one easy run of the minimum when its
        # target has room for one: rule 7 takes back only what is past it (a week it would empty is no taper)
        w.b_cut -= easy_min - left
        left = Meters(easy_min)
    if easy_days and left >= easy_min:
        k = _easy_run_count(
            w,
            ctx,
            len(easy_days),
            float(left),
            min([easy_max] + [float(s.distance) for s in sessions if s.role == "long"]),
        )
        # Spread the runs: skip days next to hard days first.
        hard = {s.date for s in sessions + fixed if s.hard_or_long} | {d for d in w.days() if ctx.event_hard(d)}
        ranked = _spread_days(
            sorted(easy_days, key=lambda d: (not _adjacent_ok(d, hard), d))[: k + w.easy_runs_fewer], k, strides_day
        )
        # Rule 7 per day: a B window day (mini-taper 0.6, recovery 0.5) gets that share of a full day's easy
        # km in the same week; a window day that would fall under the easy minimum is left out (the latest of
        # the lowest share first) and the others share its km. Without window days: an even split.
        weight = {d: ctx.window_factor(d) or 1.0 for d in ranked}
        while (
            len(ranked) > 1
            and _floor_m(left * min(weight[d] for d in ranked) / sum(weight[d] for d in ranked)) < easy_min
        ):
            ranked.remove(max(ranked, key=lambda d: (-weight[d], d)))
        # rules v7 (1.2.4): the free run days the easy minimum leaves without a run (fewer_run_days names the week)
        w.easy_runs_merged = max(0, len(easy_days) - len(ranked) - w.easy_runs_fewer)
        total_w = sum(weight[d] for d in ranked)
        per_day = {d: _floor_m(left * weight[d] / total_w) for d in ranked}
        _spread_rest(w, per_day, float(left))
        if held_long is None:  # (a long run rule 7 holds: the rule below, which keeps the easy runs' km)
            # (not in a week with a blocked date: rule 11's ceiling below holds its runs, and a blocked date never
            # raises another day, the long run included)
            _cap_at_long_run(ctx, sessions, per_day, long_most if ceiling is None else None)
        # a blocked date's share is dropped whatever its size, so it is never "capped" (owner's second live test:
        # a blocked long-run day took the leftover and the week warned that the easy cap stopped it)
        if any(p > easy_max for d, p in per_day.items() if d not in ctx.inputs.blocked_dates):
            per_day = {d: Meters(min(p, _floor_m(easy_max))) for d, p in per_day.items()}
            ctx.warnings.append(
                {
                    "id": "volume_capped",
                    "dates": [w.start.isoformat()],
                    # app test B (1.2.2): with the cap's km, as the rides' text names its 90 min
                    "detail": f"easy runs stop at the easy cap ({km(easy_max)} km), so the week ends below its target",
                }
            )
        _cap_mini_days(per_day, ctx)
        if ceiling is not None:
            per_day = {d: Meters(min(p, ceiling.get(d, 0.0))) for d, p in per_day.items()}
        if (
            held_long is not None
            and long_day is not None
            and any(p > held_long + EPS_M for d, p in per_day.items() if d not in ctx.inputs.blocked_dates)
        ):
            # rule 7: a session labelled long is never shorter than the week's easy runs (live test A5). The
            # held run is an easy run of its km instead and the easy runs keep theirs (1.2.0 final review: the
            # easy runs stopped at the held long run's km, and a 10K lost several km in each held build week
            # for a bike B race, its load low enough for a new load-cap cut in the B week)
            sessions = [
                make_session(s.key, s.date, "easy", s.distance, paces, r)
                if s.date == long_day and s.role == "long"
                else s
                for s in sessions
            ]
            for x in ctx.warnings[n_warn:]:
                if x["id"] == "b_race_capped" and x["dates"] == [long_day.isoformat()]:
                    x["detail"] = (
                        f"the long run is an easy run of {km(held_long)} km, "
                        f"{b_long_reason(ctx, long_day) or 'around a B race'} (no longer than the "
                        f"week's easy runs); the km are not made up"
                    )
            held_long = None
        for day in sorted(ranked):
            if day in ctx.inputs.blocked_dates or per_day[day] <= 0:
                continue
            role = (
                "strides"
                if (day == strides_day or (ctx.window_factor(day) is not None and day in _mini_days(ctx)))
                else "easy"
            )
            sessions.append(make_session(session_key(day), day, role, per_day[day], paces, r))
    for d in w.days():
        if carried is not None and d <= ctx.snapshot.today:
            continue  # the days up to today are the stored version's, races included
        b = ctx.b_race_on(d)
        if b is not None:
            sessions.append(Session(session_key(d, "b"), d, "b_race", Meters(0.0), (), b.kind))
        if d == ctx.inputs.race_date:
            dist = ctx.inputs.race_m
            sessions.append(
                Session(session_key(d, "race"), d, "race", dist, (Step("interval", "distance", float(dist), "mp"),))
            )
    sessions = fixed + sessions
    sessions.sort(key=lambda s: (s.date, s.key))
    w.sessions = sessions
    if sum(s.distance for s in sessions if s.counts) > w.target - (cal_credit - long_credit) + EPS_M:
        # a small week: the fixed parts of the sessions add up past its target (never a carried day); C1: past
        # what the calendar's runs leave of it
        _cap_week(w, Meters(max(0.0, float(w.target) - (cal_credit - long_credit))), ctx, frozen=fixed, keep_long=True)
    if cal_credit > long_credit:
        ctx.warnings.append(calendar_volume_warning("run", cal_counted, cal_vol, float(w.target), long_gone))
    _limit_easy_share(w, w.sessions, ctx, estimate_rest=False, extra=fixed, held_long=held_long)
    _easy_run_on_spare_day(w, ctx, Meters(min(easy_max, held_long)) if held_long is not None else easy_max)
    if ceiling is not None:
        # rule 11 for every easy run, also one a quality slot became (quality_dropped_easy_share): a blocked date
        # that moves the slot to another day moves no km there (a day the week without it leaves free gets none)
        # rule 4 runs again after a cut (a shorter easy run can take the week under 80% easy), and its own easy
        # runs are capped in turn; each pass only shortens or drops sessions, so it ends
        kept_ids = {id(s) for s in fixed}
        for _ in range(10):
            capped: List[Session] = []
            cut = False
            for s in w.sessions:
                top = ceiling.get(s.date, 0.0)
                if id(s) not in kept_ids and s.role in EASY_ROLES and s.distance > top + EPS_M:
                    cut = True
                    if _floor_m(top) < easy_min:
                        continue
                    s = make_session(s.key, s.date, s.role, Meters(_floor_m(top)), paces, r)
                capped.append(s)
            w.sessions = capped
            if not cut:
                break
            _limit_easy_share(w, w.sessions, ctx, estimate_rest=False, extra=fixed, held_long=held_long)
    if held_long is None and b_rest == 0 and past_m == 0:
        _long_run_yields(w, ctx, easy_max)
    if b_rest > 0:
        # rule 7 took that long run whole: what of it no easy run took is its cut too, not a shortfall (the
        # weeks after it do not grow from a week a B race emptied)
        w.b_cut += min(b_rest, max(0.0, float(w.target) - w.b_cut - _planned(w)))
    _q1_said(w, ctx, n_warn, {id(s) for s in fixed})
    if dry is not None:
        w.blocked_lost = (
            w.blocked_lost
            + _runs_displaced(w, free, fixed, set(ctx.inputs.blocked_dates))
            + _quality_displaced(w, free, fixed, ctx.warnings[n_warn:])
        )
        w.blocked_moves = _quality_moves(w, free, fixed)
    for s in w.sessions:
        if s.hard_or_long:
            hard_before.add(s.date)


def _free_dry(
    w: Week,
    ctx: Context,
    dry: Week,
    dry_ctx: Context,
    hard_before: Set[dt.date],
    index: Dict[str, int],
    carried: Optional[Sequence[Session]],
    past_m: float,
) -> Week:
    """blocked_run_dropped's week without blocked dates: `dry` in a plan of runs; in a plan of several sports
    the same week filled on the week's layout searched with no blocked dates (plan_multi.MultiLayout.
    without_blocked). 1.2.3 review (E4): `dry` keeps the layout laid out around the blocked dates, so the
    warning named the blocked date itself and missed the run the moved session took. Only the warning reads
    it; rule 11's ceiling stays `dry`'s."""
    hook = getattr(ctx.layout, "without_blocked", None)
    if hook is None:
        return dry
    free = dataclasses.replace(w, sessions=[])
    with hook(w):
        fill_week(free, dataclasses.replace(dry_ctx, warnings=[]), set(hard_before), dict(index), carried, past_m)
    return free


def _runs_displaced(
    w: Week, dry: Week, fixed: Sequence[Session], blocked: Set[dt.date]
) -> List[Tuple[dt.date, str, float]]:
    """Rule 11 said, for a week laid out again around a blocked date (1.2.3): the easy and strides runs of the
    same week without blocked dates (`dry`) that week w no longer has, on a day that is not blocked: the long
    run or a quality run that left its blocked day took the day (role "<role>_moved"), another session of the
    new layout took it ("<role>_taken"), or the week's km no longer reach it. Less one for each easy run w has
    on a day that holds none in `dry` (the run is kept elsewhere): a day a moved session took is named first,
    then one another session took. A session counts as moved when `dry` has its role or key on a blocked date
    (1.2.3 review: a threshold run moved from an open Tuesday to the day after was said to come off the blocked
    long-run day). (date, role, metres) for blocked_run_warning."""
    carried = {id(s) for s in fixed}
    easy_was = {s.date: s for s in dry.sessions if s.role in EASY_ROLES and id(s) not in carried}
    easy_now = {s.date for s in w.sessions if s.role in EASY_ROLES and id(s) not in carried}
    off = [s for s in dry.sessions if s.date in blocked and s.counts and s.role not in EASY_ROLES]
    hard_now = [s for s in w.sessions if s.counts and s.role not in EASY_ROLES and id(s) not in carried]
    taken = {s.date for s in hard_now}
    moved = {s.date for s in hard_now if any(s.role == o.role or s.key == o.key for o in off)}

    def tag(d: dt.date) -> str:
        return "_moved" if d in moved else "_taken" if d in taken else ""

    gone = sorted(
        (s for d, s in easy_was.items() if d not in easy_now and d not in blocked),
        key=lambda s: (s.date in moved, s.date in taken, s.date),
    )
    return sorted((s.date, s.role + tag(s.date), float(s.distance)) for s in gone[len(easy_now - set(easy_was)) :])


def _quality_displaced(
    w: Week, dry: Week, fixed: Sequence[Session], said: Sequence[Mapping[str, Any]]
) -> List[Tuple[dt.date, str, float]]:
    """Rule 11 said for a quality run (1.2.3 app test): a blocked date that moves a quality run can leave the
    week's second one no day without two hard days in a row. q2_dropped said only that, and blocked_run_dropped
    nothing (an easy run on the day the moved session left offset the easy run it took), so a half marathon week
    lost its 13.0 km mp run and 11 km with no word of the blocked date. When the week's own warnings (`said`)
    have q2_dropped, the quality runs of the same week without blocked dates (`dry`) whose role week w no longer
    has: (date, role + "_q2", metres) for blocked_run_warning. A week without blocked dates that drops its second
    quality run too has none of them to name."""
    if not any(x.get("id") == "q2_dropped" for x in said):
        return []
    carried = {id(s) for s in fixed}
    have = {s.role for s in w.sessions if id(s) not in carried}
    return [
        (s.date, s.role + "_q2", float(s.distance))
        for s in dry.sessions
        if hard_quality(s.role) and s.role not in have and id(s) not in carried
    ]


_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _quality_moves(w: Week, dry: Week, fixed: Sequence[Session]) -> Dict[dt.date, str]:
    """Rule 11 said for a quality run (1.2.3 live rerun): blocked_run_dropped named the mp run a blocked date
    left no day for (_quality_displaced), but not the rest of the week's new layout: the threshold run moved off
    the blocked Tuesday to Wednesday, taking that day's easy run, and Thursday held an easy run in place of the
    mp run, the week 11 km under its target. By the date of each such lost quality run of week w: the quality
    runs of w on another day than in the same week without blocked dates (`dry`) and that day's easy run there
    they took (or the lost run's day), and the easy run w has on the lost run's day (no entry: nothing to say)."""
    carried = {id(s) for s in fixed}
    now = [s for s in w.sessions if s.counts and id(s) not in carried]
    was = [s for s in dry.sessions if s.counts and id(s) not in carried]
    named = {d for d, _role, _m in w.blocked_lost}
    moves: List[Tuple[dt.date, str]] = []
    for s in now:
        before = next((o for o in was if o.role == s.role), None)
        if not hard_quality(s.role) or before is None or before.date == s.date:
            continue
        took = next((o for o in was if o.date == s.date and o.role in EASY_ROLES and o.date not in named), None)
        moves.append(
            (
                s.date,
                f"the {s.role} run moves to {_DAY_NAMES[s.date.weekday()]} {s.date.isoformat()}"
                + (f", taking that day's {km(float(took.distance))} km easy run" if took else ""),
            )
        )
    out: Dict[dt.date, str] = {}
    for d, role, _m in w.blocked_lost:
        if not role.endswith("_q2"):
            continue
        lost = role[: -len("_q2")]
        held = next((s for s in now if s.date == d and s.role in EASY_ROLES), None)
        said = [text + (f", the {lost} run's day" if day == d else "") for day, text in moves] + (
            [f"{_DAY_NAMES[d.weekday()]} holds an easy run of {km(float(held.distance))} km in place of the {lost} run"]
            if held
            else []
        )
        if said:
            out[d] = " (" + ", and ".join(said) + ")"
    return out


def _capped_text(left: Optional[float]) -> str:
    """blocked_run_dropped: what the load cap would leave of a lost run in the week without blocked dates."""
    if left is None:
        return ""
    return (
        f" (the load cap would hold it at {km(left)} km without the blocked date)"
        if left > 0
        else " (the load cap would drop it without the blocked date)"
    )


BLOCKED_RUNS_NAMED = 6  # blocked_run_dropped names up to this many weeks, then counts the rest
# blocked_run_dropped: what took a lost run's day (_runs_displaced's role suffix)
_LOST_HOW = {
    "_moved": ", whose day a session moved off a blocked date takes",
    "_taken": ", whose day the week's new layout gives to another session",
    "_q2": ", the week's second quality run: around the blocked date no day holds it without two hard days in a row",
}


def _lost_role(role: str, w: Week) -> str:
    """blocked_run_dropped: the kind a lost run is named by ("strides " for the week's only strides run, "mp "
    for a quality run, nothing for an easy run)."""
    if role.endswith("_q2"):
        return role[: -len("_q2")] + " "
    return "strides " if role.startswith("strides") and not any(s.role == "strides" for s in w.sessions) else ""


def blocked_run_warning(weeks: Sequence[Week]) -> List[Dict[str, Any]]:
    """Rule 11 said (1.2.2 review): blocked_run_dropped, one warning for the plan, names each week a blocked
    date took an easy or strides run off, with the run's km as the same week without blocked dates has it
    (Week.blocked_lost). No other day makes the km up, so such a week ends under its target; before, only a
    lower planned_km showed it, and a blocked strides day lost the week's strides with no word ("strides run"
    when the week has no strides run left)."""
    hit = [w for w in weeks if w.blocked_lost and not w.history]
    if not hit:
        return []
    said = [
        f"week {w.number}: the {km(m)} km "
        f"{_lost_role(role, w)}"
        f"run on {d.isoformat()}"
        f"{next((text for tag, text in _LOST_HOW.items() if role.endswith(tag)), '')}"
        f"{w.blocked_moves.get(d, '') if role.endswith('_q2') else ''}"
        f"{_capped_text(w.blocked_capped.get(d))}"
        for w in hit[:BLOCKED_RUNS_NAMED]
        for d, role, m in w.blocked_lost
    ]
    more = len(hit) - BLOCKED_RUNS_NAMED
    return [
        {
            "id": "blocked_run_dropped",
            "dates": [d.isoformat() for w in hit for d, _r, _m in w.blocked_lost],
            "detail": (
                f"{len(hit)} week(s) lose a run to a blocked date ({'; '.join(said)}"
                + (f"; and {more} more week(s)" if more > 0 else "")
                + "): a blocked date drops the run of its day and no other day makes up its km"
            ),
        }
    ]


def _cap_at_long_run(
    ctx: Context, sessions: List[Session], per_day: Dict[dt.date, Meters], long_most: Optional[float] = None
) -> None:
    """No easy or strides run of the week's split is longer than its long run. A triathlon's run
    (ctx.long_share_max), as the fewer, longer runs of _easy_run_count already are (1.2.2 review: a small week with
    one free run day put what the long run left on it, so a deload ran 5.8 km of strides beside a 5.6 km long
    run): the 100 to 300 m over it are not placed. Every other run, a plan of runs and a run on a week layout that
    is no triathlon's (a fitness plan's, a run beside another sport's race) (rules v7, 1.2.4: G2's base deload
    ran a 7.6 km strides run beside a 7.5 km long run, G17's deload 6.6 km beside 6.4 km): the long run takes the
    excess, 100 m at a time from the longest such run, up to long_most (its own caps, _long_most), so the week
    keeps its km; what it cannot take stays on the easy runs, and easy_longer_than_long says so (a marathon's
    early weeks would lose 1-3 km each if the easy runs were cut to the long run instead). Not on a blocked date
    (its share is dropped whole)."""
    long_s = next((s for s in sessions if s.role == "long"), None)
    if long_s is None:
        return
    long_m = float(long_s.distance)
    blocked = ctx.inputs.blocked_dates
    if ctx.long_share_max is not None:
        for d, m in per_day.items():
            if d not in blocked and float(m) > long_m:
                per_day[d] = Meters(long_m)
        return
    if long_most is None:
        return
    new = long_m
    while True:
        open_days = [d for d in per_day if d not in blocked]
        top = max(open_days, key=lambda d: (float(per_day[d]), d), default=None)
        if top is None or float(per_day[top]) <= new + EPS_M or new + EASY_STEP_M > long_most + EPS_M:
            break
        per_day[top] = Meters(float(per_day[top]) - EASY_STEP_M)
        new += EASY_STEP_M
    if new > long_m + EPS_M:
        sessions[sessions.index(long_s)] = make_session(
            long_s.key, long_s.date, "long", Meters(new), ctx.paces, ctx.rules
        )


def _long_most(w: Week, ctx: Context, more: Sequence[float]) -> float:
    """The longest a long run that is no triathlon's may grow to take an easy run's excess (_cap_at_long_run): rule 3's
    caps of its week (a normal week: its long target, which has them all; a reduced week: the share of the week,
    the distance's longest long run, the time cap and the long run it scales) and `more` (the calendar's room,
    rule 3's late limit, rule 7's B-race limit on its day), in whole 100 m."""
    if w.kind == "normal":
        caps = [float(w.long_target)]
    else:
        caps = [long_room(ctx, w.target), float(max_long_m(ctx)), float(w.long_ref)]
        t = long_time_cap(ctx.paces, ctx.rules, ctx.inputs.easy_band_slowdown)
        if t is not None:
            caps.append(float(t))
    return float(_floor_m(min(caps + list(more))))


def _easy_run_count(w: Week, ctx: Context, days: int, left: float, most: float) -> int:
    """How many easy runs share the `left` metres of week w over its `days` free run days: as many as reach the
    easy minimum (rule 4, easy_min_km). Rules v5 (owner's decision 4), a triathlon's run (ctx.long_share_max) in
    a normal or deload week: when that split gives runs under tri_easy_min_km, the fewest runs of that length or
    more whose even split stays within `most` (the easy cap, and the week's long run: no easy run is longer
    than it), at least one, so the week's km do not drop (base weeks of four or five 4 km runs beside the rides
    and swims; now two or three longer ones, on fewer run days). When no smaller count fits, the week keeps its
    runs; so does a week the coordinator found the load cap cutting (rules "tri_easy_keep",
    plan_multi.build_combined). w.easy_runs_fewer: the runs fewer."""
    k = min(days, int(left // (float(ctx.rules["easy_min_km"]) * 1000.0)))
    want = float(ctx.rules["tri_easy_min_km"]) * 1000.0
    kept = ctx.rules.get("tri_easy_keep") or ()  # the weeks the coordinator found the load cap cutting
    if (
        ctx.long_share_max is None
        or w.kind not in ctx.rules["tri_easy_weeks"]
        or w.start in kept
        or "all" in kept
        or _floor_m(left / max(1, k)) >= want
    ):
        return k
    for n in range(max(1, int(left // want)), k):
        each = _floor_m(left / n)
        if each + (EASY_STEP_M if each * n < _floor_m(left) else 0.0) <= most:  # with _spread_rest's 100 m
            w.easy_runs_fewer = k - n
            return n
    return k


def _spread_days(days: List[dt.date], n: int, strides_day: Optional[dt.date]) -> List[dt.date]:
    """The n days of `days` (the days the shorter runs would take) a week's fewer, longer easy runs go on
    (_easy_run_count): spread over them in date order (2 of 3: the first and the last; 1 of 2: the second), the
    same way every week, so a 7-day window holds no more of them than it held shorter runs; the strides run's
    day is one of them (it takes the place of the nearest). Every day when n is their number."""
    if n >= len(days):
        return days
    by_date = sorted(days)
    picked = [by_date[(2 * j + 1) * len(by_date) // (2 * n)] for j in range(n)]
    if strides_day in by_date and strides_day not in picked:
        picked.remove(min(picked, key=lambda d: (abs((d - strides_day).days), d)))
        picked.append(strides_day)
    return picked


EASY_STEP_M = 100.0  # an easy run's km step (_floor_m)


def _spread_rest(w: Week, per_day: Dict[dt.date, Meters], left: float) -> None:
    """A week of fewer, longer easy runs (_easy_run_count): the 100 m steps an even split of `left` rounds away
    go to its first runs, one each, so the week places every whole 100 m of `left` and never less than the
    shorter runs did (3 x 5.5 km became 2 x 8.2 km, 100 m less; now 8.3 and 8.2 km)."""
    if not w.easy_runs_fewer:
        return
    rest = float(_floor_m(left)) - sum(float(m) for m in per_day.values())
    for d in sorted(per_day):
        if rest < EASY_STEP_M - EPS_M:
            break
        per_day[d] = Meters(float(per_day[d]) + EASY_STEP_M)
        rest -= EASY_STEP_M


def _easy_run_on_spare_day(w: Week, ctx: Context, easy_max: float) -> None:
    """Rule 4: a week with a quality session or a long run but no easy run (rule 4 dropped the quality session
    whose km kept the easy runs out) gets one on a free run day (one not next to a hard day first) from the
    km left of its target, when they reach the easy minimum. Not in a week with a blocked date or a fixed
    session (their km are dropped, not moved to another day)."""
    r = ctx.rules
    if (
        any(s.role in EASY_ROLES for s in w.sessions)
        or calendar_week(w, ctx)
        or not any(s.role in QUALITY_ROLES + ("long",) for s in w.sessions)
    ):
        return
    used = {s.date for s in w.sessions}
    free = [d for d in w.days() if ctx.runnable(d) and d not in used and ctx.window_factor(d) is None]
    left = _floor_m(min(float(w.target) - w.b_cut - _planned(w), easy_max))
    if not free or left < float(r["easy_min_km"]) * 1000.0:
        return
    hard = {s.date for s in w.sessions if s.hard_or_long} | {d for d in w.days() if ctx.event_hard(d)}
    day = sorted(free, key=lambda d: (not _adjacent_ok(d, hard), d))[0]
    w.sessions.append(make_session(session_key(day), day, "easy", left, ctx.paces, r))
    w.sessions.sort(key=lambda s: (s.date, s.key))


def _long_run_yields(w: Week, ctx: Context, easy_max: float) -> None:
    """A normal or deload week whose long run leaves the rest of its target under one easy run (and over
    LONG_YIELD_SHARE of the week: a week a few hundred metres short keeps its long run, as the rides do) with a
    free run day, once every other fill had its turn (rule 4's easy runs, the 80%-easy check): the long run is
    shorter by what one easy run of the minimum needs, else none, and an easy run takes the free day
    (long_run_dropped says so). Before this a half's deload on three run days ended 22% under its target with no
    word, and a run beside other sports with a 7 km week had a 4 km long run and nothing else, so it planned 4 of
    7 km and, each week growing from what was planned, fell to a third of its volume. Not in a week with a
    calendar session, nor on a B window's day. A blocked date is judged as the week without it (a day it holds
    counts as free): the long run yields as it would there, and an easy run that would go on the blocked date
    is not placed (its km are the date's share, dropped, not moved). Before, a blocked date kept the long run
    from yielding at all, so blocking the day of a week's easy run made its long run longer (a 4.6 km long run
    and a 4.0 km easy run became a 4.7 km long run: test_properties_plan_engine, a blocked date never raises
    another day)."""
    r = ctx.rules
    long_run = next((s for s in w.sessions if s.role == "long"), None)
    easy_min = float(r["easy_min_km"]) * 1000.0
    left = float(w.target) - w.b_cut - _planned(w)
    if (
        long_run is None
        or w.kind not in ("normal", "deload")
        or any(d in ctx.fixed for d in w.days())
        or not LONG_YIELD_SHARE * float(w.target) < left < easy_min - EPS_M
    ):
        return
    used = {s.date for s in w.sessions}
    blocked = set(ctx.inputs.blocked_dates)
    free = [d for d in w.days() if ctx.open_day(d) and d not in used and ctx.window_factor(d) is None]
    if not free:
        return
    cut = _floor_m(float(long_run.distance) - (easy_min - left))
    w.sessions.remove(long_run)
    if cut >= easy_min - EPS_M:
        w.sessions.append(make_session(long_run.key, long_run.date, "long", cut, ctx.paces, r))
        run_m = _floor_m(min(float(w.target) - w.b_cut - _planned(w), easy_max))
    else:
        ctx.warnings.append(
            {
                "id": "long_run_dropped",
                "dates": [w.start.isoformat()],
                "detail": (
                    f"week {w.number}: the long run ({km(long_run.distance)} km) leaves {km(max(0.0, left))} km of the "
                    f"week's {km(w.target)} km, under one {km(easy_min)} km easy run, and shorter by that it would be "
                    f"under the easy minimum: easy runs instead"
                ),
            }
        )
        free.append(long_run.date)
        run_m = _floor_m(min(float(w.target) - w.b_cut - _planned(w), easy_max))
    hard = {s.date for s in w.sessions if s.hard_or_long} | {d for d in w.days() if ctx.event_hard(d)}
    ranked = sorted(free, key=lambda d: (not _adjacent_ok(d, hard), d))
    if cut < easy_min - EPS_M and run_m >= 2 * easy_min and len(ranked) > 1:
        each = _floor_m((float(w.target) - w.b_cut - _planned(w)) / 2.0)
        for day in ranked[:2]:
            if day not in blocked:
                w.sessions.append(
                    make_session(session_key(day), day, "easy", Meters(min(each, easy_max)), ctx.paces, r)
                )
    elif run_m >= easy_min - EPS_M and ranked[0] not in blocked:
        day = ranked[0]
        w.sessions.append(make_session(session_key(day), day, "easy", run_m, ctx.paces, r))
    w.sessions.sort(key=lambda s: (s.date, s.key))


NOTE_SORE = "Skip it if you're still sore."
NOTE_FIRST_LONG = (
    "Run up to {cap} km only if your legs feel normal and your HRV is back in its usual range; "
    "otherwise run {alt} km easy."
)


def b_notes(weeks: Sequence[Week], ctx: Context) -> None:
    """Rule 7's fixed notes after a half-distance triathlon (long_after_of_last), set on the finished plan
    (after the overrides, so they name the distances as planned): the first run after the race "skip it if
    you're still sore"; the first long run after it (rule 7's, by dates) "up to <its km> only if legs and HRV
    are back, otherwise <0.65-0.75 x its km, whole km> easy". Server text only; the athlete's words never
    reach it."""
    for w in weeks:
        for s in w.sessions:
            s.advice = ""
    of_last = ctx.rules["b_race"].get("long_after_of_last") or {}
    runs = sorted(
        (s for w in weeks for s in w.sessions if s.is_run and s.role not in ("race", "b_race")),
        key=lambda s: (s.date, s.key),
    )
    for bw in ctx.windows:
        if bw.race.kind not in of_last:
            continue
        after = [s for s in runs if s.date > bw.race.date]
        first = next(iter(after), None)
        if first is not None and first.role in ("easy", "strides") and not first.advice:
            first.advice = NOTE_SORE
        # the first long run goes by dates (rule 7, b_long_limit): the one of the first long-run day after the
        # recovery days (or the day after it); none when no long run is planned there
        last = b_first_long_day(ctx, bw) + dt.timedelta(days=1)
        long_s = next((s for s in after if s.role == "long" and s.date <= last), None)
        if long_s is not None:
            long_s.advice = first_long_note(long_s.distance, ctx.rules)


def first_long_note(distance: float, rules: Mapping[str, Any] = RULES) -> str:
    """The note of the first long run after a half-distance triathlon of `distance` metres (b_notes; the weekly
    review writes it again when it changes that run's km)."""
    lo_f, hi_f = (float(x) for x in rules["b_race"].get("long_after_fallback_of_cap", (0.65, 0.75)))
    cap = km(distance)
    lo, hi = (int(math.floor(f * cap + 0.5)) for f in (lo_f, hi_f))
    return NOTE_FIRST_LONG.format(cap=cap, alt=f"{lo}-{hi}" if hi > lo else f"{lo}")


def _mini_days(ctx: Context) -> Set[dt.date]:
    return {d for w in ctx.windows for d in w.mini}


def _cap_mini_days(per_day: Dict[dt.date, Meters], ctx: Context) -> None:
    """Rule 7: a run on a B mini-taper day is at most 8 km (only lowered; the km are not made up)."""
    cap = _floor_m(float(ctx.rules["b_race"]["mini_taper_max_km"]) * 1000.0)
    mini = _mini_days(ctx)
    capped = sorted(d for d, m in per_day.items() if d in mini and m > cap)
    for d in capped:
        per_day[d] = cap
    for bw in ctx.windows:
        days = [d for d in capped if d in bw.mini]
        if days:
            # app test 6d: "at most" -- a strides run on such a day (its easy part on the 100 m step, the strides
            # and their jogs on top) lands under the cap, and the text said the runs were held at it
            # C14 (1.2.2): the days it holds, by their race: "race-week runs before a B race" read as every run
            # of the week, beside a longer run four days before a bike B race (3 mini-taper days)
            ctx.warnings.append(
                {
                    "id": "b_race_capped",
                    "dates": [d.isoformat() for d in days],
                    "detail": (
                        f"runs on the {len(bw.mini)} mini-taper days of the {B_KIND_TEXT.get(bw.race.kind, bw.race.kind)} "
                        f"B race on {bw.race.date.isoformat()} ({bw.mini[0].isoformat()} to {bw.mini[-1].isoformat()}) are "
                        f"held to at most {km(cap)} km; the km are not made up"
                    ),
                }
            )


def _limit_easy_share(
    w: Week,
    sessions: List[Session],
    ctx: Context,
    estimate_rest: bool = True,
    extra: Sequence[Session] = (),
    past_m: float = 0.0,
    held_long: Optional[float] = None,
) -> None:
    """Shrink marathon-pace work (then drop the last quality session) until the quality work of the week's
    planned sessions is at most 20% of the week's estimated time. Counted as the invariant easy_share counts
    them: the races are not (Session.counts). The dropped session becomes an easy run of its km on its day (in
    the race week a strides run, the race-week mix of a half or marathon), at most the easy cap, a long run rule 7
    holds (held_long) and a mini-taper day's cap; under the easy minimum it is removed. After the easy runs
    (estimate_rest False) in a week that has none, that easy run also takes the week's leftover, up to the same
    caps (not in a week with a blocked date or a fixed session, nor on a B window day).
    extra: a rebuilt week's carried sessions (in `sessions` or not): counted, never changed; past_m: the km of
    its days up to today."""
    r, paces = ctx.rules, ctx.paces
    limit = 1.0 - float(r["easy_share_min"])
    frozen = {id(s) for s in extra}
    for _ in range(40):
        qual = [s for s in sessions if s.role in QUALITY_ROLES and id(s) not in frozen]
        if not qual:
            return
        pool = [s for s in sessions if id(s) not in frozen and s.counts] + [s for s in extra if s.counts]
        hard = sum(hard_seconds(s, paces)[0] for s in pool if s.role in QUALITY_ROLES)
        total_q = sum(hard_seconds(s, paces)[1] for s in pool)
        # the easy runs are not placed yet: estimate them from the rest of the week's target
        rest = (
            max(
                0.0,
                w.target - w.b_cut - past_m - w.cal_credit - sum(s.distance for s in sessions if id(s) not in frozen),
            )
            if estimate_rest
            else 0.0
        )
        speed = paces.mid("easy")
        total = total_q + (rest / speed if speed and paces.lt is not None else rest)
        if total <= 0 or hard / total <= limit:
            return
        mp = next((s for s in qual if s.role == "mp"), None)
        if mp is not None:
            work = next(st for st in mp.steps if st.kind == "interval")
            if work.value - 1000 >= float(r["mp_min_km"]) * 1000:
                i = sessions.index(mp)
                sessions[i] = make_session(
                    mp.key, mp.date, "mp", Meters(0.0), paces, r, (Meters(work.value - 1000), Meters(work.value - 1000))
                )
                continue
        q = qual[-1]
        cap_m = float(easy_cap(paces, r))
        if held_long is not None and w.kind != "race":
            # rule 7 (live test A5): no easy run longer than a long run it holds; any other week's easy runs may
            # pass a short long run, as fill_week's and _easy_run_on_spare_day's do (re-review of the owner's
            # second live test: capped at every week's long run, a marathon's early weeks lost 1-3 km each)
            cap_m = min(cap_m, held_long)
        if q.date in _mini_days(ctx):
            cap_m = min(cap_m, float(ctx.rules["b_race"]["mini_taper_max_km"]) * 1000.0)
        strides_m = _floor_m(min(float(q.distance), cap_m))
        if strides_m >= float(r["easy_min_km"]) * 1000.0:
            # the race week's session becomes strides, any other an easy run of its km on its day (capped at the
            # easy cap): dropped, it emptied its day, and a week where no other day could take its km (a blocked
            # date) ended far under its target (owner's second live test: a 10K build week planned about half its
            # target, its Thursday empty); one that was the week's only run left the week empty
            role = "strides" if w.kind == "race" else "easy"
            if (
                not estimate_rest
                and w.kind != "race"
                and ctx.window_factor(q.date) is None
                and not calendar_week(w, ctx)
                and not any(s.role in EASY_ROLES for s in sessions)
            ):
                # after the easy runs, in a week that has none: this easy run is the week's easy run, so it takes
                # the week's leftover too, as _easy_run_on_spare_day gives a free day (which now returns): kept at
                # its own km, the leftover was lost and the weeks after grew from the smaller week (re-review of
                # the owner's second live test). Not in a week with a blocked date or a fixed session (rule 11:
                # their share is dropped) or on a B window day.
                others = sum(float(s.distance) for s in sessions if s.counts and s is not q)
                strides_m = _floor_m(max(strides_m, min(cap_m, float(w.target) - w.b_cut - others)))
            sessions[sessions.index(q)] = make_session(q.key, q.date, role, strides_m, paces, r)
            ctx.warnings.append(
                {
                    "id": "quality_dropped_easy_share",
                    "dates": [q.date.isoformat()],
                    "detail": f"the quality session became {'strides' if w.kind == 'race' else 'an easy run'}"
                    " to keep 80% of the week's time easy",
                }
            )
            continue
        sessions.remove(q)
        ctx.warnings.append(
            {
                "id": "quality_dropped_easy_share",
                "dates": [q.date.isoformat()],
                "detail": "a quality session was dropped to keep 80% of the week's time easy",
            }
        )


def week0(ctx: Context) -> Optional[Week]:
    today = ctx.snapshot.today
    if today.weekday() == 6 or week1_start(today) == today:
        return None
    w = Week(0, monday(today), "base", "week0")
    days = [d for d in w.days() if ctx.runnable(d)]
    if not days:
        return w
    per_day = ctx.km0 / max(1, len(set(ctx.inputs.run_days) - set(ctx.inputs.rest_days)))
    easy_max = float(ctx.rules["easy_max_km"]) * 1000.0
    mid = ctx.paces.mid("easy")
    if mid is not None:
        easy_max = min(easy_max, mid * float(ctx.rules["easy_max_min"]) * 60.0)
    per = _floor_m(min(per_day, easy_max))
    if per >= float(ctx.rules["easy_min_km"]) * 1000:
        each = {d: per for d in days}
        _cap_mini_days(each, ctx)  # rule 7: a B race early in week 1 has its mini-taper here
        w.sessions = [make_session(session_key(d), d, "easy", each[d], ctx.paces, ctx.rules) for d in days]
    w.target = Meters(sum(s.distance for s in w.sessions))
    return w


def report_out_of_limits(paces: Paces, warnings: List[Dict[str, Any]], missing: List[str]) -> None:
    """A band outside speed_limits_mps leaves its steps without a pace target: listed as missing
    (pace_targets.<band>) with a warning, never dropped silently (bands_match_roles checks it)."""
    names = [n for n in (*paces.rules["bands_of_lt"], "mp") if paces.out_of_limits(n)]
    new = [n for n in names if f"pace_targets.{n}" not in missing]
    if not new:
        return
    missing += [f"pace_targets.{n}" for n in new]
    lo, hi = paces.limits
    warnings.append(
        {
            "id": "band_out_of_limits",
            "dates": [],
            "detail": f"the {', '.join(new)} band{'s' if len(new) > 1 else ''} outside {lo}-{hi} m/s: "
            f"those steps carry no pace target",
        }
    )


def by_distance(rules: Mapping[str, Any], distance: str, key: str) -> Any:
    """rules[key], or the race distance's own value of it (rules "by_distance")."""
    own = (rules.get("by_distance") or {}).get(distance) or {}
    return own[key] if key in own else rules[key]


def rules_for(rules: Mapping[str, Any], inputs: PlanInputs) -> Mapping[str, Any]:
    """`rules` with the race distance's own values (rules "by_distance" of inputs.rules_distance) in place of
    the general ones, so every rule reads its distance's number (a 5K's taper, long-run cap, quality mix, ...).
    The same mapping when the distance has none; applying it twice changes nothing."""
    own = (rules.get("by_distance") or {}).get(inputs.rules_distance) or {}
    if all(k in rules and rules[k] == v for k, v in own.items()):
        return rules
    merged = dict(rules)
    merged.update(own)
    return merged


def race_prediction(inputs: PlanInputs, snap: Snapshot) -> Optional[int]:
    """Garmin's predicted time (s) for the A race: its own prediction for a preset distance; for a custom
    distance, and for a 5K or 10K without its own, the nearest prediction (by distance ratio) converted by
    Riegel's formula, whole seconds. None without one."""
    if inputs.race_distance != "custom":
        own = snap.prediction(inputs.race_distance)
        if own or inputs.race_distance not in ("5k", "10k"):
            return own
    d = float(inputs.race_m)
    if d <= 0:
        return None
    options = sorted(
        (abs(math.log(d / float(PREDICTION_DISTANCES[n]))), n, t)
        for n, t in snap.prediction_s
        if n in PREDICTION_DISTANCES and t
    )
    if not options:
        return None
    _gap, name, t = options[0]
    exp = float(RULES["pace_anchors"]["riegel_exponent"])
    return int(round(t * (d / float(PREDICTION_DISTANCES[name])) ** exp))


def goal_bounds(inputs: PlanInputs, rules: Mapping[str, Any] = RULES) -> Tuple[int, int]:
    """The goal times (s) check_inputs accepts for the race distance (rules "goal_time_s")."""
    g = rules["goal_time_s"]
    if inputs.race_distance == "custom":
        lo_pace, hi_pace = (float(x) for x in g["custom_s_per_km"])
        race_km = float(inputs.race_m) / 1000.0
        lo, hi = int(round(lo_pace * race_km)), int(round(hi_pace * race_km))
    else:
        lo, hi = (int(x) for x in g[inputs.race_distance])
    return lo, min(hi, int(g["max_s"]))


def max_long_m(ctx: "Context") -> Meters:
    """The longest long run the inputs and the race distance allow (max_long_km, at most the distance's own)."""
    return Meters(
        min(float(ctx.inputs.max_long_km), float(by_distance(ctx.rules, ctx.inputs.rules_distance, "max_long_km")))
        * 1000.0
    )


def prediction_speed(snap: Snapshot, name: str, rules: Mapping[str, Any]) -> Optional[float]:
    """Garmin's predicted race speed (m/s) for `name` (5k, 10k, half, marathon); a missing 5K or 10K converted
    from the other one by Riegel's formula, a missing half from the 10K (or the 5K). None without them."""
    exp = float(rules["pace_anchors"]["riegel_exponent"])

    def own(n: str) -> Optional[float]:
        t = snap.prediction(n)
        return float(PREDICTION_DISTANCES[n]) / t if t else None

    v = own(name)
    if v is not None:
        return v
    sources = {"5k": ("10k",), "10k": ("5k",), "half": ("10k", "5k"), "marathon": ("half",)}.get(name, ())
    for src in sources:
        sv = own(src)
        if sv is not None:
            return riegel_speed(sv, float(PREDICTION_DISTANCES[src]), float(PREDICTION_DISTANCES[name]), exp)
    return None


def riegel_speed(speed: float, from_m: float, to_m: float, exponent: float) -> float:
    """The speed over to_m equivalent to `speed` over from_m: t2 = t1 x (d2/d1)^exponent."""
    return float(speed * (from_m / to_m) ** (exponent - 1.0))


def anchored_bands(
    lt: Optional[MetersPerSecond],
    snap: Snapshot,
    rules: Mapping[str, Any],
    warnings: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Tuple[float, float]]:
    """The bands Garmin's predictions anchor (rules "pace_anchors"), only those they change; empty without an
    LT speed (LT multiples then). Easy and long: fractions of the marathon's corrected-goal speed (from the
    marathon prediction, or the half's by Riegel). With a 5K or 10K prediction, intervals: the 5K pace to its
    3K equivalent, never faster. Threshold: the LT band, moved down when its fast end is faster than the 10K
    pace until its fast end is the 10K pace, never faster; its slow end then no slower than the half-marathon
    pace. When the moved band's slow end falls under threshold_min_of_lt x LT (the floor that keeps it hard
    for get_daily_status), the 10K bound wins: the band narrows to that floor (at most to half its width), or
    keeps its width under it, and `warnings` gets threshold_anchor_conflict."""
    pa = rules["pace_anchors"]
    exp = float(pa["riegel_exponent"])
    out: Dict[str, Tuple[float, float]] = {}
    if lt is None:
        return out
    v_m = prediction_speed(snap, "marathon", rules)
    if v_m is not None:
        # the marathon's corrected goal, as feasibility's: the prediction, or the 0.93 x LT time when slower
        m = float(DISTANCES["marathon"])
        corrected_of_lt = float(rules["feasibility"]["marathon"]["corrected_of_lt"])
        v = m / (math.ceil(max(m / v_m, m / (corrected_of_lt * lt)) / 60.0) * 60.0)
        for name in ("easy", "long"):
            f_lo, f_hi = (float(x) for x in pa[f"{name}_of_marathon"])
            out[name] = (v * f_lo, v * f_hi)
    v5k = prediction_speed(snap, "5k", rules)
    if v5k is None:
        return out
    slow_m, fast_m = (float(x) for x in pa["intervals_m"])
    t_lo, t_hi = (float(x) for x in rules["bands_of_lt"]["threshold"])
    low, high = lt * t_lo, lt * t_hi
    v10k = min(prediction_speed(snap, "10k", rules) or v5k, v5k)  # a 10K pace never faster than the 5K
    if high > v10k:
        width = t_lo / t_hi
        low, high = v10k * width, v10k
        floor = float(pa["threshold_min_of_lt"]) * lt
        if floor > low:
            # the floor and the 10K anchor conflict: rule 5's bound (never faster than the 10K pace) wins
            narrowest = v10k * (1.0 - (1.0 - width) / 2.0)
            low = min(floor, narrowest)
            if warnings is not None:
                kept = (
                    f"narrowed to {pace_text(high)}-{pace_text(low)}/km, its slow end at "
                    f"{round(low / lt * 100)}% of threshold speed"
                    if low >= floor - 1e-9
                    else f"{pace_text(high)}-{pace_text(low)}/km, its middle at "
                    f"{round((low + high) / 2 / lt * 100)}% of threshold speed: get_daily_status may not "
                    f"call it hard"
                )
                # app test 8h: it is Garmin's 10K prediction, whatever the race (a 15 km race's warning read
                # "the 10K pace" like a 10K plan's)
                src = (
                    "Garmin's 10K prediction pace"
                    if snap.prediction("10k")
                    else "the 10K pace from Garmin's 5K prediction"
                )
                warnings.append(
                    {
                        "id": "threshold_anchor_conflict",
                        "dates": [],
                        "detail": f"{src} {pace_text(v10k)}/km is slower than "
                        f"{round(float(pa['threshold_min_of_lt']) * 100)}% of the lactate "
                        f"threshold {pace_text(lt)}/km allows a full threshold band: the band "
                        f"is {kept}",
                    }
                )
        v_half = prediction_speed(snap, "half", rules)
        if v_half is not None and low < v_half < high:
            low = v_half
        out["threshold"] = (low, high)
    # never faster than the 3K equivalent; the threshold band's fast end is at most the 10K pace, slower than
    # the 5K pace, so the intervals stay above it
    out["intervals"] = (riegel_speed(v5k, 5000.0, slow_m, exp), riegel_speed(v5k, 5000.0, fast_m, exp))
    return out


def realistic_goal_s(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[int]:
    """The race time a plan without a goal paces its race from: the slower of Garmin's prediction and the
    distance at corrected_of_lt x the LT speed, up to the whole minute (the easy and long bands' marathon
    estimate too). None without either."""
    f = rules["feasibility"][inputs.rules_distance]
    dist = inputs.race_m
    pred = race_prediction(inputs, snap)
    options = [float(pred)] if pred else []
    if snap.lt_speed_mps is not None:
        options.append(dist / (float(f["corrected_of_lt"]) * snap.lt_speed_mps))
    return int(math.ceil(max(options) / 60.0) * 60) if options else None


def corrected_goal_s(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[int]:
    """Feasibility's corrected goal. With a goal: the fastest goal that passes every goal check (accepted_speed:
    goal_vs_threshold and goal_vs_prediction, so goal_unrealistic too), up to the whole minute, so never faster
    than the checks allow; an out-of-reach goal races at it (marathon_pace). App test 8g: it was the prediction
    (or the 0.93 x LT time) rounded up, slower than goals feasibility called feasible (a 10K corrected to its
    prediction beside an accepted goal 30 s faster). Without a goal: realistic_goal_s. None when neither is known."""
    if inputs.goal_time_s:
        v = accepted_speed(inputs, snap, rules)
        if v:
            return int(math.ceil(float(inputs.race_m) / v / 60.0 - 1e-9) * 60)
    return realistic_goal_s(inputs, snap, rules)


def corrected_source(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any], corrected: int) -> str:
    """What a plan without a goal takes its race pace from (corrected_goal_s), named for the warnings: "Garmin's
    prediction 3:45:00" ("Garmin's prediction 3:44:20, rounded up to 3:45:00" off the whole minute: the paces
    use the whole minute), or "0.93 x the lactate threshold speed (3:52:00)" when that is slower. 1.2.0 live test:
    the warnings said "the corrected goal H:MM:SS" when no goal was given (feasibility answers no corrected goal
    then), in a triathlon's run leg too."""
    pred = race_prediction(inputs, snap)
    if pred and int(math.ceil(float(pred) / 60.0) * 60) >= corrected:
        # app test 6f: the prediction as Garmin gives it, and the whole minute the paces use beside it (it said
        # "Garmin's prediction" with the value rounded up, a time Garmin never gave)
        return (
            f"Garmin's prediction {hms(pred)}"
            if pred == corrected
            else f"Garmin's prediction {hms(pred)}, rounded up to {hms(corrected)}"
        )
    f = rules["feasibility"][inputs.rules_distance]
    return f"{f['corrected_of_lt']} x the lactate threshold speed ({hms(corrected)})"


def accepted_speed(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[float]:
    """The fastest race pace (m/s) feasibility accepts. With a goal: the fastest goal that fails neither
    goal_vs_threshold nor goal_vs_prediction; without one: the corrected goal's pace. None when unknown."""
    dist = float(inputs.race_m)
    if not inputs.goal_time_s:
        corrected = realistic_goal_s(inputs, snap, rules)
        return dist / corrected if corrected else None
    f = rules["feasibility"]
    limits = []
    if snap.lt_speed_mps is not None:
        limits.append(float(f[inputs.rules_distance]["max_goal_of_lt"]) * snap.lt_speed_mps)
    pred = race_prediction(inputs, snap)
    if pred:
        limits.append(dist / (pred * (1 - float(f["ambitious_pct"]) / 100.0)))
    return min(limits) if limits else None


def plans_mp(rules: Mapping[str, Any], inputs: PlanInputs) -> bool:
    """Whether the race distance's quality mix plans marathon-pace sessions (mp, mp_short): the marathon and the
    half do, a 5K and a 10K do not (their mp band is the race's own step)."""
    mix = by_distance(rules, inputs.rules_distance, "quality_mix")
    return any(str(k).split("_")[0] == "mp" for phase in mix.values() for group in phase for k in group)


def goal_out_of_reach(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> bool:
    """A goal feasibility fails (a fail-level goal check): faster than max_goal_of_lt x the LT speed
    (goal_vs_threshold) or more than unrealistic_pct faster than Garmin's prediction (goal_unrealistic), with
    feasibility's own rounding. False without a goal."""
    goal = inputs.goal_time_s
    if not goal:
        return False
    f = rules["feasibility"]
    lt = snap.lt_speed_mps
    limit = float(f[inputs.rules_distance]["max_goal_of_lt"])
    if lt is not None and round((float(inputs.race_m) / goal) / lt, 3) > limit:
        return True
    pred = race_prediction(inputs, snap)
    if not pred:
        return False
    return round(100.0 * (pred - goal) / pred, 1) > float(f["unrealistic_pct"])


RACE_PACE_NAMES = (("half", "half-marathon"), ("10k", "10K"), ("5k", "5K"))


def race_pace_sessions(inputs: PlanInputs) -> str:
    """How the pace warnings name the sessions and steps at the race's pace (the "mp" band): "MP sessions" for a
    marathon, else the distance's race-pace steps ("5K race-pace steps"; 1.2.0 live test A6: a 5K's warnings
    spoke of MP sessions it does not have)."""
    if mp_label(inputs) == "mp":
        return "MP sessions"
    race = float(inputs.race_m)
    name = next(
        (label for d, label in RACE_PACE_NAMES if abs(race - float(DISTANCES[d])) <= 0.01 * float(DISTANCES[d])),
        f"{km(race)} km",
    )
    return f"{name} race-pace steps"


def marathon_pace(
    inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]]
) -> Optional[MetersPerSecond]:
    """The race pace of the MP sessions (the half's race pace for a half; a 5K's or 10K's race-pace steps). With
    a goal: the goal pace, clamped to mp_of_lt_sanity x LT, but never raised past what feasibility accepts (a
    warning when the goal itself is beyond it). Without one, or with a goal out of reach (goal_out_of_reach: it
    fails a goal check, 1.2.0 live test A6): the pace of feasibility's corrected goal (Garmin's prediction, or
    slower), never raised to the sanity band (a warning instead). Before, an out-of-reach goal was clamped to
    the band's top, a pace neither the goal nor the corrected goal (a fictional 5K in 0:17:00 against a
    corrected 0:21:00 raced at 110% of LT). None without an LT speed, or without a goal or a prediction."""
    dist = inputs.race_m
    lt = snap.lt_speed_mps
    goal = inputs.goal_time_s
    if lt is None or not (goal or race_prediction(inputs, snap)):
        return None
    out_of_reach = goal_out_of_reach(inputs, snap, rules)
    planned = None if out_of_reach else goal  # the goal the race pace follows
    accept = accepted_speed(inputs, snap, rules)
    accept_planned = accepted_speed(dataclasses.replace(inputs, goal_time_s=planned), snap, rules)
    corrected = corrected_goal_s(inputs, snap, rules)
    mp = dist / (planned or corrected or 1)
    # a goal out of reach races at the corrected goal feasibility answers; without a goal the warnings name
    # where the pace comes from (no corrected goal is answered then)
    what = (
        "goal pace"
        if planned
        else f"the corrected goal {hms(corrected or 0)}"
        if goal
        else corrected_source(inputs, snap, rules, corrected or 0)
    )
    sessions = race_pace_sessions(inputs)
    lo, hi = (float(x) for x in by_distance(rules, inputs.rules_distance, "mp_of_lt_sanity"))
    ratio = mp / lt
    if ratio > hi:
        mp = lt * hi
    elif ratio < lo and plans_mp(rules, inputs):  # v4: a 5K's or 10K's race pace is never made faster than the goal
        target = lt * lo if accept_planned is None else min(lt * lo, accept_planned)
        if target > mp:
            mp = target
    if mp != dist / (planned or corrected or 1):
        warnings.append(
            {
                "id": "mp_clamped",
                "dates": [],
                "detail": f"{what} at {round(ratio * 100)}% of threshold speed; {sessions} use {round(mp / lt * 100)}%",
            }
        )
    if mp / lt < lo - 1e-9:
        warnings.append(
            {
                "id": "mp_below_band",
                "dates": [],
                "detail": f"{sessions} at {pace_text(mp)}/km, {round(mp / lt * 100)}% of threshold "
                f"speed: below {round(lo * 100)}%, but no faster than feasibility accepts "
                f"({what})",
            }
        )
    if goal and accept is not None and dist / goal > accept + 1e-9:
        if out_of_reach and corrected:
            # 1.2.0 final review: one accepted pace, the corrected goal's (the threshold check's own pace, faster
            # than it when Garmin's prediction is slower, read as a second accepted pace in the same sentence)
            detail = (
                f"goal pace {pace_text(dist / goal)}/km is out of reach (a goal check fails): {sessions} use "
                f"the corrected goal {hms(corrected)} ({pace_text(mp)}/km)"
            )
        else:
            # owner's second live test: one pace, labelled (the check's limit pace stood beside the corrected
            # goal, Garmin's prediction rounded up, as "4:51/km feasibility accepts (corrected goal 0:50:00)":
            # two different numbers read as one)
            kept = (
                f"{sessions} keep the goal pace"
                if abs(mp - dist / goal) < 1e-9
                else f"{sessions} use {pace_text(mp)}/km"
            )
            detail = (
                f"goal pace {pace_text(dist / goal)}/km is faster than {pace_text(accept)}/km "
                f"({hms(int(round(dist / accept)))}), the fastest goal feasibility passes without calling it "
                f"ambitious; {kept}"
            )
        warnings.append({"id": "goal_beyond_feasible", "dates": [], "detail": detail})
    return MetersPerSecond(mp)


def context(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Context:
    check_inputs(inputs)
    rules = rules_for(rules, inputs)
    warnings: List[Dict[str, Any]] = []
    missing: List[str] = []
    weeks_m = list(snap.week_m)[-int(rules["km0_weeks"]) :]
    if not weeks_m or sum(weeks_m) <= 0:
        raise PlanError("no runs in the last weeks, so the plan has no starting volume")
    km0 = Meters(sum(weeks_m) / len(weeks_m))
    if len(weeks_m) < int(rules["km0_weeks"]):
        missing.append("history_weeks")
    if snap.lt_speed_mps is None:
        missing += ["lt_speed", "pace_targets", "long_run_time_cap"]
    mp = marathon_pace(inputs, snap, rules, warnings)
    if mp is None and snap.lt_speed_mps is not None:
        missing.append("marathon_pace")
    longest = snap.longest_run_8w_m or Meters(0.0)
    if snap.longest_run_8w_m is None:
        missing.append("longest_run_8w")
    fixed: Dict[dt.date, List[FixedSession]] = {}
    for f in snap.fixed:
        fixed.setdefault(f.date, []).append(f)
    realistic = realistic_goal_s(inputs, snap, rules)
    paces = Paces(
        snap.lt_speed_mps,
        mp,
        rules,
        anchored=anchored_bands(snap.lt_speed_mps, snap, rules, warnings),
        mp_estimate=float(inputs.race_m) / realistic if realistic else None,
    )
    paces.mp_label = mp_label(inputs)
    report_out_of_limits(paces, warnings, missing)
    long_wd = long_run_weekday(inputs)
    if long_wd != inputs.long_run_day:  # rule 6: a long-run day that is a rest day or not a run day
        warnings.append(
            {
                "id": "long_run_day_not_a_run_day",
                "dates": [],
                "detail": f"the long-run day ({WEEKDAYS[inputs.long_run_day]}) is not a run day: the long "
                f"runs go on the nearest run day ({WEEKDAYS[long_wd]})",
            }
        )
    return Context(inputs, snap, rules, paces, km0, longest, [], fixed, warnings, missing)


TEXT_ULTRA = "distance_km above 42.195 is an ultra: the plan rules cover running races from 3 km to the marathon"
TEXT_SWIM_INPUTS = (
    "swim_days, long_swim_day, swim_quality, max_long_swim_m, swim_threshold_s and pool_length_m "
    "are for a swim race (sport swim)"
)


TEXT_QUALITY_GIVEN = (
    "quality_given is for a plan of several sports (run, bike or swim, each a planned sport, once; "
    "bike with bike_quality)"
)


# --- the other planners --------------------------------------------------------------------------------------
#
# plan_engine reaches the other planners through _planner() only. Each of them imports plan_engine, so a top-level
# import would be a cycle; and a run plan must not load the multisport modules (the lab bundle's closure,
# lab/make_bundle.py --check, is the run planner's). _planner() imports only the module it is asked for, and the
# protocols below say what plan_engine calls in each: mypy checks every module against its protocol in _planner(),
# so a call site keeps its types. test_plan_dispatch holds both: no other function here imports a planner, and a
# run plan leaves plan_multi, plan_ride, plan_swim, plan_fitness and plan_bike unloaded.


class _FitnessPlanner(Protocol):
    """plan_fitness: a fitness plan (goal other than race)."""

    def echo(self, i: PlanInputs, race_echo: Mapping[str, Any]) -> Dict[str, Any]: ...

    def skeleton(
        self,
        inputs: PlanInputs,
        today: dt.date,
        rules: Mapping[str, Any],
        first: Optional[dt.date] = ...,
    ) -> Tuple[List[Week], List[BWindow], List[Dict[str, Any]]]: ...

    def check_inputs(self, i: PlanInputs) -> None: ...

    def build(
        self,
        inputs: PlanInputs,
        snap: Snapshot,
        rules: Mapping[str, Any] = ...,
        *,
        what_if_runs: bool = ...,
        born: Optional[dt.date] = ...,
        history: Optional[Mapping[str, Any]] = ...,
    ) -> Dict[str, Any]: ...

    def assess(self, inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any] = ...) -> Dict[str, Any]: ...


class _MultiPlanner(Protocol):
    """plan_multi: a race of another sport, or a plan that schedules other sports (multisport())."""

    def check_inputs(self, i: PlanInputs) -> None: ...

    def build_multi(
        self,
        inputs: PlanInputs,
        snap: Snapshot,
        rules: Mapping[str, Any] = ...,
        *,
        what_if_runs: bool = ...,
        born: Optional[dt.date] = ...,
        history: Optional[Mapping[str, Any]] = ...,
    ) -> Dict[str, Any]: ...

    def combined(self, i: PlanInputs) -> bool: ...

    def assess_multi(self, inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any] = ...) -> Dict[str, Any]: ...


class _SwimPlanner(Protocol):
    """plan_swim: a swim's load and a swim race's goal bounds."""

    def session_load(self, s: Session, ctx: Context) -> float: ...

    def goal_bounds(self, inputs: PlanInputs, rules: Mapping[str, Any] = ...) -> Tuple[int, int]: ...


class _RidePlanner(Protocol):
    """plan_ride: the bike planner (a bike plan's quality rides a week)."""

    def bike_quality(self, i: PlanInputs) -> int: ...


class _BikeRules(Protocol):
    """plan_bike: the ride rules (a bike event's duration bounds)."""

    @property
    def RULES(self) -> Mapping[str, Any]: ...


@overload
def _planner(name: Literal["fitness"]) -> _FitnessPlanner: ...
@overload
def _planner(name: Literal["multi"]) -> _MultiPlanner: ...
@overload
def _planner(name: Literal["swim"]) -> _SwimPlanner: ...
@overload
def _planner(name: Literal["ride"]) -> _RidePlanner: ...
@overload
def _planner(name: Literal["bike"]) -> _BikeRules: ...
def _planner(name: str) -> object:
    """The planner module `name` (imported on first use; see above)."""
    if name == "fitness":
        import plan_fitness

        fitness: _FitnessPlanner = plan_fitness
        return fitness
    if name == "multi":
        import plan_multi

        multi: _MultiPlanner = plan_multi
        return multi
    if name == "swim":
        import plan_swim

        swim: _SwimPlanner = plan_swim
        return swim
    if name == "ride":
        import plan_ride

        ride: _RidePlanner = plan_ride
        return ride
    if name == "bike":
        import plan_bike

        bike: _BikeRules = plan_bike
        return bike
    raise ValueError(f"no planner {name!r}")


def multisport(i: PlanInputs) -> bool:
    """v4: a plan another planner builds (plan_multi): a race of another sport, or other sports scheduled."""
    return i.sport != "run" or i.sports != ("run",) or i.goal != "race"


def check_inputs(i: PlanInputs) -> None:
    if i.goal != "race":  # 1.2.2: a fitness plan (plan_fitness)
        _planner("fitness").check_inputs(i)
        return
    if multisport(i):
        _planner("multi").check_inputs(i)
        return
    if i.tri_preset is not None or i.legs_m is not None or i.brick_day is not None:
        raise PlanError("tri_preset, legs and brick_day are for a triathlon (sport tri)")
    if i.quality_given:
        raise PlanError(TEXT_QUALITY_GIVEN)
    if i.bike_days or i.long_ride_day is not None or i.bike_quality is not None or i.max_long_ride_min is not None:
        raise PlanError(
            "bike_days, long_ride_day, bike_quality and max_long_ride_min are for a plan that schedules "
            "rides (plan_sports bike)"
        )
    if i._swim_echo():
        raise PlanError(TEXT_SWIM_INPUTS)
    if i.race_distance not in RACE_DISTANCES:
        raise PlanError("race_distance must be 5k, 10k, half, marathon or custom")
    cd = RULES["custom_distance"]
    if i.race_distance == "custom":
        if i.distance_m is None or not math.isfinite(i.distance_m):
            raise PlanError("a custom race_distance needs distance_km")
        if i.distance_m > float(cd["max_km"]) * 1000.0 + 1e-6:
            raise PlanError(TEXT_ULTRA)
        if i.distance_m < float(cd["min_km"]) * 1000.0 - 1e-6:
            raise PlanError(f"distance_km must be from {cd['min_km']} to {cd['max_km']}")
    elif i.distance_m is not None:
        raise PlanError("distance_km is only for race_distance custom")
    if not set(i.run_days) <= set(range(7)) or not set(i.rest_days) <= set(range(7)):
        raise PlanError("run_days and rest_days are weekdays")
    if not set(i.run_days) - set(i.rest_days):
        raise PlanError("no run day is left once the rest days are taken out")
    if i.long_run_day not in range(7):
        raise PlanError("long_run_day must be a weekday")
    if not 0 <= i.quality_per_week <= 2:
        raise PlanError("quality_per_week must be 0, 1 or 2")
    long_min = float(RULES["max_long_km_min"][i.rules_distance])
    if not long_min <= i.max_long_km <= 32:
        raise PlanError(f"max_long_km must be from {long_min:g} to 32")
    if not 0.2 <= i.long_share <= 0.6:
        raise PlanError("long_share must be from 0.2 to 0.6")
    lo, hi = goal_bounds(i)
    if i.goal_time_s is not None and not lo <= i.goal_time_s <= hi:
        raise PlanError(f"goal_time must be from {hms(lo)} to {hms(hi)}")
    for b in i.b_races:
        if b.kind not in B_RACE_KINDS:
            raise PlanError(TEXT_B_RACE_KIND)
    for o in i.overrides:
        if o.kind not in OVERRIDE_KINDS:
            raise PlanError("unknown override kind")
    if not 0.0 <= i.easy_band_slowdown <= MAX_EASY_BAND_SLOWDOWN:
        raise PlanError("easy_band_slowdown must be from 0 to 0.1")


# --- an existing plan rebuilt (build_plan(history=...), rule 1) -----------------------------------------------

WEEK_KINDS = ("normal", "deload", "b_race", "taper", "race", "week0")


def _step_band(role: str, kind: str, nested: bool) -> Optional[str]:
    """The pace band a stored step was built with (the answer gives its speeds, not the band's name)."""
    if kind == "recovery":
        return None
    if kind in ("warmup", "cooldown"):
        return "easy"
    if role in QUALITY_ROLES:
        return role
    return {"long": "long", "race": "mp", "strides": "strides" if nested else "easy"}.get(role, "easy")


def _history_steps(raw: Any, role: str, nested: bool = False) -> Tuple[Step, ...]:
    out: List[Step] = []
    for st in raw if isinstance(raw, list) else []:
        if not isinstance(st, Mapping):
            continue
        kind = str(st.get("type") or "")
        try:
            if kind == "repeat":
                out.append(
                    Step(
                        "repeat",
                        times=max(1, int(st.get("times") or 1)),
                        children=_history_steps(st.get("steps"), role, True),
                    )
                )
                continue
            if "distance_m" in st:
                end, value = "distance", float(st["distance_m"])
            else:
                end, value = "time", float(st.get("time_s") or 0)
        except (TypeError, ValueError):
            continue
        target = st.get("target")
        band = target if isinstance(target, str) else _step_band(role, kind, nested)
        out.append(Step(kind, end, value, band))
    return tuple(out)


def history_session(raw: Any) -> Optional[Session]:
    """A stored session (session_json) as a Session that answers as it was stored; None when it is not one."""
    if not isinstance(raw, Mapping):
        return None
    try:
        day = dt.date.fromisoformat(str(raw["date"]))
        role = str(raw["role"])
        meters = Meters(float(raw.get("km") or 0.0) * 1000.0)
        key = str(raw["key"])
    except (KeyError, TypeError, ValueError):
        return None
    if role not in ROLES or not key:
        return None
    sport = str(raw.get("sport") or "run")
    if sport not in plan_sports.SPORTS:
        return None
    note = str(raw.get("structure") or "") if role == "b_race" else ""
    return Session(
        key, day, role, meters, _history_steps(raw.get("steps"), role), note, raw=copy.deepcopy(dict(raw)), sport=sport
    )


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def history_week(raw: Any, basis: Any) -> Optional[Week]:
    """A stored week that ended by today as a history Week (its JSON answered as stored), with its chain
    numbers from the stored plan_basis when there are some."""
    if not isinstance(raw, Mapping):
        return None
    try:
        start = dt.date.fromisoformat(str(raw["start"]))
        number = int(raw["week"])
        phase, kind = str(raw["phase"]), str(raw["kind"])
    except (KeyError, TypeError, ValueError):
        return None
    if kind not in WEEK_KINDS or start.weekday() != 0:
        return None
    w = Week(number, start, phase, kind, history=True, raw=copy.deepcopy(dict(raw)))
    w.sessions = sorted(
        (x for x in map(history_session, raw.get("sessions") or []) if x is not None), key=lambda x: (x.date, x.key)
    )
    w.target = Meters((_number(raw.get("target_km")) or 0.0) * 1000.0)
    own = basis.get(start.isoformat()) if isinstance(basis, Mapping) else None
    if isinstance(own, Mapping):
        base = _number(own.get("base_m"))
        if base is not None and base > 0:
            w.base, w.base_known = Meters(base), True
            placed = _number(own.get("placed_m"))
            w.base_placed = Meters(placed) if placed is not None and 0 <= placed < base else None
        w.b_cut = max(0.0, _number(own.get("b_cut_m")) or 0.0)
        built = own.get("built_m")
        for x in w.sessions:
            before = _number(built.get(x.key)) if isinstance(built, Mapping) else None
            if before is not None and before > x.distance:
                w.acwr_ops[x.key] = [x.role, before, float(x.distance), x.date]
    return w


@dataclasses.dataclass
class _History:
    weeks: List[Week]  # the stored weeks that ended by today (week 0 included), whole
    carried: List[Session]  # the stored sessions of today's week dated up to today
    keys_after: Dict[dt.date, str]
    b_races: Tuple[BRace, ...]  # the stored plan's B races up to today (no longer in the inputs)
    first: Optional[dt.date]  # the stored plan's first week
    # plan_review's caps of the weeks after today (week start -> (metres, the day the days after it were cut))
    caps: Dict[dt.date, Tuple[Meters, dt.date]] = dataclasses.field(default_factory=dict)
    targets: Dict[dt.date, Tuple[str, float]] = dataclasses.field(default_factory=dict)  # (kind, target km)
    reviewed: Optional[dt.date] = None  # the first week plan_review changed (plan_basis "review_cut_m")


def _history_of(body: Mapping[str, Any], today: dt.date, inputs: PlanInputs) -> _History:
    basis = body.get("basis")
    weeks_basis = basis.get("weeks") if isinstance(basis, Mapping) else None
    past: List[Week] = []
    carried: List[Session] = []
    keys_after: Dict[dt.date, str] = {}
    starts: List[dt.date] = []
    caps: Dict[dt.date, Tuple[Meters, dt.date]] = {}
    targets: Dict[dt.date, Tuple[str, float]] = {}
    reviewed: Optional[dt.date] = None
    for raw in body.get("weeks") or []:
        w = history_week(raw, weeks_basis)
        if w is None:
            continue
        starts.append(w.start)
        target_km = _number(raw.get("target_km"))
        if target_km is not None:
            targets[w.start] = (w.kind, target_km)
        own = weeks_basis.get(w.start.isoformat()) if isinstance(weeks_basis, Mapping) else None
        if isinstance(own, Mapping):
            if (_number(own.get("review_cut_m")) or 0.0) > 0 and (reviewed is None or w.start < reviewed):
                reviewed = w.start
            cap = _number(own.get("cap_m"))
            try:
                cap_from = dt.date.fromisoformat(str(own.get("cap_from")))
            except ValueError:
                cap_from = None
            if cap is not None and cap >= 0 and cap_from is not None:
                caps[w.start] = (Meters(cap), cap_from)
                if reviewed is None or w.start < reviewed:
                    reviewed = w.start
        if w.end <= today:
            past.append(w)
            continue
        for x in w.sessions:
            if x.date <= today:
                carried.append(x)
            elif x.is_run and x.counts:
                keys_after.setdefault(x.date, x.key)
    taken = {b.date for b in inputs.b_races}
    b_races: List[BRace] = []
    for b in body.get("b_races") or []:
        try:
            day, kind = dt.date.fromisoformat(str(b["date"])), str(b["kind"])
        except (KeyError, TypeError, ValueError):
            continue
        if day <= today and day not in taken and kind in B_RACE_KINDS:
            taken.add(day)
            b_races.append(BRace(day, kind))
    past.sort(key=lambda w: w.start)
    carried.sort(key=lambda x: (x.date, x.key))
    return _History(past, carried, keys_after, tuple(b_races), min(starts) if starts else None, caps, targets, reviewed)


def history_b_races(body: Mapping[str, Any], today: dt.date, inputs: PlanInputs) -> Tuple[BRace, ...]:
    """A rebuilt plan's B races up to today, from its stored version (plan_preview takes only B races after
    today): rule 7 and the B weeks around them still hold."""
    return _history_of(body, today, inputs).b_races


def with_history_b_races(inputs: PlanInputs, history: Optional[Mapping[str, Any]], today: dt.date) -> PlanInputs:
    """`inputs` with the stored plan's B races up to today added (history_b_races), as build_plan plans a rebuilt
    run plan: the bike and swim planners build their week grid and B windows from it (their answer's `inputs`
    echo stays the inputs' own)."""
    if history is None:
        return inputs
    past_b = history_b_races(history, today, inputs)
    if not past_b:
        return inputs
    return dataclasses.replace(inputs, b_races=tuple(sorted(inputs.b_races + past_b, key=lambda b: b.date)))


def _chain_factor(ctx: Context, kind: str, start: dt.date) -> Optional[float]:
    """The factor a week of `kind` starting on `start` takes of the last normal week's base (assign_targets);
    None for a week whose target does not come from it (taper, race, week 0)."""
    r = ctx.rules
    if kind == "normal":
        return 1 + float(r["growth_max"])
    if kind == "deload":
        return float(r["deload_factor"])
    if kind == "b_race":
        factors = [ctx.window_factor(start + dt.timedelta(days=i)) for i in range(7)]
        return sum(1.0 if f is None else f for f in factors) / 7.0
    return None


def _next_target(ctx: Context, kind: str, start: dt.date, base: float, ceiling: float) -> Optional[float]:
    f = _chain_factor(ctx, kind, start)
    if f is None:
        return None
    return min(base * f, ceiling) if kind == "normal" else base * f


def _ceiling_of(ctx: Context, km0: float, biggest: float) -> Meters:
    """peak_ceiling from a km0 and a biggest week, with this race distance's numbers (rules "by_distance")."""
    pc = by_distance(ctx.rules, ctx.inputs.rules_distance, "peak_ceiling")
    return Meters(max(float(pc["of_max_week"]) * biggest, km0 + float(pc["over_km0_km"]) * 1000.0))


def _rebase(ctx: Context, body: Mapping[str, Any], h: "_History") -> None:
    """A rebuilt plan grows from where it was first built: its km0, longest run and biggest week (plan_basis),
    not this snapshot's, which hold weeks the plan itself planned; the peak ceiling is the one of this race
    distance from them (a rebuild to another distance never keeps the old distance's). A plan stored before
    plan_basis: the numbers its stored weeks were built from (_derived_km0, _derived_ceiling)."""
    raw_basis, raw_start = body.get("basis"), body.get("start")
    basis: Mapping[str, Any] = raw_basis if isinstance(raw_basis, Mapping) else {}
    start: Mapping[str, Any] = raw_start if isinstance(raw_start, Mapping) else {}
    snap = ctx.snapshot
    weeks = list(snap.week_m)
    this = monday(snap.today)
    cutoff = monday(ctx.born or snap.today)
    # week i of week_m (oldest first) starts len - i weeks before this one: the weeks the plan was built on are
    # the full weeks before the week it was first built in
    before = [m for i, m in enumerate(weeks) if this - dt.timedelta(days=7 * (len(weeks) - i)) < cutoff]
    longest = _number(basis.get("longest_m"))
    if longest is not None and longest > 0:
        ctx.longest = Meters(longest)
    else:
        old = _number(start.get("longest_run_8w_km"))
        if old is not None and old > 0 and km(ctx.longest) != round(old, 1):
            ctx.longest = Meters(old * 1000.0)
    km0, biggest = _number(basis.get("km0_m")), _number(basis.get("biggest_m"))
    if km0 is not None and km0 > 0:
        ctx.km0 = Meters(km0)
        if biggest is not None and biggest >= 0:
            ctx.ceiling = (_ceiling_of(ctx, km0, biggest), Meters(biggest))
            return
    else:
        ctx.km0 = _derived_km0(ctx, start, before, h)
    ctx.ceiling = _derived_ceiling(ctx, body, before, h)


def _derived_km0(ctx: Context, start: Mapping[str, Any], before: Sequence[float], h: "_History") -> Meters:
    """A plan stored before plan_basis: the km0 its stored numbers allow (_km0_range: the rounded start km0 and
    the first weeks' targets that grew from it): the mean of the weeks it was built on while this snapshot still
    holds them, else this snapshot's or the rounded one, the first inside the range; else its middle."""
    n = int(ctx.rules["km0_weeks"])
    old = _number(start.get("km0"))
    lo, hi = _km0_range(ctx, old, h)
    if hi <= lo:
        return Meters(old * 1000.0) if old is not None and old > 0 else ctx.km0
    exact = [sum(before[-n:]) / n] if len(before) >= n else []
    for c in exact + [float(ctx.km0), (old or 0.0) * 1000.0]:
        if lo <= c < hi:
            return Meters(c)
    return Meters((lo + hi) / 2.0)


def _km0_range(ctx: Context, old: Optional[float], h: "_History") -> Tuple[float, float]:
    """[lo, hi) of the km0 that gives the stored start km0 (rounded) and the stored targets of the first weeks,
    followed while each week grows from the last one's whole target and the range stays open."""
    lo, hi = (old * 1000.0 - 50.0, old * 1000.0 + 50.0) if old is not None and old > 0 else (0.0, math.inf)
    mult = 1.0  # the last normal week's base as a multiple of km0
    for day in sorted(d for d, (kind, _t) in h.targets.items() if kind != "week0"):
        kind, target_km = h.targets[day]
        f = _chain_factor(ctx, kind, day)
        if f is None:
            break
        m = mult * f
        new_lo, new_hi = max(lo, (target_km * 1000.0 - 50.0) / m), min(hi, (target_km * 1000.0 + 50.0) / m)
        if new_hi <= new_lo:
            break
        lo, hi = new_lo, new_hi
        if kind == "normal":
            mult = m
    return lo, hi


def _derived_ceiling(
    ctx: Context, body: Mapping[str, Any], before: Sequence[float], h: "_History"
) -> Tuple[Meters, Meters]:
    """A plan stored before plan_basis: peak_ceiling from this snapshot's weeks before the plan began, held to
    the stored plan's own numbers: the target of the week it capped (warning peak_capped), or above every
    normal week's target when it capped none."""
    biggest = Meters(max(list(before)[-int(ctx.rules["history_weeks"]) :], default=0.0))
    ceiling = _ceiling_of(ctx, ctx.km0, biggest)
    capped: Optional[float] = None
    for w in body.get("warnings") or []:
        if isinstance(w, Mapping) and w.get("id") == "peak_capped" and w.get("dates"):
            try:
                day = dt.date.fromisoformat(str(w["dates"][0]))
            except (TypeError, ValueError):
                continue
            if day in h.targets:
                capped = h.targets[day][1]
                break
    if capped is not None:
        pc = by_distance(ctx.rules, ctx.inputs.rules_distance, "peak_ceiling")
        over = Meters(ctx.km0 + float(pc["over_km0_km"]) * 1000.0)
        if km(ceiling) != round(capped, 1):
            ceiling = over if km(over) == round(capped, 1) else Meters(capped * 1000.0)
    else:
        top = max((t for kind, t in h.targets.values() if kind == "normal"), default=0.0) * 1000.0
        if ceiling < top - 50.0:
            ceiling = Meters(top + 50.0)
    return ceiling, biggest


def _derived_base(w: Week, ctx: Context, ceiling: float) -> Meters:
    """A past normal week of a plan stored before plan_basis: the base its stored next week's target came from
    (a rule-7 cut, an ACWR cut or a calendar week placed less, and the stored plan does not say so): the base
    from what it placed, or its whole target, the first that gives the next week its stored target; with
    neither, the base that target came from."""
    nxt = w.start + dt.timedelta(days=7)
    stored = ctx.stored_targets.get(nxt)
    if stored is None:
        return w.base
    kind, target_km = stored
    for b in (float(w.base), float(w.target)):
        t = _next_target(ctx, kind, nxt, b, ceiling)
        if t is None:
            return w.base
        if km(t) == round(target_km, 1):
            return Meters(b)
    f = _chain_factor(ctx, kind, nxt)
    if not f or (kind == "normal" and target_km * 1000.0 >= ceiling - 50.0):
        return w.base
    return Meters(min(float(w.target), target_km * 1000.0 / f))


def plan_basis(plan: Mapping[str, Any]) -> Dict[str, Any]:
    """What a later rebuild of this plan grows from (build_plan(history=...)), JSON-ready: km0, the longest
    run and the peak ceiling it was first built with, the day it counts as first built (born: a plan built on
    a Sunday whose week 1 has no Monday session is not one built on that Monday), and each week's base (normal weeks), rule-7 cut and the
    km of its ACWR-cut sessions before the cut. plan_tools stores it with the version, outside the answer."""
    own = plan["_check"].get("basis")
    if own is not None:  # v4: a plan of another sport carries its own (plan_multi): a dict (bike) or a callable (swim)
        got: Dict[str, Any] = own() if callable(own) else copy.deepcopy(own)
        return got
    ctx: Context = plan["_check"]["ctx"]
    ceiling, biggest = plan_ceiling(ctx)
    weeks: Dict[str, Any] = {}
    for w in plan["_check"]["weeks"]:
        if w.kind == "week0":
            continue
        entry: Dict[str, Any] = {}
        if w.kind == "normal":
            entry["base_m"] = float(w.base)
            if w.base_placed is not None:
                entry["placed_m"] = float(w.base_placed)
        if w.b_cut:
            entry["b_cut_m"] = float(w.b_cut)
        built = {k: float(op[1]) for k, op in sorted(w.acwr_ops.items()) if float(op[1]) > float(op[2])}
        if built:
            entry["built_m"] = built
        if w.review_cap is not None and w.review_from is not None:
            entry.update(cap_m=float(w.review_cap), cap_from=w.review_from.isoformat())
        if w.review_cut > 0:
            entry["review_cut_m"] = float(w.review_cut)
        if entry:
            weeks[w.start.isoformat()] = entry
    born = ctx.born or ctx.snapshot.today
    return {
        "born": born.isoformat(),
        "km0_m": float(ctx.km0),
        "longest_m": float(ctx.longest),
        "ceiling_m": float(ceiling),
        "biggest_m": float(biggest),
        "weeks": weeks,
    }


def quality_left(quality: Sequence[str], carried: Sequence[Session]) -> Tuple[str, ...]:
    """The week's quality kinds not yet taken by its carried sessions (a carried kind is not planned again; a
    carried quality session of another kind takes the first hard one, carried strides the strides)."""
    left = list(quality)
    for s in carried:
        if s.role in QUALITY_ROLES:
            same = [q for q in left if quality_base(q) == s.role]
            hard = [q for q in left if hard_quality(q)]
            if same or hard:
                left.remove((same or hard)[0])
        elif s.role == "strides" and "strides" in left:
            left.remove("strides")
    return tuple(left)


def _same_days(a: Sequence[Session], b: Sequence[Session]) -> bool:
    def shape(xs: Sequence[Session]) -> List[Tuple[dt.date, str, float]]:
        return sorted((x.date, x.role, km(x.distance)) for x in xs)

    return shape(a) == shape(b)


def _own_keys(w: Week, ctx: Context) -> None:
    """One key per session (rule 1): a carried session keeps its key (a moved one keeps the day it was planned
    on); a new session whose key it holds takes the stored version's key of its day, else the key of another
    day of its week that no session holds."""
    used = {x.key for ww in ctx.all_weeks if ww is not w for x in ww.sessions}
    used |= {x.key for x in w.sessions if x.history}
    for x in sorted((x for x in w.sessions if not x.history), key=lambda x: (x.date, x.key)):
        if x.key in used:
            tail = x.key.rsplit("-", 1)[-1]
            slot = tail if tail in SESSION_SLOTS else "run"
            stored = ctx.keys_after.get(x.date) if x.role not in ("race", "b_race") else None
            options = ([stored] if stored else []) + [session_key(d, slot) for d in w.days()]
            x.key = next((k for k in options if k not in used), x.key)
        used.add(x.key)


def _fill_current(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int], carried: Sequence[Session]) -> None:
    """A rebuilt plan's current week (rule 1): the stored days up to today stay. The week is planned as first
    planned; when its own days up to today are the carried ones, its later days stay as planned. Else the days
    after today are planned again around the carried ones (fill_week(carried=...)) from the week's target less
    the larger of the carried km and the km the week as planned had on those days (nothing made up)."""
    today = ctx.snapshot.today
    hard_before, n_warnings, index_before = set(hard), len(ctx.warnings), dict(index)
    fill_week(w, ctx, hard, index)
    _review_cap(w, ctx)
    mine = [s for s in w.sessions if s.date <= today]
    if _same_days(mine, carried):
        w.sessions = sorted(list(carried) + [s for s in w.sessions if s.date > today], key=lambda s: (s.date, s.key))
    else:
        del ctx.warnings[n_warnings:]
        hard.clear()
        hard.update(hard_before | {s.date for s in carried if s.hard_or_long})
        index.clear()
        index.update(index_before)
        past_m = max(
            sum(float(s.distance) for s in carried if s.counts), sum(float(s.distance) for s in mine if s.counts)
        )
        opens = ctx.opens_after
        ctx.opens_after = today
        try:
            fill_week(w, ctx, hard, index, carried=carried, past_m=past_m)
        finally:
            ctx.opens_after = opens
        _review_cap(w, ctx, carried)
    _own_keys(w, ctx)


def _review_cap(w: Week, ctx: Context, frozen: Sequence[Session] = ()) -> None:
    """plan_review's accepted cap of a rebuilt week (Week.review_cap): its days after the review day are cut
    to it as the review cut them (_cap_week, the order plan_review's cap follows); review_cut: the metres it
    took off, which count as planned (the weeks after grow from the week at its cut size)."""
    w.review_cut = 0.0
    if w.review_cap is None:
        return
    before = sum(s.distance for s in w.sessions if s.counts)
    keep = list(frozen) + [s for s in w.sessions if w.review_from is not None and s.date <= w.review_from]
    _cap_week(w, w.review_cap, ctx, keep)
    w.review_cut = max(0.0, before - sum(s.distance for s in w.sessions if s.counts))


def _build_core(
    inputs: PlanInputs,
    snap: Snapshot,
    rules: Mapping[str, Any],
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
    layout: Optional[Any] = None,
) -> Tuple[List[Week], Context]:
    ctx = context(inputs, snap, rules)
    if layout is None and history is None and float(ctx.km0) < float(ctx.rules["easy_min_km"]) * 1000.0:
        # V2-F4 (1.2.2): the weekly targets grow from km0, and a week under the shortest run the plan plans
        # holds no run at all: every week planned 0 km and growth_cap failed (a preview with no commit token).
        # Refused in plain words, as a history of no runs is (a plan of several sports starts such a runner as a
        # new one: plan_multi._run_snapshot)
        raise PlanError(
            f"under {ctx.rules['easy_min_km']:g} km of running a week in the last "
            f"{ctx.rules['km0_weeks']} weeks ({km(ctx.km0)} km), so the plan has no starting volume: "
            f"its shortest run is {ctx.rules['easy_min_km']:g} km"
        )
    if layout is not None:  # v4 multisport: plan_multi's week layout, ceiling and combined load cap
        ctx.layout = layout
        if getattr(layout, "preset", None) is not None:  # D-long: a triathlon's run leg
            # what the race needs: the leg, at least the smallest long run of its distance (feasibility
            # min_long_km: a sprint's 5 km leg 8 km), at most max_long_m and the long run's time cap (a 70.3
            # 21.1 km; a full about 30 km, the marathon's 32 km or the 3-hour cap at the long-run pace)
            t_cap = long_time_cap(ctx.paces, ctx.rules, inputs.easy_band_slowdown)
            own = float(ctx.rules["feasibility"][inputs.rules_distance]["min_long_km"]) * 1000.0
            ctx.long_need = Meters(
                min(
                    [max(float(inputs.distance_m or 0.0), own), float(max_long_m(ctx))]
                    + ([float(t_cap)] if t_cap is not None else [])
                )
            )
            ctx.long_share_max = float(rules["tri_long_share_max"])
        cap = layout.ceiling_cap("run")
        if cap is not None:
            ceiling, biggest = plan_ceiling(ctx)
            if float(cap) < float(ceiling):  # 1.2.0 app test: the capped warning says what holds the runs
                ctx.ceiling_note = getattr(layout, "ceiling_notes", {}).get("run")
            ctx.ceiling = (Meters(max(float(ctx.km0), min(float(ceiling), float(cap)))), biggest)
    today = snap.today
    # An existing plan first built on `born` keeps its week grid once its week 1 has begun: the weeks, phases,
    # deloads and quality kinds of the plan built then. This week is planned as a week of that grid (not a
    # week 0) from where it was first planned; the weeks before it are history and are not planned again.
    first = week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= monday(today)
    ctx.born = min(born, today) if born is not None else today
    weeks, windows, warnings = skeleton(inputs, today, rules, first=first if anchored else None)
    ctx.windows = windows
    ctx.warnings.extend(warnings)
    assign_quality(weeks, ctx)
    past: List[Week] = []
    carried: List[Session] = []
    if history is not None:
        # The stored version (rule 1): its weeks that ended by today are history, kept whole, and the volume
        # chain, rule 3's step and rule 7's references go on from them; today's week keeps its stored days up
        # to today and plans only the days after today around them; the merged plan is checked whole.
        h = _history_of(history, today, inputs)
        ctx.rebuilt = True
        past, carried, ctx.keys_after = h.weeks, h.carried, h.keys_after
        for s in carried + [s for w in past for s in w.sessions]:
            # the stored km are rounded to 0.1: the metres the steps give at this plan's paces when they round
            # to the same km (a timed recovery's metres come from the pace)
            if s.counts and s.steps:
                exact = Meters(round(sum(step_distance(st, ctx.paces) for st in s.steps), 0))
                if km(exact) == km(s.distance):
                    s.distance = exact
        _rebase(ctx, history, h)
        raw_basis = history.get("basis")
        if not (isinstance(raw_basis, Mapping) and _number(raw_basis.get("km0_m"))):
            ctx.stored_targets, ctx.derive_until = h.targets, h.reviewed
    if born is not None and anchored:
        weeks = [w for w in weeks if w.end > today]
        ctx.opens_after = max(min(born, today), monday(today) - dt.timedelta(days=1))
    if history is not None:
        for w in past + weeks:  # a past week keeps it too (rule 4 counts its room from it)
            w.review_cap, w.review_from = h.caps.get(w.start, (None, None))
    past = [w for w in past if not weeks or w.start < weeks[0].start]
    hard: Set[dt.date] = {s.date for w in past for s in w.sessions if s.hard_or_long}
    index: Dict[str, int] = {}
    w0 = None if anchored else week0(ctx)
    held = bool(weeks) and weeks[0].start <= today  # a planned week holds today
    if carried and not held and (w0 is None or w0.start != monday(today)):
        w0 = Week(0, monday(today), "base", "week0")  # carried days with no planned week left to hold them
    all_weeks = sorted(past + ([w0] if w0 is not None else []) + weeks, key=lambda w: w.start)
    ctx.all_weeks = all_weeks
    if w0 is not None and carried and not held:
        w0.sessions = sorted(carried + [s for s in w0.sessions if s.date > today], key=lambda s: (s.date, s.key))
        w0.target = Meters(sum(s.distance for s in w0.sessions if s.counts))
        _own_keys(w0, ctx)
        hard |= {s.date for s in carried if s.hard_or_long}
    ctx.load = load_model(snap, ctx)
    if layout is not None:  # the coordinator caps the load of every sport together (plan_multi.combined_cap)
        ctx.load.enforced = False
    if w0 is not None:
        enforce_acwr(w0, ctx)

    def place(w: Week) -> None:
        if w.history:
            return
        if history is not None and held and w is weeks[0]:
            _fill_current(w, ctx, hard, index, carried)
        else:
            fill_week(w, ctx, hard, index)
            _review_cap(w, ctx)

    assign_targets(
        [w for w in past if w.kind != "week0"] + weeks,
        ctx,
        place,
        lambda w: _capacity(w, ctx, hard, index),
        lambda w: _clean_week(w, ctx, hard, index),
    )
    ctx.built_longs = _longs(all_weeks, ctx)
    if history is not None:
        # the plan is built: from here on (overrides, invariants) no day up to today is a run day of it
        ctx.opens_after = today
    reenforce_acwr(all_weeks, ctx)  # item 12: the days after a week before the next week's first run
    q1_strides_after_cuts(all_weeks, ctx)
    if layout is None:  # a plan of several sports says them after its coordinator's cuts (plan_multi.run_split)
        ctx.warnings.extend(run_split_warnings(all_weeks, ctx))
    return all_weeks, ctx


def week_numbers_text(numbers: Sequence[int]) -> str:
    """Week numbers as a warning says them: "week 4", "weeks 1-3, 5 and 7"."""
    spans: List[List[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    parts = [str(a) if a == b else f"{a}-{b}" for a, b in spans]
    said = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"week{'s' if len(spans) > 1 or spans[0][0] != spans[0][1] else ''} {said}"


def run_split_warnings(weeks: Sequence[Week], ctx: Context) -> List[Dict[str, Any]]:
    """Rules v7 (1.2.4), every plan with runs but a triathlon (G2's base deload: a 7.6 km strides run beside a
    7.5 km long run, its third run day empty and unsaid; G17's deload 6.6 km beside 6.4 km): a plan of runs from
    _build_core, a run on a week layout from plan_multi.run_split. fewer_run_days names the weeks whose easy km
    are on fewer runs than their free run days, as each run would be under the easy minimum
    (Week.easy_runs_merged; a triathlon's has its own, plan_multi.fewer_run_days, which names these weeks beside
    its fewer, longer runs). easy_longer_than_long names the weeks with an easy or strides run longer than their
    long run, which could not take the excess within its own caps (_cap_at_long_run) or was cut after (rule 7,
    the load cap): the week's km stay on the easy runs."""
    out: List[Dict[str, Any]] = []
    merged = [w for w in weeks if w.easy_runs_merged and not w.history]
    if merged:
        out.append(
            {
                "id": "fewer_run_days",
                "dates": [w.start.isoformat() for w in merged],
                "detail": (
                    f"{len(merged)} week(s) plan fewer easy runs than their free run days would hold "
                    f"({week_numbers_text([w.number for w in merged])}): split over every free run day the easy runs would "
                    f"be under the {float(ctx.rules['easy_min_km']):g} km easy minimum, so the same km are on fewer run "
                    f"days; the long run and the quality runs stay as they are"
                ),
            }
        )
    over: List[Tuple[Week, float, float]] = []
    for w in weeks:
        longs = [float(s.distance) for s in w.sessions if s.role == "long" and s.is_run]
        easy = [float(s.distance) for s in w.sessions if s.role in EASY_ROLES and s.is_run]
        if not w.history and longs and easy and max(easy) > max(longs) + EPS_M:
            over.append((w, max(easy), max(longs)))
    if over:
        # rule 7 only in a plan with a B race (a fitness plan's texts name no race)
        caps = "rule 3, rule 7 around a B race" if ctx.windows else "rule 3"
        out.append(
            {
                "id": "easy_longer_than_long",
                "dates": [w.start.isoformat() for w, _e, _l in over],
                "detail": (
                    f"{len(over)} week(s) plan an easy or strides run longer than the long run ("
                    + "; ".join(f"week {w.number}: {km(e)} km, the long run {km(lg)} km" for w, e, lg in over)
                    + f"): the long run is at its own caps ({caps}) or the load cap cut it, so the week's km stay on the "
                    "easy runs"
                ),
            }
        )
    return out


def q1_strides_after_cuts(weeks: Sequence[Week], ctx: Context) -> None:
    """q1_to_strides names a strides run the plan has: a week whose strides run the ACWR cap dropped (item 12,
    after fill_week said so) and that has none left says q1_dropped instead."""
    for w in weeks:
        cut = any(op[0] == "strides" and float(op[2]) <= 0 for op in w.acwr_ops.values())
        if not cut or any(s.role == "strides" for s in w.sessions):
            continue
        dates = [w.start.isoformat(), w.end.isoformat()]
        for k, warning in enumerate(ctx.warnings):
            if warning["id"] == "q1_to_strides" and warning.get("dates") == dates:
                ctx.warnings[k] = {"id": "q1_dropped", "dates": dates, "detail": _FALLBACK_TEXT["q1_dropped"]}


def _capacity(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int]) -> Tuple[float, int]:
    """(km, sessions) week `w` would get with no blocked dates, no fixed calendar sessions and every day open
    (closed_days: none of its days on or before today); a dry run that changes nothing (its warnings are
    dropped)."""
    opens = ctx.opens_after
    if closed_days(w, ctx):
        opens = min(ctx.opens_after or ctx.snapshot.today, w.start - dt.timedelta(days=1))
    dry_ctx = dataclasses.replace(
        ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), fixed={}, warnings=[], opens_after=opens
    )
    dry = dataclasses.replace(w, sessions=[])
    with _without_calendar(ctx):
        fill_week(dry, dry_ctx, set(hard), dict(index))
    counted = [s for s in dry.sessions if s.counts]
    return sum(s.distance for s in counted) + dry.b_cut, len(counted)


def _without_calendar(ctx: Context) -> Any:
    """The dry runs' view of a multisport plan's week layout (ctx.layout) with no calendar session on its days
    (plan_multi.MultiLayout.without_calendar), as the dry run's own fixed sessions are cleared; a plan of runs
    alone has no layout (nothing changes)."""
    hook = getattr(ctx.layout, "without_calendar", None)
    return hook() if hook is not None else contextlib.nullcontext()


def _clean_week(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int]) -> Callable[[Meters, Meters], float]:
    """Taken before week `w` is placed: f(target, long_target) gives the km a clean week of its run days
    places at that target (no blocked dates, no fixed calendar sessions, every day open, as _capacity; what
    rule 7 takes off a long run counted), a dry run that changes nothing. Rule 2's floor is never above it."""
    hard0, index0 = set(hard), dict(index)

    def run(target: Meters, long_target: Meters) -> float:
        opens = ctx.opens_after
        if closed_days(w, ctx):
            opens = min(ctx.opens_after or ctx.snapshot.today, w.start - dt.timedelta(days=1))
        dry_ctx = dataclasses.replace(
            ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), fixed={}, warnings=[], opens_after=opens
        )
        dry = dataclasses.replace(w, sessions=[], target=target, long_target=long_target, long_full=long_target)
        with _without_calendar(ctx):
            fill_week(dry, dry_ctx, set(hard0), dict(index0))
        return float(sum(s.distance for s in dry.sessions if s.counts)) + dry.b_cut

    return run


# --- planned all-sport ACWR (rules v2, item 12) ---------------------------------------------------------------


@dataclasses.dataclass
class LoadModel:
    """Planned daily training load: minutes x the sport's load per minute from the recent activity list.
    Days up to today carry the recorded loads, later days the plan's runs, the B races and the fixed calendar
    sessions. enforced: the model tracked Garmin's reported ratio within the tolerance on enough check days."""

    lpm: Dict[str, float]  # load per minute by sport group ("all": every sport)
    run_mps: Optional[float]  # the recorded runs' mean speed (minutes of a run without LT speed)
    actual: Dict[dt.date, float]  # recorded load per day, up to today
    fixed: Dict[dt.date, float]  # fixed calendar sessions' planned load per day (today if not done yet)
    checks: List[Dict[str, Any]]
    enforced: bool
    reason: Optional[str]
    cuts: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    deciding_gap: Optional[float] = None  # the min_checks-th smallest gap (unrounded): enforced at <= tolerance


def _ratio(acute: float, chronic: float) -> Optional[float]:
    return acute / chronic if chronic > 0 else None


def acwr_on(day: dt.date, loads: Mapping[dt.date, float], rules: Mapping[str, Any] = RULES) -> Optional[float]:
    """Acute:chronic ratio on `day`: the load of the last 7 days over the last 28 days' load / 4 (both
    ending on `day`), as Garmin's weekly scale; None while the chronic load is 0."""
    a = rules["acwr"]
    acute_n, chronic_n = int(a["acute_days"]), int(a["chronic_days"])
    acute = sum(loads.get(day - dt.timedelta(days=i), 0.0) for i in range(acute_n))
    chronic = sum(loads.get(day - dt.timedelta(days=i), 0.0) for i in range(chronic_n)) * acute_n / chronic_n
    return _ratio(acute, chronic)


def load_model(snap: Snapshot, ctx: Context, plan_sport: str = "run") -> LoadModel:
    """The planned-load model of this snapshot and whether it is enforced (see LoadModel). v4: `plan_sport` is the
    sport of the plan's own sessions; another sport than run without a load rate of its own takes the all-sport
    rate (session_load; plan_multi warns load_rate_fallback)."""
    rules = ctx.rules
    a = rules["acwr"]
    minutes: Dict[str, float] = {}
    loads: Dict[str, float] = {}
    counts: Dict[str, int] = {}
    run_m = run_s = 0.0
    actual: Dict[dt.date, float] = {}
    for act in snap.activity_load:
        if act.date > snap.today or act.seconds <= 0 or act.load < 0:
            continue
        actual[act.date] = actual.get(act.date, 0.0) + act.load
        for sport in (act.sport, "all"):
            minutes[sport] = minutes.get(sport, 0.0) + act.seconds / 60.0
            loads[sport] = loads.get(sport, 0.0) + act.load
            counts[sport] = counts.get(sport, 0) + 1
        if act.sport == "run" and act.meters > 0:
            run_m += act.meters
            run_s += act.seconds
    lpm = {k: loads[k] / minutes[k] for k in sorted(minutes) if minutes[k] > 0}
    mean_min = {k: minutes[k] / counts[k] for k in minutes}
    fixed: Dict[dt.date, float] = {}
    for f in snap.fixed:
        # a session today counts while nothing is recorded today (not done yet)
        if f.own or f.date < snap.today or (f.date == snap.today and snap.today in actual):
            continue
        rate = lpm.get(f.sport, lpm.get("all"))
        mins = f.minutes if f.minutes is not None and f.minutes > 0 else mean_min.get(f.sport, mean_min.get("all"))
        if rate is not None and mins is not None:
            fixed[f.date] = fixed.get(f.date, 0.0) + rate * mins
    checks: List[Dict[str, Any]] = []
    gaps: List[float] = []  # unrounded: the tolerance is compared with the real gap, not the shown one
    for g in sorted(snap.garmin_load, key=lambda x: x.date, reverse=True):
        model = acwr_on(g.date, actual, rules)
        garmin = _ratio(g.acute, g.chronic)
        if model is None or garmin is None:
            continue
        gaps.append(abs(model - garmin))
        checks.append(
            {
                "date": g.date.isoformat(),
                "model": round(model, 2),
                "garmin": round(garmin, 2),
                "gap": round(abs(model - garmin), 2),
                "signed_gap": round(model - garmin, 2),
            }
        )
    tol = float(a["track_tolerance"])
    need = int(a["min_checks"])
    reason: Optional[str] = None
    close = sum(1 for gap in gaps if gap <= tol + 1e-9)
    rated = plan_sport in lpm or (plan_sport != "run" and "all" in lpm)
    if not rated:
        reason = (
            "no recorded run with a Garmin training load, so planned runs have no load"
            if plan_sport == "run"
            else "no recorded activity with a Garmin training load, so planned sessions have no load"
        )
    elif len(checks) < need:
        reason = (
            f"Garmin's acute and chronic load were read on {len(checks)} of the check days (at least "
            f"{need} needed), so the model could not be compared with Garmin's"
        )
    elif close < need:
        reason = (
            f"the model is within {tol} of Garmin's ratio on {close} of {len(checks)} check days (at least "
            f"{need} needed), so the planned ratio is only reported"
        )
    run_mps = run_m / run_s if run_s > 0 else None
    deciding = sorted(gaps)[need - 1] if rated and len(gaps) >= need else None
    return LoadModel(lpm, run_mps, actual, fixed, checks, reason is None, reason, deciding_gap=deciding)


def b_race_minutes(b: BRace, model: Optional[LoadModel], rules: Mapping[str, Any] = RULES) -> float:
    """A B race's estimated duration: the documented default of its kind (rules acwr.b_race_minutes); a run
    race is a half marathon at the recorded mean run speed (else, or without a load model, that default)."""
    table = rules["acwr"]["b_race_minutes"]
    if b.kind == "run" and model is not None and model.run_mps:
        return float(DISTANCES["half"]) / model.run_mps / 60.0
    if b.kind not in table:  # v4 (step E): the kinds added in 1.2
        return float((rules.get("b_race_v4") or RULES["b_race_v4"])["minutes"][b.kind])
    return float(table[b.kind])


def race_sessions_json(
    week_list: List[Dict[str, Any]],
    weeks: Sequence[Week],
    inputs: PlanInputs,
    model: Optional[LoadModel],
    rules: Mapping[str, Any],
    a_minutes: Optional[float] = None,
    a_km: Any = ...,
) -> None:
    """The race sessions of an answer's weeks, with the numbers the plan knows (app test 8a: a triathlon's race
    had minutes null and km the sum of its legs; a B race km 0.0, minutes null and, in a run plan, no sport, so
    a bike B race read as a 0 km run, while the load model counts its minutes). A B race: its sport when it is
    not a run (its kind's, "tri" for a triathlon), the minutes the load model counts (b_race_minutes) and km
    null (no distance is planned). The A race: a_minutes when its own steps give none (a triathlon's event, a run's goal or
    prediction), and a_km when given (a triathlon: null, its legs are in the structure). The days a rebuilt
    plan keeps as stored are left as they are."""
    raw = {s.key for w in weeks for s in w.sessions if s.raw is not None}
    b_of = {b.date.isoformat(): b for b in inputs.b_races}
    for wj in week_list:
        for sj in wj.get("sessions") or []:
            if sj.get("key") in raw:
                continue
            if sj.get("role") == "b_race" and sj.get("date") in b_of:
                b = b_of[sj["date"]]
                sj.update(km=None, minutes=int(round(b_race_minutes(b, model, rules))))
                # its sport only when it is not a run, as every session's (a run B race keeps the bytes of a run
                # plan, which has no sport anywhere)
                sport = plan_sports.B_RACE_KIND_SPORT.get(b.kind, "run")
                if sport != "run":
                    sj["sport"] = sport
                else:
                    sj.pop("sport", None)
            elif sj.get("role") == "race":
                if sj.get("minutes") is None and a_minutes:
                    sj["minutes"] = int(round(float(a_minutes)))
                if a_km is not ...:
                    sj["km"] = a_km


def run_race_minutes(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[float]:
    """A run A race's minutes when its race step has no pace: the goal, else the time a plan without a goal paces
    from (realistic_goal_s: Garmin's prediction or the LT time)."""
    secs = inputs.goal_time_s or realistic_goal_s(inputs, snap, rules)
    return float(secs) / 60.0 if secs else None


def session_load(s: Session, ctx: Context) -> float:
    """A planned session's load: a run's estimated minutes (pace bands, else the recorded mean run speed) x
    the run load per minute; a B race's estimated minutes x the all-sport load per minute. The A race is not
    counted."""
    model = ctx.load
    if model is None:
        return 0.0
    if s.role == "b_race":
        b = ctx.b_race_on(s.date)
        rate = model.lpm.get("all")
        return b_race_minutes(b, model, ctx.rules) * rate if b is not None and rate is not None else 0.0
    if s.sport == "swim":  # v4 (step C): a swim's estimated minutes x the swim load per minute
        return _planner("swim").session_load(s, ctx)
    if s.counts and s.sport != "run":
        # v4: another sport's session (plan_multi): its timed steps' minutes x its sport's load per minute, the
        # all-sport rate without one
        rate = model.lpm.get(s.sport, model.lpm.get("all"))
        other = session_seconds(s, ctx.paces)
        return float(other) / 60.0 * rate if other is not None and rate is not None else 0.0
    if not s.counts or "run" not in model.lpm:
        return 0.0
    secs = session_seconds(s, ctx.paces)
    if secs is None:
        if not model.run_mps:
            return 0.0
        secs = Seconds(s.distance / model.run_mps)
    return float(secs) / 60.0 * model.lpm["run"]


def _report_days(w: Week, ctx: Context) -> List[dt.date]:
    """Week w's days whose planned ratio is reported: after today, before the A race."""
    return [d for d in w.days() if ctx.snapshot.today < d < ctx.inputs.race_date]


def _acwr_floor(w: Week, ctx: Context) -> float:
    return float(ctx.rules["acwr"]["min_keep_of_target"]) * (float(w.target) - w.cal_credit)


def calendar_credit_of(w: Week, sport: str) -> float:
    """D-cal: the long target week w's long calendar session of sport stands in for (0.0 without one)."""
    if sport == "run":
        return w.cal_credit
    v = w.volumes.get(sport)
    return v.cal_credit if v is not None else 0.0


def _planned(w: Week) -> float:
    return float(sum(s.distance for s in w.sessions if s.counts))


def placed_of(slot: str, measure: Callable[[Session], float]) -> Callable[[Week], float]:
    """A week's placed volume of one sport: `measure` summed over its counted sessions of that key slot (a run
    planner's weeks hold no brick runs, keyed "-brick")."""
    return lambda w: math.fsum(measure(s) for s in w.sessions if s.counts and s.key.endswith("-" + slot))


def volume_after_passes(
    warnings: Sequence[Dict[str, Any]],
    weeks: Sequence[Week],
    slot: str,
    placed: Callable[[Week], float],
    before: Mapping[dt.date, float],
    say: Callable[[Week], str],
    tol: float,
) -> None:
    """App test 6b and 6g: volume_capped describes a week as its planner built it. When the load cap later cut a
    session of that sport in the week (acwr_cut) or the athlete's edits changed its sessions (overrides.applied),
    the text goes on with what the week holds in the end ("...; then the load cap's cut left the week at 3100 of
    3800 m"), so it never states a total the week no longer holds (a fictional 10K with swims said "the week ends
    at 3200 of 3800 m" beside 3100 m of swims; a gran fondo week emptied by edits kept "easy rides stop at 90
    min").
    `warnings`: that sport planner's own; `before`: each week's placed volume before the edits (empty without
    edits); `say(w)`: the week's final "placed of target unit"."""
    by = {w.start.isoformat(): w for w in weeks}
    for x in warnings:
        if x.get("id") != "volume_capped" or not x.get("dates") or "; then " in str(x.get("detail")):
            continue
        w = by.get(str(x["dates"][0]))
        if w is None:
            continue
        causes = []
        if any(k.endswith("-" + slot) and float(op[2]) < float(op[1]) for k, op in w.acwr_ops.items()):
            causes.append("the load cap's cut (acwr_cut)")
        now = placed(w)
        if abs(now - before.get(w.start, now)) > tol:
            causes.append("your edits (overrides.applied)")
        if causes and now <= tol and w.start in before and "your edits (overrides.applied)" in causes:
            # C15 (1.2.2): a week the edits emptied keeps no reason of the week as built, which no longer holds
            # (a gran fondo week with every ride rested opened "every ride day holds a long or quality ride, so
            # the week ends below its target"): what it was planned at, then the edits
            x["detail"] = (
                f"week {w.number} was planned at {calendar_volume_text(slot, before[w.start])}; then "
                f"{' and '.join(causes)} left the week at {say(w)}"
            )
        elif causes:
            x["detail"] = f"{x['detail']}; then {' and '.join(causes)} left the week at {say(w)}"


_B_HELD = re.compile(r"^the long (run|ride) is (held at|an easy run of) ([\d.]+) (km|min), ")


def long_of(weeks: Sequence[Week], slot: str, shown: Callable[[Session], Any]) -> Dict[Tuple[dt.date, str], Any]:
    """Each day's long and easy session of one sport, as the answer shows it (`shown`), by (day, role):
    held_after_passes' "before"."""
    return {
        (s.date, s.role): shown(s)
        for w in weeks
        for s in w.sessions
        if s.role in ("long", "easy") and s.counts and s.key == session_key(s.date, slot)
    }


def held_after_passes(
    warnings: Sequence[Dict[str, Any]],
    weeks: Sequence[Week],
    slot: str,
    shown: Callable[[Session], Any],
    before: Mapping[Tuple[dt.date, str], Any],
) -> None:
    """Fuzz of the warning-number checker (round 5): b_race_capped says "the long run is held at 7.0 km" (or "the
    long ride ... at 30 min") when rule 7 caps it, before the week's own later passes: a small week's cut
    (_cap_week), a long ride that gives way so an easy ride fits (_event_long_yields), the load cap's cut or the
    athlete's edits can take that long session further down or off its day, and the text then named a number
    the day no longer held. The text goes on with what the day holds in the end ("...; then fitting the week's
    target left it at 6.7 km", "...; then the load cap's cut (acwr_cut) left no long ride that day"). The same
    for a held long run that became an easy run of its km ("the long run is an easy run of 4.2 km, ...": the
    day's easy run, "left no run that day" when it is gone).
    `before`: each day's long and easy session before the edits (long_of; empty without edits)."""
    longs = long_of(weeks, slot, shown)
    by_day = {d: w for w in weeks for d in w.days()}
    for x in warnings:
        m = _B_HELD.match(str(x.get("detail", "")))
        if x.get("id") != "b_race_capped" or m is None or not x.get("dates") or "; then " in str(x["detail"]):
            continue
        if (m[1] == "run") != (slot == "run"):
            continue
        day = dt.date.fromisoformat(str(x["dates"][0]))
        role = "long" if m[2] == "held at" else "easy"
        now = longs.get((day, role))
        if now is not None and str(now) == m[3]:
            continue
        w = by_day.get(day)
        cut = w is not None and any(
            k.startswith(day.strftime("%Y%m%d")) and k.endswith("-" + slot) and float(op[2]) < float(op[1])
            for k, op in w.acwr_ops.items()
        )
        cause = (
            "your edits (overrides.applied)"
            if before and before.get((day, role)) != now
            else "the load cap's cut (acwr_cut)"
            if cut
            else "fitting the week's target"
        )
        gone = f"no long {m[1]}" if role == "long" else f"no {m[1]}"
        x["detail"] = (
            f"{x['detail']}; then {cause} left it at {now} {m[4]}"
            if now is not None
            else f"{x['detail']}; then {cause} left {gone} that day"
        )


# Rule 4's smallest quality sessions (quality_work's minimums): an ACWR cut takes reps off down to these.
QUALITY_MIN_REPS = {"threshold": 1, "intervals": 3}
EASY_ROLES = ("easy", "strides")


def _built_m(w: Week, s: Session) -> float:
    """A session's distance before the ACWR cuts of its week."""
    op = w.acwr_ops.get(s.key)
    return float(op[1]) if op is not None else float(s.distance)


def _cap_sessions(weeks: Sequence[Week], ctx: Context) -> List[Tuple[Week, Session, bool]]:
    """The plan as the ratio cap counts it: (week, session, an ACWR cut may change it). A session a reduce-only
    override (easy, cap_km, rest, cap_week_km) changed or removed counts as it was before that override and is
    never cut: easing a run never makes the cap cut another one."""
    out: List[Tuple[Week, Session, bool]] = []
    for w in weeks:
        for s in w.sessions:
            was = ctx.cap_as.get(s.key)
            out.append((w, s, True) if was is None else (w, dataclasses.replace(was, date=s.date), False))
    for key in sorted(ctx.cap_ghosts):
        gw, g = ctx.cap_ghosts[key]
        out.append((gw, g, False))
    return out


def _loads_of(sessions: Iterable[Session], ctx: Context) -> Dict[dt.date, float]:
    model = ctx.load
    if model is None:
        return {}
    out = dict(model.actual)
    for d, v in model.fixed.items():
        out[d] = out.get(d, 0.0) + v
    for s in sessions:
        if s.date > ctx.snapshot.today:
            out[s.date] = out.get(s.date, 0.0) + session_load(s, ctx)
    return out


def day_loads(weeks: Sequence[Week], ctx: Context) -> Dict[dt.date, float]:
    """Load per day: recorded up to today, then the fixed sessions, the B races and the plan's runs."""
    return _loads_of((s for w in weeks for s in w.sessions), ctx)


def acwr_cap_days(
    weeks: Sequence[Week], ctx: Context, days: Optional[Iterable[dt.date]] = None
) -> List[Tuple[dt.date, float, Week]]:
    """(day, ratio, owner week) of the days the cap acts on (all of them, or those of `days`): after today and
    before the A race (a B race day too: its mini-taper runs can lower it), with a planned run in the 7
    days ending on it (a cut of one lowers the ratio). The ratio is measured on the plan as the cap counts it;
    the owner is the week of the latest such run."""
    today, race = ctx.snapshot.today, ctx.inputs.race_date
    view = _cap_sessions(weeks, ctx)
    loads = _loads_of((s for _w, s, _c in view), ctx)
    runs = sorted(
        ((s.date, w.number, w) for w, s, _c in view if s.counts and s.date > today), key=lambda x: (x[0], x[1])
    )
    if days is None:
        days = [today + dt.timedelta(days=i) for i in range(1, (race - today).days)]
    acute_n = int(ctx.rules["acwr"]["acute_days"])
    out = []
    for d in days:
        if not today < d < race:
            continue
        lo = d - dt.timedelta(days=acute_n - 1)
        inside = [x for x in runs if lo <= x[0] <= d]
        if not inside:
            continue
        r = acwr_on(d, loads, ctx.rules)
        if r is not None:
            out.append((d, r, inside[-1][2]))
    return out


def _easy_share_ok(sessions: Sequence[Session], ctx: Context) -> bool:
    """Rule 4 as the invariant easy_share measures it: quality work at most 20% of the week's time."""
    hard = sum(hard_seconds(s, ctx.paces)[0] for s in sessions if s.counts)
    total = sum(hard_seconds(s, ctx.paces)[1] for s in sessions if s.counts)
    return not easy_share_over(hard, total, float(ctx.rules["easy_share_min"]))


def _fewer_reps(s: Session, ctx: Context) -> Optional[Session]:
    """A quality session one rep (marathon pace: 1 km) shorter, or None at rule 4's smallest session."""
    r, paces = ctx.rules, ctx.paces
    work = [st for st in _leaves(s.steps) if st.kind == "interval" and st.band == s.role]
    if not work:
        return None
    rep = float(work[0].value)
    if s.role == "mp":
        if rep - 1000.0 < float(r["mp_min_km"]) * 1000.0:
            return None
        return make_session(s.key, s.date, "mp", Meters(0.0), paces, r, (Meters(rep - 1000.0), Meters(rep - 1000.0)))
    times = next((st.times for st in s.steps if st.kind == "repeat"), 1)
    if times - 1 < QUALITY_MIN_REPS[s.role]:
        return None
    return make_session(s.key, s.date, s.role, Meters(0.0), paces, r, (Meters((times - 1) * rep), Meters(rep)))


def acwr_long_floor_m(ctx: Context) -> float:
    """The shortest a load-cap cut takes a long run: the long-run classifier's 15 km, or a shorter distance's
    smallest long run (its feasibility min_long_km: 8 km for a 5K, 12 km for a 10K)."""
    r = ctx.rules
    own = float(r["feasibility"][ctx.inputs.rules_distance]["min_long_km"])
    return min(float(r["long_km_by_classifier"]), own) * 1000.0


# --- the load cap's cuts, one implementation for every sport (rule 12) --------------------------------------------
# 1.2.4 (scan findings 4 and 5): the run, ride and swim planners each had their own copy of the cut finder, the
# loop that takes the cuts and the answer's acwr block, and the combined cap of a plan of several sports a fourth
# cut finder. They drifted: the rides', the swims' and the combined one cut a session a reduce-only override had
# changed (ctx.cap_as), which the run engine and the docs promise never happens. CapSport is what differs per
# sport; cap_may_cut, cap_cuts, enforce_cap, apply_cut and cap_answer are the rest, once.


@dataclasses.dataclass(frozen=True)
class CapSport:
    """One sport's part of the load cap: its unit, its sessions' size, its cuts and its texts."""

    sport: str  # the sessions it cuts (Session.sport)
    unit: str  # "km", "min" or "m": the cuts' keys and texts
    noun: str  # the acwr_cut text's "run km", "ride time", ...
    session_noun: str  # acwr_unplanned's and acwr_edited's "run", ...
    measure: Callable[[Session], float]  # a session's size: metres, a ride's seconds
    shown: Callable[[float], Any]  # a size in `unit` as the texts give it
    target: Callable[[Week], float]  # the week's target, in the measure
    credit: Callable[[Week], float]  # D-cal: the calendar's long session's credit
    rounded: Callable[[float], float]  # a cut rounded down to the sport's step
    shorter: Callable[[Week, Session, float, bool], Optional[Session]]  # (week, session, cut, long_ok)
    share_ok: Callable[[Sequence[Session]], bool]  # rule 4: the week's easy share
    drop_roles: Tuple[str, ...]  # the roles a cut may drop
    built: Callable[[], bool]  # the plan is built (no long session cut since)
    cut_step: float  # the share of the week's target one cut takes
    names: Mapping[str, str] = dataclasses.field(default_factory=dict)  # role names in the texts
    same_within: float = 50.0  # a size change the texts do not name


def cap_may_cut(s: Session, ctx: Context) -> bool:
    """A session the load cap may cut or drop: a counted one after today, not one already done (history) and not
    one a reduce-only override changed: the cap counts that one as it was built (ctx.cap_as) and never cuts it, so
    easing a session never makes the cap cut it or another one (every sport, docs/training-plan.md rule 12)."""
    return s.counts and not s.history and s.date > ctx.snapshot.today and s.key not in ctx.cap_as


def cap_built(w: Week, s: Session, measure: Callable[[Session], float]) -> float:
    """A session's size as built, before the load cap's cuts of its week."""
    op = w.acwr_ops.get(s.key)
    return float(op[1]) if op is not None else measure(s)


def cap_room(cs: CapSport, w: Week, ctx: Context) -> float:
    """What week w may still lose: never under min_keep_of_target x (its target less the calendar's credit)."""
    planned = math.fsum(cs.measure(s) for s in w.sessions if s.counts and s.sport == cs.sport)
    return planned - float(ctx.rules["acwr"]["min_keep_of_target"]) * (cs.target(w) - cs.credit(w))


def cap_cuts(
    cs: CapSport, w: Week, ctx: Context, day: dt.date, long_ok: bool
) -> List[Tuple[Session, Optional[Session]]]:
    """The cuts of week w that lower the planned ratio on `day`, best first: (session, its shorter version or None
    to drop it). Only w's sessions of the sport in the 7 days ending on `day` that the cap may cut (cap_may_cut),
    never taking the week under min_keep_of_target x its target. First shorter sessions, the largest cut for its
    length first (no role order), as the sport cuts them (cs.shorter: a quality session one rep shorter, the long
    one only while long_ok, an easy one 5% of the week's target shorter; each at the sport's floors); each only
    while the week keeps its easy share (or already missed it). Then dropping one of cs.drop_roles, never the
    week's first session (the days before its next one would pass to the week before, already cut), and only
    while the week keeps another (counted as the cap counts the week: a session a reduce-only override made easy
    is not another easy one)."""
    lo = day - dt.timedelta(days=int(ctx.rules["acwr"]["acute_days"]) - 1)
    mine = [s for s in w.sessions if s.counts and s.sport == cs.sport]
    if not mine:
        return []
    room = cap_room(cs, w, ctx)
    cut = cs.rounded(min(cs.cut_step * cs.target(w), room))
    first = min(s.date for s in mine)
    easy_kept = sum(1 for x in mine if (ctx.cap_as.get(x.key) or x).role in cs.drop_roles)
    shorter: List[Tuple[Tuple[float, str], Session, Session]] = []
    drops: List[Tuple[Tuple[float, str], Session]] = []
    for s in mine:
        if not cap_may_cut(s, ctx) or not lo <= s.date <= day:
            continue
        size = cs.measure(s)
        new = cs.shorter(w, s, cut, long_ok)
        if new is not None and 0.0 < size - cs.measure(new) <= room + EPS_M:
            rest = [new if x is s else x for x in w.sessions]
            if cs.share_ok(rest) or not cs.share_ok(w.sessions):
                shorter.append(((-(size - cs.measure(new)) / size, s.key), s, new))
        if s.role in cs.drop_roles and size <= room + EPS_M and easy_kept >= 2 and s.date > first:
            rest = [x for x in w.sessions if x is not s]
            if cs.share_ok(rest) or not cs.share_ok(w.sessions):
                drops.append(((size, s.key), s))
    return [(s, n) for _k, s, n in sorted(shorter, key=lambda x: x[0])] + [
        (s, None) for _k, s in sorted(drops, key=lambda x: x[0])
    ]


def apply_cut(
    w: Week,
    s: Session,
    new: Optional[Session],
    day: dt.date,
    ratio: float,
    measure: Callable[[Session], float] = lambda s: float(s.distance),
) -> None:
    """Takes one cut of week w (new None: drop s) and records it in w.acwr_ops [role, as built, now, date]; the
    week's first cut also records the day and ratio it was for and the week as it was (w.acwr_from)."""
    if not w.acwr_ops:
        w.acwr_first = (day, ratio)
        mine = [x for x in w.sessions if x.counts and x.sport == s.sport]
        before = math.fsum(measure(x) for x in mine)
        if before > w.acwr_from[0]:
            w.acwr_from = (before, len(mine))
    op = w.acwr_ops.setdefault(s.key, [s.role, measure(s), measure(s), s.date])
    if new is None:
        w.sessions.remove(s)
        op[2] = 0.0
    else:
        w.sessions[w.sessions.index(s)] = new
        op[2] = measure(new)


def enforce_cap(cs: CapSport, w: Week, ctx: Context) -> bool:
    """Rule 12 for week w: while the model is enforced and a day w answers for (its own days and, once the plan is
    built, up to 6 days after it, acwr_cap_days' owner) has a planned ratio above the limit, take the best cut
    (cap_cuts) for the highest such day that has one, and again, until no day is above the limit or none has a cut
    left (held: warning acwr_floor in the answer). True when it cut. Never raises a session."""
    model = ctx.load
    w.acwr_held = False
    if model is None or not model.enforced:
        return False
    limit = float(ctx.rules["acwr"]["max"])
    built = cs.built()
    days = [w.start + dt.timedelta(days=i) for i in range(13 if built else 7)]
    cut_any = False
    for _ in range(400):
        over = [(d, r) for d, r, owner in acwr_cap_days(ctx.all_weeks, ctx, days) if owner is w and r > limit + 1e-9]
        if not over:
            break
        for d, r in sorted(over, key=lambda x: (-x[1], x[0])):
            options = cap_cuts(cs, w, ctx, d, not built)
            if options:
                s, new = options[0]
                apply_cut(w, s, new, d, r, cs.measure)
                cut_any = True
                break
        else:
            w.acwr_held = True
            break
    return cut_any


def _run_shorter(w: Week, s: Session, cut: float, long_ok: bool, ctx: Context) -> Optional[Session]:
    """A run as the load cap shortens it: a quality run one rep shorter (down to rule 4's smallest), an easy or
    strides run `cut` shorter (not under the easy minimum), the long run (long_ok: only while the plan is built,
    before the later long runs step from it) `cut` shorter (run_long_floor). None: no such cut."""
    if s.role in QUALITY_ROLES:
        return _fewer_reps(s, ctx)
    if s.role in EASY_ROLES:
        return run_shorter_by(s, cut, float(ctx.rules["easy_min_km"]) * 1000.0, ctx)
    if s.role == "long" and long_ok:
        return run_shorter_by(s, cut, run_long_floor(w, s, ctx), ctx)
    return None


def run_shorter_by(s: Session, by: float, floor: float, ctx: Context) -> Optional[Session]:
    """Run s about `by` metres shorter in whole 100 m, not under `floor`; None when that takes off under 100 m."""
    new_m = _floor_m(max(floor, float(s.distance) - by))
    if float(s.distance) - new_m < 100.0:
        return None
    return make_session(s.key, s.date, s.role, new_m, ctx.paces, ctx.rules)


def run_long_floor(w: Week, s: Session, ctx: Context) -> float:
    """The shortest a load-cap cut takes a long run: acwr_long_floor_m, min_keep_of_target x it as built, and in a
    normal week the last normal week's long run (the next weeks' long runs step from it)."""
    low = max(acwr_long_floor_m(ctx), float(ctx.rules["acwr"]["min_keep_of_target"]) * _built_m(w, s))
    if w.kind == "normal":
        low = max(low, float(w.long_ref))
    return low


RUN_NAMES = {
    "easy": "easy run",
    "strides": "strides run",
    "long": "long run",
    "threshold": "threshold",
    "intervals": "intervals",
    "mp": "marathon pace",
}


def run_cap(ctx: Context) -> CapSport:
    """The runs' part of the load cap (a run plan, the run planner of a plan of several sports)."""
    return CapSport(
        sport="run",
        unit="km",
        noun="run km",
        session_noun="run",
        measure=lambda s: float(s.distance),
        shown=km,
        target=lambda w: float(w.target),
        credit=lambda w: float(w.cal_credit),
        rounded=lambda m: math.floor(m / 100.0 + 1e-9) * 100.0,
        shorter=lambda w, s, cut, long_ok: (
            _run_shorter(w, s, cut, long_ok, ctx) if (s.role in QUALITY_ROLES or cut >= 100.0) else None
        ),
        share_ok=lambda sessions: _easy_share_ok(sessions, ctx),
        drop_roles=EASY_ROLES,
        built=lambda: ctx.built_longs is not None,
        cut_step=float(ctx.rules["acwr"]["cut_step"]),
        names=RUN_NAMES,
    )


def _cut_options(
    weeks: Sequence[Week], ctx: Context, day: dt.date, owner: Week
) -> List[Tuple[Week, Session, Optional[Session]]]:
    """The runs' cuts for `day`, best first: those of the week that owns it (cap_cuts). Never an earlier week's: a
    cut there lowers the chronic load of the days a week after it and so raises their ratio. Empty: nothing
    is left to cut (the day is held)."""
    cs = run_cap(ctx)
    return [(owner, s, n) for s, n in cap_cuts(cs, owner, ctx, day, not cs.built())]


def enforce_acwr(w: Week, ctx: Context) -> bool:
    """Item 12 for a run week (enforce_cap with the runs' cuts)."""
    return enforce_cap(run_cap(ctx), w, ctx)


def _lost_after_cap(w: Week, ctx: Context) -> None:
    """Rule 11 said with the load cap (1.2.3): blocked_run_dropped quotes each lost run's km as the same week
    without blocked dates is filled, before the load cap. That week has more km than the blocked one, so the
    cap may cut there what it leaves alone here, and the plan without the blocked date then shows the run
    shorter, or not at all. w.blocked_capped: per lost run the cap would cut, the metres it would leave (0.0:
    dropped), found by the cap's own cuts (enforce_acwr) on that week in w's place, as the plan stands when w
    is placed; w is left as it was."""
    w.blocked_capped = {}
    if not w.blocked_lost or w.blocked_dry is None or ctx.load is None or not ctx.load.enforced:
        return
    saved = (w.sessions, w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first)
    w.sessions, w.acwr_from, w.acwr_ops, w.acwr_first = list(w.blocked_dry), (0.0, 0), {}, None
    try:
        if enforce_acwr(w, ctx):
            left = {s.date: float(s.distance) for s in w.sessions if s.counts}  # a quality run lost too
            w.blocked_capped = {d: left.get(d, 0.0) for d, _role, m in w.blocked_lost if left.get(d, 0.0) < m - EPS_M}
    finally:
        w.sessions, w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = saved


def _cut_text(cs: CapSport, w: Week, current: Mapping[str, Session]) -> str:
    """What each cut of week w changed (the record, as cut), and for a session an override changed since, what it
    is now: an easy one, a rest day (removed), another date or size."""
    parts = []
    for key in sorted(w.acwr_ops, key=lambda k: (w.acwr_ops[k][3], k)):
        role, was, now, day = w.acwr_ops[key]
        what = f"{cs.names.get(role, role)} {day.isoformat()}"
        text = f"{what} dropped" if now <= 0 else f"{what} {cs.shown(was)} -> {cs.shown(now)} {cs.unit}"
        if now > 0:
            s = current.get(key)
            if s is None:
                text += " (now a rest day)"
            else:
                notes = []
                if s.role != role:
                    notes.append(a_an(cs.names.get(s.role, s.role)))
                if abs(cs.measure(s) - now) >= cs.same_within:
                    notes.append(f"{cs.shown(cs.measure(s))} {cs.unit}")
                if s.date != day:
                    notes.append(f"on {s.date.isoformat()}")
                if notes:
                    text += f" (now {' '.join(notes)})"
        parts.append(text)
    return ", ".join(parts)


def _acwr_cuts(cs: CapSport, weeks: Sequence[Week]) -> List[Dict[str, Any]]:
    """The acwr block's "cuts": per week the cap cut, its size before and after (in the sport's unit) and the first
    day and ratio it was cut for."""
    out = []
    for w in weeks:
        if not w.acwr_ops or w.acwr_first is None:
            continue
        taken = math.fsum(op[1] - op[2] for op in w.acwr_ops.values())
        out.append(
            {
                "week": w.number,
                f"from_{cs.unit}": cs.shown(w.acwr_from[0]),
                f"to_{cs.unit}": cs.shown(w.acwr_from[0] - taken),
                "date": w.acwr_first[0].isoformat(),
                "ratio": round(w.acwr_first[1], 2),
            }
        )
    return out


def acwr_held(
    weeks: Sequence[Week], ctx: Context, cs: Optional[CapSport] = None
) -> Tuple[List[Tuple[dt.date, float, Week]], List[str]]:
    """([(day, ratio, owner)] of the days the cap acts on that stay above the limit with no cut left (held),
    [problems]: such days that still have a cut). Nothing while the ratio is not enforced. Every sport's planner
    (cs: its part of the cap; the runs' by default)."""
    model = ctx.load
    if model is None or not model.enforced:
        return [], []
    cs = cs or run_cap(ctx)
    limit = float(ctx.rules["acwr"]["max"])
    held, bad = [], []
    for d, r, owner in acwr_cap_days(weeks, ctx):
        if r <= limit + 1e-9:
            continue
        if cap_cuts(cs, owner, ctx, d, not cs.built()):
            bad.append(f"{d.isoformat()}: ratio {round(r, 2)}")
        else:
            held.append((d, r, owner))
    return held, bad


def has_race(rules: Mapping[str, Any]) -> bool:
    """The plan built under `rules` has a race (False: a fitness plan, whose rules carry "fitness",
    plan_fitness.fitness_rules; a race plan's never do). For the texts: a fitness plan's warnings name no race, B
    race or B window."""
    return "fitness" not in rules


def acwr_unplanned_warning(
    over: Sequence[Tuple[dt.date, float]], acted: Iterable[dt.date], limit: Any, sessions: str, race: bool = True
) -> Optional[Dict[str, Any]]:
    """The warning acwr_unplanned for the days over the limit that the cap does not act on (no planned session
    in the 7 days ending on them: what is not the plan's own sessions takes the ratio there, the recorded load,
    the Garmin calendar's sessions or a B race's modelled load, and no cut of the plan lowers it), or None. Live
    test A17: a swim plan's acwr gave days_over 2 with no held day and no warning, as acwr_floor names only the
    days the cap acts on. 1.2.0 final review V2-1: the text said "the recorded load alone" of future days whose
    load comes from calendar sessions or a B race. race False (a fitness plan): no B race is named."""
    seen = set(acted)
    days = [(d, r) for d, r in over if d not in seen]
    if not days:
        return None
    return {
        "id": "acwr_unplanned",
        "dates": [d.isoformat() for d, _r in days],
        "detail": f"the planned acute:chronic ratio passes {limit} on {len(days)} day(s) with no planned "
        f"{sessions} in the 7 days ending on them: the recorded load"
        + (
            ", the Garmin calendar's sessions or a B race's modelled load take"
            if race
            else " or the Garmin calendar's sessions take"
        )
        + " it there and no cut of the plan lowers it: "
        + ", ".join(f"{d.isoformat()} ({round(r, 2)})" for d, r in days),
    }


def acwr_edited_warning(
    over: Sequence[Tuple[dt.date, float]],
    cap_days: Sequence[Tuple[dt.date, float, Any]],
    limit: Any,
    ctx: Context,
    sessions: str,
) -> Optional[Dict[str, Any]]:
    """The warning acwr_edited for the days over the limit on the plan as it is that the cap acts on and counts
    at or under it (item 12: the cap counts the sessions a reduce-only edit changed or removed as they were
    built, and a session made smaller lowers the chronic load of the days after it), or None. Owner's second live
    test (F2): such days were in days_over but neither held nor warned (without the edits every such day was
    held)."""
    if not (ctx.cap_as or ctx.cap_ghosts):
        return None
    as_cap = {d: r for d, r, _o in cap_days}
    days = [(d, r, as_cap[d]) for d, r in over if d in as_cap and as_cap[d] <= float(limit) + 1e-9]
    if not days:
        return None
    return {
        "id": "acwr_edited",
        "dates": [d.isoformat() for d, _r, _c in days],
        "detail": f"the planned acute:chronic ratio passes {limit} on {len(days)} day(s) only after your edits "
        f"that ease or rest {sessions}s: the cap counts those {sessions}s as they were built (a "
        f"smaller {sessions} lowers the chronic load of the days after it, so the ratio rises), and "
        f"there each day is at or under {limit}, so nothing is cut for it: "
        + ", ".join(f"{d.isoformat()} ({round(r, 2)}; {round(c, 2)} as built)" for d, r, c in days),
    }


def cap_answer(
    cs: CapSport, weeks: Sequence[Week], ctx: Context, floor_detail: Callable[[Week, List[Tuple[dt.date, float]]], str]
) -> Dict[str, Any]:
    """The answer's "acwr" block, for every sport's planner: whether item 12 is enforced and why not, the model's
    numbers, the checks against Garmin, the B races' modelled load, the cuts (in the sport's unit), the highest
    planned ratio (every day after today and before the A race), the highest ratio on the days the cap acts on
    (cap_max) and the days held above it. Adds the acwr_cut (what each cut changed), acwr_unplanned, acwr_edited,
    acwr_floor (its text the sport's floor_detail(week, [(day, ratio)])), acwr_not_enforced, acwr_marginal and
    acwr_high warnings."""
    model = ctx.load
    a = ctx.rules["acwr"]
    rules_echo = {k: a[k] for k in sorted(a)}
    if model is None:  # pragma: no cover - every planner builds one
        return {"enforced": False, "rules": rules_echo}
    loads = day_loads(weeks, ctx)
    top: Optional[Tuple[float, dt.date]] = None
    over: List[dt.date] = []
    over_r: List[Tuple[dt.date, float]] = []
    for w in weeks:
        for d in _report_days(w, ctx):
            r = acwr_on(d, loads, ctx.rules)
            if r is None:
                continue
            if top is None or r > top[0] + 1e-12:
                top = (r, d)
            if r > float(a["max"]) + 1e-9:
                over.append(d)
                over_r.append((d, r))
    cuts = _acwr_cuts(cs, weeks)
    model.cuts = cuts
    current = {s.key: s for w in weeks for s in w.sessions if s.sport == cs.sport}
    u = cs.unit
    for w, c in zip((w for w in weeks if w.acwr_ops and w.acwr_first is not None), cuts):
        ctx.warnings.append(
            {
                "id": "acwr_cut",
                "dates": [w.start.isoformat()],
                "detail": f"{cs.noun} cut from {c['from_' + u]} to {c['to_' + u]} {u} "
                f"({_cut_text(cs, w, current)}): the planned acute:chronic ratio reached "
                f"{c['ratio']} on {c['date']} (limit {a['max']})",
            }
        )
    cap_top: Optional[Tuple[float, dt.date]] = None
    held: List[Tuple[dt.date, float, Week]] = []
    if model.enforced:
        cap_days = acwr_cap_days(weeks, ctx)
        for d, r, _o in cap_days:
            if cap_top is None or r > cap_top[0] + 1e-12:
                cap_top = (r, d)
        unplanned = acwr_unplanned_warning(
            over_r, (d for d, _r, _o in cap_days), a["max"], cs.session_noun, has_race(ctx.rules)
        )
        if unplanned is not None:
            ctx.warnings.append(unplanned)
        edited = acwr_edited_warning(over_r, cap_days, a["max"], ctx, cs.session_noun)
        if edited is not None:
            ctx.warnings.append(edited)
        held, _bad = acwr_held(weeks, ctx, cs)
        for w in weeks:
            days = [(d, r) for d, r, owner in held if owner is w]
            if days:
                ctx.warnings.append(
                    {
                        "id": "acwr_floor",
                        "dates": [d.isoformat() for d, _r in days],
                        "detail": floor_detail(w, days)
                        + acwr_calendar_clause(
                            (f for fs in ctx.fixed.values() for f in fs), (d for d, _r in days), int(a["acute_days"])
                        ),
                    }
                )
    else:
        ctx.warnings.append({"id": "acwr_not_enforced", "dates": [], "detail": str(model.reason)})
    gap = model.deciding_gap
    if gap is not None and abs(gap - float(a["track_tolerance"])) <= float(a["marginal_band"]) + 1e-9:
        ctx.warnings.append(
            {
                "id": "acwr_marginal",
                "dates": [],
                "detail": f"the cap is {'enforced' if model.enforced else 'not enforced'} by a small "
                f"margin: the deciding check's gap between the model's and Garmin's ratio is "
                f"{round(gap, 3)} against the {a['track_tolerance']} tolerance (acwr.checks, "
                f"signed_gap: model minus Garmin), so a small change in Garmin's numbers can "
                f"switch the cap {'off' if model.enforced else 'on'} and change the plan",
            }
        )
    if not model.enforced and over:
        ctx.warnings.append(
            {
                "id": "acwr_high",
                "dates": [d.isoformat() for d in over],
                "detail": f"the planned acute:chronic ratio passes {a['max']} on {len(over)} "
                f"days (up to {round(top[0], 2) if top else None}); not enforced",
            }
        )
    return {
        "enforced": model.enforced,
        "reason": model.reason,
        "rules": rules_echo,
        "load_per_min": {k: round(v, 3) for k, v in model.lpm.items()},
        "checks": model.checks,
        "b_races": b_race_loads(ctx.windows, model, ctx.rules),
        "cuts": cuts,
        "planned_max": {"ratio": round(top[0], 2), "date": top[1].isoformat()} if top else None,
        "days_over": len(over),
        "cap_max": {"ratio": round(cap_top[0], 2), "date": cap_top[1].isoformat()} if cap_top else None,
        "held": [{"date": d.isoformat(), "ratio": round(r, 2)} for d, r, _o in held],
    }


def acwr_answer(weeks: Sequence[Week], ctx: Context) -> Dict[str, Any]:
    """The run plan's "acwr" block (cap_answer with the runs' cuts and acwr_floor text)."""
    a = ctx.rules["acwr"]

    def floor_detail(w: Week, days: List[Tuple[dt.date, float]]) -> str:
        # the reason per day, days with the same reason together
        groups: List[Tuple[List[Tuple[dt.date, float]], str]] = []
        for d, r in days:
            why = _held_cause(weeks, ctx, d, w)
            if groups and groups[-1][1] == why:
                groups[-1][0].append((d, r))
            else:
                groups.append(([(d, r)], why))
        text = " | ".join(", ".join(f"{d.isoformat()} ({round(r, 2)})" for d, r in g) + f": {why}" for g, why in groups)
        return (
            f"the planned acute:chronic ratio stays above {a['max']} (up to {round(max(r for _d, r in days), 2)}) "
            f"with nothing of week {w.number} left to cut for it (quality at its fewest reps, easy runs at the "
            f"minimum, a long run not under the last normal week's, one easy run and the week's first run kept, "
            f"80% of the time easy, the week not under {a['min_keep_of_target']} x its target): {text}"
        )

    return cap_answer(run_cap(ctx), weeks, ctx, floor_detail)


def _held_cause(weeks: Sequence[Week], ctx: Context, day: dt.date, owner: Week) -> str:
    """Why one held day stays above the limit, from its 7-day load as the cap counts it: the runs of earlier weeks
    already planned in it (only the owner week is cut for a day), a B race in it, and the owner week's runs in
    it, every one at its floor."""
    names = RUN_NAMES
    lo = day - dt.timedelta(days=int(ctx.rules["acwr"]["acute_days"]) - 1)
    capped = _cap_sessions(weeks, ctx)
    view = [(w, s) for w, s, _c in capped if lo <= s.date <= day and s.date > ctx.snapshot.today]
    total = sum(v for d, v in _loads_of((s for _w, s, _c in capped), ctx).items() if lo <= d <= day)

    def share(load: float) -> str:
        return f"{round(100.0 * load / total)}%" if total > 0 else "part"

    def runs(items: Iterable[Session]) -> str:
        return ", ".join(f"{names.get(s.role, s.role)} {s.date.isoformat()} {km(s.distance)} km" for s in items)

    earlier = sorted((s for w, s in view if s.counts and w.start < owner.start), key=lambda x: x.date)
    races = sorted((s for _w, s in view if s.role == "b_race"), key=lambda x: x.date)
    mine = sorted((s for w, s in view if s.counts and w is owner), key=lambda x: x.date)
    parts = []
    if earlier:
        parts.append(
            f"{share(sum(session_load(s, ctx) for s in earlier))} of its 7-day load is runs already "
            f"planned in an earlier week, not cut for a later day ({runs(earlier)})"
        )
    for s in races:
        parts.append(
            f"{share(session_load(s, ctx))} is the B race on {s.date.isoformat()} (modelled load "
            f"{int(round(session_load(s, ctx)))}), not cut"
        )
    if mine:
        parts.append(f"week {owner.number}'s runs in it have no cut left ({runs(mine)})")
    return "; ".join(parts)


def reenforce_acwr(weeks: Sequence[Week], ctx: Context) -> None:
    """After an override that moves a session: cut the weeks again, in order, where the edit pushed the
    planned ratio up. Only ever cuts."""
    for w in weeks:
        enforce_acwr(w, ctx)


# --- race pacing (rules v2, item 13) --------------------------------------------------------------------------


def race_pacing(
    inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Per-segment paces for the A race on its course, at the goal time (else Garmin's prediction): each
    climb slower by 3% per 1% of its average grade, the rest of the course (flat or rolling) at one pace,
    so the whole course takes the goal time scaled to the course length. None without a course_id."""
    if inputs.course_id is None and snap.course is None:
        return None
    rp = rules["race_pacing"]
    out: Dict[str, Any] = {
        "course_id": inputs.course_id,
        "rules": {k: rp[k] for k in sorted(rp)},
        "segments": [],
        "missing": [],
    }
    course = snap.course
    goal = inputs.goal_time_s or race_prediction(inputs, snap)
    if course is None or course.distance_m <= 0:
        out["missing"].append("course")
        return out
    if not goal:
        out["missing"].append("goal_time")
        return out
    race_m = float(inputs.race_m)
    total_m = float(course.distance_m)
    if abs(total_m - race_m) / race_m > float(rp["course_distance_tolerance"]):
        warnings.append(
            {
                "id": "course_distance_mismatch",
                "dates": [inputs.race_date.isoformat()],
                "detail": f"the course is {km(total_m)} km, the race {km(race_m)} km: paced over the "
                f"course at the goal pace",
            }
        )
    k = float(rp["uphill_slowdown_per_grade_pct"])
    target_s = goal * total_m / race_m
    parts: List[Tuple[float, float, Optional[float], float]] = []  # (from m, to m, grade %, gain m)
    at = 0.0
    for c in sorted(course.climbs, key=lambda x: (x.start_m, x.end_m)):
        lo, hi = max(at, float(c.start_m)), min(total_m, float(c.end_m))
        if hi - lo < 1.0:
            continue
        if lo > at:
            parts.append((at, lo, None, 0.0))
        grade = max(0.0, float(c.gain_m)) / (float(c.end_m) - float(c.start_m)) * 100.0
        parts.append((lo, hi, grade, float(c.gain_m) * (hi - lo) / (float(c.end_m) - float(c.start_m))))
        at = hi
    if at < total_m:
        parts.append((at, total_m, None, 0.0))
    effort = sum((hi - lo) * (1.0 + k * (g or 0.0)) for lo, hi, g, _ in parts)
    flat = effort / target_s  # m/s on the flat
    clock = 0.0
    for lo, hi, g, gain in parts:
        speed = flat / (1.0 + k * (g or 0.0))
        start = int(round(clock))
        clock += (hi - lo) / speed
        # each segment's time is the rounded clock at its end minus at its start: they add up to the finish
        seg: Dict[str, Any] = {
            "from_km": round(lo / 1000.0, 2),
            "to_km": round(hi / 1000.0, 2),
            "kind": "flat" if g is None else "climb",
            "pace": pace_text(speed),
            "time_s": int(round(clock)) - start,
            "at": hms(int(round(clock))),
        }
        if g is not None:
            seg["grade_pct"] = round(g, 1)
            seg["gain_m"] = int(round(gain))
        out["segments"].append(seg)
    out.update(
        {
            "course_km": km(total_m),
            "goal_time": hms(int(goal)),
            "goal_pace": pace_text(race_m / goal),
            "flat_pace": pace_text(flat),
            "finish": hms(int(round(clock))),
        }
    )
    return out


# --- overrides (Engine v1 item 11) ----------------------------------------------------------------------------


def _hard_days(weeks: Sequence[Week], ctx: Context) -> Set[dt.date]:
    out = {s.date for w in weeks for s in w.sessions if s.hard_or_long}
    return out | {d for d in ctx.fixed if ctx.fixed_hard(d)}


def _find(weeks: Sequence[Week], key: str) -> Optional[Tuple[Week, Session]]:
    for w in weeks:
        for s in w.sessions:
            if s.key == key:
                return w, s
    return None


def _on(weeks: Sequence[Week], day: dt.date) -> List[Tuple[Week, Session]]:
    return [(w, s) for w in weeks for s in w.sessions if s.date == day]


def _refuse(o: Override, rule: str, value: Any = None, limit: Any = None) -> Dict[str, Any]:
    return {"edit": o.echo(), "rule": rule, "value": value, "limit": limit}


# 1.2 (live test A13): an edit that names the A race or a B race (its key, or a day holding only the race) is
# refused with this rule, not as an unknown session
RACE_SESSION_RULE = "race_session"
RACE_SESSION_LIMIT = "the A race and the B races cannot be edited"


def race_named(weeks: Sequence[Week], o: Override, by_date: bool = True) -> Optional[Session]:
    """The A race or B race session that edit `o` names by its key (or, by_date, by its day), else None."""
    for w in weeks:
        for s in w.sessions:
            if s.role not in ("race", "b_race"):
                continue
            if (o.key and s.key == o.key) or (by_date and not o.key and o.date is not None and s.date == o.date):
                return s
    return None


def race_refusal(s: Session, o: Override) -> Dict[str, Any]:
    return _refuse(o, RACE_SESSION_RULE, o.key or s.date.isoformat(), RACE_SESSION_LIMIT)


def _day_ok_for(
    s: Session, day: dt.date, w: Week, weeks: Sequence[Week], ctx: Context, ignore: Sequence[Session] = ()
) -> Optional[Tuple[str, Any, Any]]:
    """None when session `s` may move to `day`, else (rule, value, limit)."""
    if not w.start <= day <= w.end:
        return ("move_within_week", day.isoformat(), f"{w.start.isoformat()}..{w.end.isoformat()}")
    if day.weekday() in ctx.inputs.rest_days:
        return ("rest_days", WEEKDAYS[day.weekday()], "no run on a rest day")
    if day in ctx.inputs.blocked_dates:
        return ("blocked_dates", day.isoformat(), "no run on a blocked date")
    if day <= ctx.snapshot.today:
        return ("past_day", day.isoformat(), ctx.snapshot.today.isoformat())
    if day > ctx.inputs.race_date:  # rule 2: the race week has no run after the race
        return ("after_race", day.isoformat(), ctx.inputs.race_date.isoformat())
    if ctx.event_hard(day) and (day == ctx.inputs.race_date or ctx.b_race_on(day)):
        return ("race_day", day.isoformat(), "no other run on a race day")
    if ctx.fixed_run(day):
        # a plan of several sports hands its own brick runs to the run planner as fixed sessions (own=True):
        # they are the plan's, not the calendar's (owner's second live test)
        if all(f.own for f in ctx.fixed.get(day, ()) if f.sport == "run"):
            return (
                "one_run_per_day",
                day.isoformat(),
                "the plan already has a run that day (the brick run after the long ride)",
            )
        return ("one_run_per_day", day.isoformat(), "a run is already on the calendar")
    if any(o is not s and o not in ignore and o.is_run for _, o in _on(weeks, day)):
        return ("one_run_per_day", day.isoformat(), "the plan already has a run that day")
    mini_cap = float(ctx.rules["b_race"]["mini_taper_max_km"]) * 1000.0
    if day in _mini_days(ctx) and s.distance > mini_cap + EPS_M:  # rule 7: B race week runs
        return ("b_window", km(s.distance), km(mini_cap))
    if s.hard_or_long:
        if ctx.window_factor(day) is not None:
            return ("b_window", day.isoformat(), "only easy runs and strides around a B race")
        limit = late_long_limit(ctx, day, weeks, skip=s) if s.role == "long" else None
        if limit is not None and s.distance > limit + EPS_M:
            return ("peak_long_timing", km(s.distance), km(limit))
        if s.role == "long":  # rule 7: the long runs before and after a B race
            b_limit, soon = b_long_limit(ctx, day, weeks, skip=s)
            if soon is not None:
                return (
                    "b_window",
                    day.isoformat(),
                    f"no long run within {ctx.rules['b_race']['long_after_min_days'][soon.kind]} days after the B race",
                )
            if b_limit is not None and s.distance > b_limit + EPS_M:
                return ("b_window", km(s.distance), km(b_limit))
        hard = _hard_days(weeks, ctx) - {s.date} - {x.date for x in ignore if x.hard_or_long}
        if not _adjacent_ok(day, hard):
            return ("no_adjacent_hard", day.isoformat(), "no two hard-or-long days in a row")
    return None


def checkpoint(weeks: List[Week], ctx: Context) -> Callable[[], None]:
    """What one override edit may change (each week's sessions and planned-ratio fields, the cap's basis, the
    warnings), saved now; the function returned puts it back. The run and the sport override loops share it
    (1.4.1 review R14): a new Week field an edit can change is added here once."""
    saved = [copy.deepcopy(w.sessions) for w in weeks]
    saved_from = [(w.acwr_from, w.acwr_held, copy.deepcopy(w.acwr_ops), w.acwr_first) for w in weeks]
    saved_cap = (dict(ctx.cap_as), dict(ctx.cap_ghosts))
    saved_warnings = len(ctx.warnings)

    def restore() -> None:
        for w, sessions, was_w in zip(weeks, saved, saved_from):
            w.sessions = sessions
            w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = was_w
        ctx.cap_as, ctx.cap_ghosts = saved_cap
        del ctx.warnings[saved_warnings:]

    return restore


def apply_overrides(
    weeks: List[Week], ctx: Context, relaxed: bool = True
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The coach critic's overrides, one at a time and in order. Each is checked by its own rule first; then
    every invariant runs, and an edit that adds a problem the plan did not have before it (any rule, any week:
    a rule some other week already breaks never hides a new break of it; on a rebuilt plan the problems only
    the days up to today cause are not the edit's) is undone and refused with that rule.
    ([applied edits], [{edit, rule, value, limit}]). relaxed: the warning override_relaxed on the final plan
    (False: the caller warns, plan_multi after all its sports' edits)."""
    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    base = (
        relaxed_set(weeks, ctx)
        if relaxed and any(o.kind in REDUCE_ONLY_OVERRIDES for o in ctx.inputs.overrides)
        else None
    )
    reduced: List[Tuple[Override, Optional[dt.date], Set[Tuple[str, str]]]] = []
    running = set(base) if base is not None else set()  # the relaxed problems after the edits so far
    for o in ctx.inputs.overrides:
        restore = checkpoint(weeks, ctx)
        before = _open_problems(weeks, ctx)
        reduce_only = o.kind in REDUCE_ONLY_OVERRIDES
        was = {s.key: (w, s) for w in weeks for s in w.sessions}
        ok, no = _apply_one(weeks, ctx, o)
        if ok and o.kind in REDUCE_ONLY_OVERRIDES:
            # item 12: the cap keeps counting what this edit changed or removed as it was, so easing a run never
            # makes the cap cut another one (a smaller session lowers the chronic load of the days after it)
            now = {s.key: s for w in weeks for s in w.sessions}
            for key, (w, s) in was.items():
                if key not in now:
                    old = ctx.cap_as.pop(key, s)
                    ctx.cap_ghosts[key] = (w, dataclasses.replace(old, date=s.date))
                elif now[key] is not s:
                    ctx.cap_as.setdefault(key, s)
        elif ok:
            reenforce_acwr(weeks, ctx)  # a moved session can raise a later day's planned ratio
        if ok:
            after = sorted(_open_problems(weeks, ctx) - before)
            if after:
                restore()
                rule = after[0][0]
                refused.append(_refuse(o, rule, "; ".join([p for r, p in after if r == rule][:5]), "the plan's rules"))
                continue
            if base is not None:
                # owner's second live test (N3): what this edit added, so override_relaxed names its own
                cur = relaxed_set(weeks, ctx)
                if reduce_only:
                    reduced.append((o, edit_day(o, was), cur - running))
                running = cur
            elif reduce_only:
                reduced.append((o, edit_day(o, was), set()))
            ctx.applied_overrides.append(o)
        applied += ok
        refused += no
    if base is not None and reduced:
        ctx.warnings.extend(
            relaxed_warnings(reduced, weeks, base, relaxed_set(weeks, ctx), float(ctx.rules["easy_share_min"]))
        )
    if applied:
        # re-review of the owner's second live test: a week whose long run an edit removed no longer says where
        # that long run moved (long_moved stayed after a rest on the day it had moved to)
        bare = {w.start.isoformat() for w in weeks if not any(s.role == "long" for s in w.sessions)}
        ctx.warnings[:] = [
            x for x in ctx.warnings if not (x["id"] == "long_moved" and x["dates"][:1] and x["dates"][0] in bare)
        ]
    return applied, refused


def _open_problems(weeks: List[Week], ctx: Context) -> Set[Tuple[str, str]]:
    """(rule, problem) of every failing invariant of the plan as it stands; a rebuilt plan's: the ones
    merged_invariants fails it for (not the days up to today's own)."""
    chk = {"_check": {"weeks": weeks, "ctx": ctx}}
    if ctx.rebuilt:
        return {(i["id"], p) for i, new, _old in _classified(chk, ctx.rules) for p in new}
    return {
        (i["id"], p)
        for i in _invariant_problems(chk, ctx.rules)
        if not i["ok"]
        for p in (i.get("problems") or [i["detail"]])
    }


# Rules a reduce-only override never breaks (the invariants count what it changed as it was, _as_built_week):
# what it does to them on the plan as it is becomes the warning override_relaxed on the edited week.
RELAXED_BY_REDUCING = ("long_cap", "long_step", "easy_share")


def _relaxed_problems(weeks: Sequence[Week], ctx: Context) -> Dict[str, Set[str]]:
    """{rule: problems} of RELAXED_BY_REDUCING on the plan exactly as it is (no session counted as built)."""
    inv = check_invariants({"_check": {"weeks": weeks, "ctx": ctx}}, ctx.rules, as_built=False)
    return {
        i["id"]: set(filter(None, i["detail"].split("; ")))
        for i in inv
        if i["id"] in RELAXED_BY_REDUCING and not i["ok"]
    }


def over_text(value: float, limit: float, unit: str, digits: int = 0) -> str:
    """ "value unit > limit unit" for an invariant's problem, with one or two more digits while the two would read
    the same (live test B13: "385 min > 385 min")."""
    d = digits
    while d < digits + 2 and round(value, d) == round(limit, d):
        d += 1

    def text(x: float) -> str:
        return f"{x:.{d}f}" if d else str(int(round(x)))

    return f"{text(value)} {unit} > {text(limit)} {unit}"


def relaxed_set(weeks: Sequence[Week], ctx: Context) -> Set[Tuple[str, str]]:
    """(rule, problem) of RELAXED_BY_REDUCING on the plan exactly as it is."""
    return {(rule, p) for rule, problems in _relaxed_problems(weeks, ctx).items() for p in problems}


def edit_day(o: Override, was: Mapping[str, Tuple[Week, Session]]) -> Optional[dt.date]:
    """The day (or week's Monday) edit `o` names: its week_start or date, else the day of the session its key
    named before the edit (`was`)."""
    day = o.week_start or o.date
    if day is None and o.key:
        found = was.get(o.key)
        day = found[1].date if found is not None else None
    return day


# 1.2 (live test A12, B13): each rule override_relaxed names, in plain words; {pct}: the sport's easy share
RELAXED_LABELS = {
    "long_cap": "the long session over its cap",
    "long_step": "the long session's step from the last one",
    "easy_share": "under {pct}% of the week easy",
    "growth_cap": "the week's growth over its cap",
    "no_makeup": "the week after a reduced one over its cap",
    "deload_depth": "the deload week over its share",
    "a_taper": "the taper or race week over its share",
    "peak_ceiling": "over the peak week's ceiling",
    "peak_long_timing": "a long session too close to the race",
    "deload_cadence": "too many normal weeks in a row",
    "acwr_cap": "the acute:chronic ratio over its limit",
    "b_windows": "over the B race week's share",
}
_PROBLEM_WEEK = re.compile(r"week (\d+):")
_PROBLEM_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})")
_PROBLEM_WHERE = re.compile(r"^(week \d+|\d{4}-\d{2}-\d{2}):")


def _same_problem(rule: str, p: str) -> Tuple[str, str, str]:
    """(rule, where, what) of an invariant's problem with its numbers left out: the same break of the same week
    or day whatever its value and limit, so a later edit that changed its numbers did not add it."""
    m = _PROBLEM_WHERE.match(p)
    where = m.group(1) if m else ""
    return rule, where, re.sub(r"[0-9.]+", "#", p[m.end() :] if m else p)


def relaxed_warnings(
    reduced: Sequence[Tuple[Any, ...]],
    weeks: Sequence[Week],
    before: Set[Tuple[str, str]],
    now: Set[Tuple[str, str]],
    easy_share_min: float,
) -> List[Dict[str, Any]]:
    """The warnings override_relaxed of the reduce-only edits that applied (each with its day, edit_day), from the
    plan as it is once every edit applied (`now`; `before`: before the first edit): one per edited week, naming
    the problems the edits added in the weeks they touch, the edited week up to the next normal week and the next
    normal week with a long session (the weekly growth and the long session's step count from the edited week
    there). A problem of a later week only follows
    from the chain counted from the reduced week as it is, which the plan does not do (it counts the session as
    built), so it is not named. Live test A12: the warning was computed after each edit, so a later edit could
    make it untrue ("no easy run" in a week a later edit had given one); B13: weeks the edit does not touch.
    Each entry of `reduced` is (edit, its day) or (edit, its day, the problems applying it added, in order): a
    problem goes to the first edit that added it (the same break of the same week, _same_problem) whose weeks
    reach it (owner's second live test N3: it went to the
    latest edited week whose weeks reached it, so a rest took the long step a week cap made the week before, and an
    easy edit that changed no minutes the growth a rest made two weeks before); one an edit added beyond its weeks
    is not named (the chain above); one no edit added alone goes to the latest edited week that reaches it."""
    new = sorted(now - before)
    if not new:
        return []
    numbers = {w.number: n for n, w in enumerate(weeks)}

    def index_of(day: Optional[dt.date]) -> Optional[int]:
        return next((n for n, w in enumerate(weeks) if day is not None and w.start <= day <= w.end), None)

    edited: Dict[int, List[Override]] = {}
    added: List[Tuple[int, Set[Tuple[str, str]]]] = []  # (edited week, what the edit added), in edit order
    for entry in reduced:
        o, day = entry[0], entry[1]
        n = index_of(day)
        if n is not None:
            edited.setdefault(n, []).append(o)
            if len(entry) > 2:
                added.append((n, set(entry[2])))
    if not edited:
        return []

    def nxt(t: int, need_long: bool) -> int:
        return next(
            (
                n
                for n in range(t + 1, len(weeks))
                if weeks[n].kind == "normal" and (not need_long or any(s.role == "long" for s in weeks[n].sessions))
            ),
            t,
        )

    # the next normal week (growth) and the next normal week with a long session (its step: after a gap too)
    span = {t: max(nxt(t, False), nxt(t, True)) for t in edited}
    found: Dict[int, List[str]] = {}
    pct = int(round(100 * easy_share_min))
    for rule, p in new:
        m = _PROBLEM_WEEK.match(p)
        if m:
            j = numbers.get(int(m.group(1)))
        else:
            d = _PROBLEM_DAY.match(p)
            j = index_of(dt.date.fromisoformat(d.group(1))) if d else max(edited)
        causes = [t for t, adds in added if _same_problem(rule, p) in {_same_problem(*x) for x in adds}]
        if causes:
            owner = next((t for t in causes if j is not None and t <= j <= span[t]), None)
        else:
            owner = max((t for t in edited if j is not None and t <= j <= span[t]), default=None)
        if owner is not None:
            plain = (
                ""
                if rule == "easy_share" and "% easy" not in p
                else f" ({RELAXED_LABELS.get(rule, rule).format(pct=pct)})"
            )  # "no easy run" says it already
            found.setdefault(owner, []).append(f"{rule}: {p}{plain}")
    out = []
    for t in sorted(found):
        kinds = ", ".join(dict.fromkeys(o.kind for o in edited[t]))
        out.append(
            {
                "id": "override_relaxed",
                "dates": [weeks[t].start.isoformat(), weeks[t].end.isoformat()],
                "detail": f"{kinds} below the plan's rules, as the plan now is (the weeks after count the "
                f"sessions as built): " + "; ".join(found[t][:5]),
            }
        )
    return out


def _history_refusal(o: Override, weeks: Sequence[Week], ctx: Context) -> Optional[Dict[str, Any]]:
    """A rebuilt plan's days up to today are history: an edit of one of their sessions (or of a week that
    ended by today) is refused (past_day)."""
    hit: List[Session] = []
    if o.key:
        found = _find(weeks, o.key)
        hit += [found[1]] if found is not None else []
    for day in (o.date, o.date_b):
        if day is not None and o.kind != "move":
            hit += [s for _w, s in _on(weeks, day)]
    if o.kind in ("cap_week_km", "long_run_day") and o.week_start is not None:
        hit += [s for w in weeks if w.start == o.week_start and w.history for s in w.sessions]
        if o.kind == "long_run_day":
            hit += [s for w in weeks if w.start == o.week_start for s in w.sessions if s.role == "long"]
    past = next((s for s in hit if s.history), None)
    if past is None:
        return None
    return _refuse(o, "past_day", past.date.isoformat(), ctx.snapshot.today.isoformat())


def _apply_one(weeks: List[Week], ctx: Context, edit: Override) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    paces, r = ctx.paces, ctx.rules
    past = _history_refusal(edit, weeks, ctx)
    if past is not None:
        return applied, [past]
    if edit.sport not in (None, "run") or edit.minutes is not None or edit.m is not None:  # v4 (step E)
        return applied, [
            _refuse(
                edit,
                "not_for_sport",
                edit.sport or ("bike" if edit.minutes is not None else "swim"),
                "run (this plan's sport; km)",
            )
        ]
    for o in (edit,):
        if o.kind == "cap_long":
            found = _run_on(weeks, o.date) if o.date is not None else (_find(weeks, o.key) if o.key else None)
            race = race_named(weeks, o) if found is None or found[1].role in ("race", "b_race") else None
            if race is not None:
                refused.append(race_refusal(race, o))
                continue
            if found is None or found[1].role in ("race", "b_race"):
                refused.append(
                    _refuse(
                        o,
                        "unknown_session",
                        o.date.isoformat() if o.date else (o.key or None),
                        "a day with a long run (or its key) of this plan",
                    )
                )
                continue
            w, s = found
            why_long = _cap_long_refusal(o, s)
            if why_long:
                refused.append(_refuse(o, *why_long))
                continue
            assert o.km is not None
            # this long run only: the week's other sessions keep their km (no cut, no make-up)
            w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, "long", _floor_m(o.km * 1000.0), paces, r)
            applied.append(o.echo())
        elif o.kind in ("move", "easy", "cap_km"):
            found = _find(weeks, o.key) if o.key or o.kind == "move" else _run_on(weeks, o.date)
            race = (
                race_named(weeks, o, by_date=o.kind != "move")
                if found is None or found[1].role in ("race", "b_race")
                else None
            )
            if race is not None:
                refused.append(race_refusal(race, o))
                continue
            if found is None or found[1].role in ("race", "b_race"):
                refused.append(
                    _refuse(
                        o,
                        "unknown_session",
                        o.key or (o.date.isoformat() if o.date else None),
                        "a session key (or a day with a run) of this plan",
                    )
                )
                continue
            w, s = found
            if o.kind == "move":
                if o.date is None:
                    refused.append(_refuse(o, "date_required"))
                    continue
                why = _day_ok_for(s, o.date, w, weeks, ctx)
                if why:
                    refused.append(_refuse(o, *why))
                    continue
                s.date = o.date
            elif o.kind == "cap_km":
                why_cap = _cap_km_refusal(o, s)
                if why_cap:
                    refused.append(_refuse(o, *why_cap))
                    continue
                assert o.km is not None
                w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, s.role, _floor_m(o.km * 1000.0), paces, r)
            else:
                if s.role in ("easy",):
                    refused.append(_refuse(o, "already_easy", s.key))
                    continue
                cap = Meters(float(r["easy_max_km"]) * 1000.0)
                mid = paces.mid("easy")
                if mid is not None:
                    cap = Meters(min(cap, mid * float(r["easy_max_min"]) * 60.0))
                new = make_session(s.key, s.date, "easy", _floor_m(min(s.distance, cap)), paces, r)
                w.sessions[w.sessions.index(s)] = new
            applied.append(o.echo())
        elif o.kind == "swap":
            if o.date is None or o.date_b is None or o.date == o.date_b:
                refused.append(_refuse(o, "two_dates_required"))
                continue
            a = [(w, s) for w, s in _on(weeks, o.date) if s.role not in ("race", "b_race")]
            b = [(w, s) for w, s in _on(weeks, o.date_b) if s.role not in ("race", "b_race")]
            if not a and not b:
                refused.append(_refuse(o, "nothing_to_swap"))
                continue
            moving = [s for _, s in a + b]
            problem = None
            for wk, s in a:
                problem = problem or _day_ok_for(s, o.date_b, wk, weeks, ctx, ignore=moving)
            for wk, s in b:
                problem = problem or _day_ok_for(s, o.date, wk, weeks, ctx, ignore=moving)
            if problem is None:
                # adjacency once both moved: only a pair the swap creates (owner's Claude-app test, 3b: every pair
                # of the week was counted, so a swap of two easy runs failed for the hard days already beside each
                # other). A plan of several sports (ctx.layout) leaves it to the plan-wide no_adjacent_hard, with
                # D5's groups and the long pair: this planner's calendar holds the other sports' sessions with no
                # groups (a swap of two easy runs between a long swim and a quality swim was refused, while the
                # same swap of the swims alone was applied)
                pairs_before = set(_adjacent_hard_pairs(weeks, ctx))
                for _, s in a:
                    s.date = o.date_b
                for _, s in b:
                    s.date = o.date
                if ctx.layout is None and set(_adjacent_hard_pairs(weeks, ctx)) - pairs_before:
                    for _, s in a:
                        s.date = o.date
                    for _, s in b:
                        s.date = o.date_b
                    problem = (
                        "no_adjacent_hard",
                        f"{o.date.isoformat()},{o.date_b.isoformat()}",
                        "no two hard-or-long days in a row",
                    )
            if problem:
                refused.append(_refuse(o, *problem))
                continue
            applied.append(o.echo())
        elif o.kind == "rest":
            if o.date is None:
                refused.append(_refuse(o, "date_required"))
                continue
            if any(s.role in ("race", "b_race") for _w, s in _on(weeks, o.date)):
                refused.append(_refuse(o, "race_day", o.date.isoformat()))
                continue
            here = [(w, s) for w, s in _on(weeks, o.date) if s.role not in ("race", "b_race")]
            if not here:
                refused.append(_refuse(o, "no_run_that_day", o.date.isoformat()))
                continue
            for w, s in here:
                w.sessions.remove(s)
            applied.append(o.echo())
        elif o.kind == "cap_week_km":
            w2 = next((w for w in weeks if o.week_start is not None and w.start == o.week_start), None)
            if w2 is None or o.km is None:
                refused.append(
                    _refuse(
                        o, "unknown_week", o.week_start.isoformat() if o.week_start else None, "a Monday of this plan"
                    )
                )
                continue
            planned = km(sum(s.distance for s in w2.sessions if s.counts))
            if o.km > planned:
                refused.append(_refuse(o, "raises_load", o.km, planned))
                continue
            _cap_week(w2, Meters(o.km * 1000.0), ctx)
            applied.append(o.echo())
        else:  # long_run_day
            w3 = next((w for w in weeks if o.week_start is not None and w.start == o.week_start), None)
            if w3 is None or o.weekday is None:
                refused.append(
                    _refuse(
                        o, "unknown_week", o.week_start.isoformat() if o.week_start else None, "a Monday of this plan"
                    )
                )
                continue
            long_s = next((s for s in w3.sessions if s.role == "long"), None)
            if long_s is None:
                refused.append(_refuse(o, "no_long_run", o.week_start.isoformat() if o.week_start else None))
                continue
            day = w3.start + dt.timedelta(days=o.weekday)
            others = [s for _, s in _on(weeks, day) if s is not long_s and s.role in ("easy", "strides")]
            why = _day_ok_for(long_s, day, w3, weeks, ctx, ignore=others)
            if why:
                refused.append(_refuse(o, *why))
                continue
            for s in others:  # the easy run that day changes place with the long run
                s.date = long_s.date
            long_s.date = day
            applied.append(o.echo())
    for w in weeks:
        w.sessions.sort(key=lambda s: (s.date, s.key))
    return applied, refused


def _run_on(weeks: Sequence[Week], day: Optional[dt.date]) -> Optional[Tuple[Week, Session]]:
    """The plan's run on `day` (an override that names a day instead of a key), or None."""
    if day is None:
        return None
    return next(((w, s) for w, s in _on(weeks, day) if s.is_run and s.role not in ("race", "b_race")), None)


def _cap_km_refusal(o: Override, s: Session) -> Optional[Tuple[str, Any, Any]]:
    """None when cap_km may shorten session `s` to o.km, else (rule, value, limit): only easy, strides and long
    runs, never longer than planned, never under the easy minimum (a rest override drops a run)."""
    if o.km is None:
        return ("km_required", None, None)
    if s.role not in ("easy", "strides", "long"):
        return ("cap_km_role", s.role, "easy, strides or long")
    if o.km * 1000.0 > s.distance + EPS_M:
        return ("raises_load", o.km, km(s.distance))
    if o.km < float(RULES["easy_min_km"]):
        return ("easy_min_km", o.km, float(RULES["easy_min_km"]))
    return None


def _cap_long_refusal(o: Override, s: Session) -> Optional[Tuple[str, Any, Any]]:
    """None when cap_long may shorten session `s` to o.km, else (rule, value, limit): a long run only, never
    longer than planned, never under the easy minimum (the shortest run the engine plans)."""
    if o.km is None:
        return ("km_required", None, None)
    if s.role != "long":
        return ("not_long_run", s.role, "long")
    if o.km * 1000.0 > s.distance + EPS_M:
        return ("raises_load", o.km, km(s.distance))
    if o.km < float(RULES["easy_min_km"]):
        return ("easy_min_km", o.km, float(RULES["easy_min_km"]))
    return None


def _cap_week(w: Week, limit: Meters, ctx: Context, frozen: Sequence[Session] = (), keep_long: bool = False) -> None:
    """Cut the week to `limit` metres: easy runs first (shortest dropped below the easy minimum), then the long
    run (not below the longest run of 8 weeks... unless needed), then the quality sessions from the last. The
    `frozen` sessions (a rebuilt week's days up to today) count but are never cut. keep_long (a small week as
    built, fill_week): when cutting would drop the long run whole while a quality session is left, the last
    quality session goes first (warning quality_too_small): a lone quality session, with no long or easy run
    beside it, is all hard time and rule 4 drops it next, which left the week empty and the weeks after it
    growing from 0. The cap_week_km override and plan_review's cap keep the plain order, which plan_review's
    own cap of a stored week follows."""
    paces, r = ctx.paces, ctx.rules
    keep = {id(s) for s in frozen} | {id(s) for s in w.sessions if s.history}

    def total() -> float:
        return sum(s.distance for s in w.sessions if s.counts)

    easy_min = float(r["easy_min_km"]) * 1000.0
    while total() > limit + EPS_M:
        excess = total() - limit
        easies = [s for s in w.sessions if s.role in ("easy", "strides") and id(s) not in keep]
        if easies:
            s = max(easies, key=lambda x: (x.distance, x.key))
            new_d = _floor_m(s.distance - excess)
            if new_d < easy_min:
                w.sessions.remove(s)
            else:
                w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, s.role, new_d, paces, r)
            continue
        long_s = next((s for s in w.sessions if s.role == "long" and id(s) not in keep), None)
        if long_s is not None:
            new_d = _floor_m(long_s.distance - excess)
            qual = [s for s in w.sessions if s.role in QUALITY_ROLES and id(s) not in keep]
            if new_d < easy_min and keep_long and qual:
                w.sessions.remove(qual[-1])
                ctx.warnings.append(
                    {
                        "id": "quality_too_small",
                        "dates": [qual[-1].date.isoformat()],
                        "detail": "the week is too small for this quality session beside the long run",
                    }
                )
                continue
            if new_d < easy_min:
                w.sessions.remove(long_s)
            else:
                w.sessions[w.sessions.index(long_s)] = make_session(long_s.key, long_s.date, "long", new_d, paces, r)
            continue
        qual = [s for s in w.sessions if s.role in QUALITY_ROLES and id(s) not in keep]
        if not qual:
            return
        w.sessions.remove(qual[-1])


# --- invariants (Engine v1 item 9) ----------------------------------------------------------------------------


def _adjacent_hard_pairs(weeks: Sequence[Week], ctx: Context) -> List[Tuple[dt.date, dt.date]]:
    planned = {s.date for w in weeks for s in w.sessions if s.hard_or_long and s.role not in ("race", "b_race")}
    hard = _hard_days(weeks, ctx) | {ctx.inputs.race_date} | {w.race.date for w in ctx.windows}
    out = []
    for d in sorted(hard):
        nxt = d + dt.timedelta(days=1)
        if nxt in hard and (d in planned or nxt in planned):
            out.append((d, nxt))
    return out


def _as_built_week(w: Week, ctx: Context) -> Week:
    """Week `w` as rules 3 and 4 count it after reduce-only overrides (easy, cap_km, cap_long, rest,
    cap_week_km): a session such an override changed counts as it was before it, and a run it removed counts
    too, as the ratio cap counts them (_cap_sessions). So a long run reduced or removed by an override never
    becomes the step reference, and such an override never breaks the step, the long-run cap or 80% easy (it
    warns override_relaxed instead, apply_overrides)."""
    if not ctx.cap_as and not ctx.cap_ghosts:
        return w
    sessions = [dataclasses.replace(ctx.cap_as[s.key], date=s.date) if s.key in ctx.cap_as else s for s in w.sessions]
    sessions += [g for gw, g in ctx.cap_ghosts.values() if gw.start == w.start]
    sessions.sort(key=lambda s: (s.date, s.key))
    return dataclasses.replace(w, sessions=sessions)


def check_invariants(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES, *, as_built: bool = True
) -> List[Dict[str, Any]]:
    """Every rule checked on a finished plan dict (build_plan's answer): [{id, ok, detail}] in a fixed order.
    The plan carries what the checks need ("_check" is internal and never part of the answer). as_built: the
    long-run step and cap and 80% easy count the sessions reduce-only overrides changed or removed as they were
    (_as_built_week); False checks the plan exactly as it is (apply_overrides' warnings)."""
    return [
        {k: v for k, v in i.items() if k != "problems"} for i in _invariant_problems(plan, rules, as_built=as_built)
    ]


def _invariant_problems(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES, *, as_built: bool = True
) -> List[Dict[str, Any]]:
    """check_invariants with every problem of each rule ("problems"; the detail shows the first five)."""
    chk = plan["_check"]
    if chk.get("invariants") is not None:  # v4: a plan of another sport checks its own rules (plan_multi)
        own: List[Dict[str, Any]] = chk["invariants"](plan, rules, as_built)
        return own
    weeks: List[Week] = chk["weeks"]
    ctx: Context = chk["ctx"]
    rules = rules_for(rules, ctx.inputs)
    paces = ctx.paces
    out: List[Dict[str, Any]] = []

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    def planned(w: Week) -> float:
        return sum(s.distance for s in w.sessions if s.counts)

    growth = 1 + float(rules["growth_max"])
    ceiling, _biggest = plan_ceiling(ctx, rules)
    step = float(rules["long_step_m"])
    days_late = int(rules["late_long_days"])
    t_cap = long_time_cap(paces, rules, ctx.inputs.easy_band_slowdown)
    # Recomputed here, not taken from the engine's own bookkeeping: the km the weeks grow from (min of the
    # target and what was placed plus the blocked days' share), and the long run the 2 km step counts from.
    last_normal = float(ctx.km0)
    peak = 0.0
    run_long = float(long_step_start(ctx))
    easy_min_m = float(rules["easy_min_km"]) * 1000.0
    gap = False  # rule 3: a gap week since the last normal week's long run (long_gap): the next one, no step
    peak_long = 0.0
    probs: Dict[str, List[str]] = {
        k: []
        for k in (
            "growth_cap",
            "deload_depth",
            "no_makeup",
            "b_windows",
            "a_taper",
            "long_cap",
            "long_step",
            "easy_share",
            "peak_ceiling",
        )
    }
    prev_reduced = False
    # the last normal week as placed (an ACWR cut and rule 7's cut not counted, as rule 2 counts it) and its
    # 100 m rounding allowance; None when its calendar items, closed days or overrides make it no measure
    prev_got: Optional[Tuple[float, float]] = None
    long_wd = long_run_weekday(ctx.inputs)
    early_normal = early_long = early_clean = 0  # normal weeks 21+ days out: all, with a long run, clean
    for w_now in weeks:
        if w_now.kind == "week0":
            continue
        p = planned(w_now)
        # rules 3 and 4 below on the week as built (reduce-only overrides counted as they were), the rest on it now
        w = _as_built_week(w_now, ctx) if as_built else w_now
        long_s = [s for s in w.sessions if s.role == "long"]
        lmax = max((s.distance for s in long_s), default=0.0)
        step_ref = run_long
        w_step = 0.0 if gap else step
        if max(p, float(w.target)) > ceiling + EPS_M:
            probs["peak_ceiling"].append(f"week {w.number}: {km(max(p, float(w.target)))} km > {km(ceiling)} km")
        if not w.history:
            # the weekly km never collapse (rule 2) and no long run is under the easy minimum (rule 3)
            if w.kind == "normal" and w.number > 1 and float(w.target) <= 0 and ctx.km0 > 0:
                probs["growth_cap"].append(f"week {w.number}: a 0 km target (the weekly km collapsed)")
            for s in long_s:
                if s.distance < easy_min_m - EPS_M:
                    probs["long_cap"].append(
                        f"week {w.number}: long {km(s.distance)} km under the easy minimum {km(easy_min_m)} km"
                    )
        if w.kind == "normal":
            if p > last_normal * growth + EPS_M:
                probs["no_makeup" if prev_reduced else "growth_cap"].append(
                    f"week {w.number}: {km(p)} km > {km(last_normal * growth)} km"
                )
            limit = (
                min(
                    [long_room(ctx, w.target), step_ref + w_step, max_long_m(ctx)]
                    + ([float(t_cap)] if t_cap is not None else [])
                )
                + EPS_M
            )
            if lmax > limit:
                probs["long_cap"].append(
                    f"week {w.number}: long {km(lmax)} km > {km(limit)} km"
                    + (" (the first normal week after a gap: no step)" if gap else "")
                )
            if lmax > step_ref + w_step + EPS_M:
                probs["long_step"].append(
                    f"week {w.number}: long {km(lmax)} km > {km(step_ref)} km"
                    + (" (the first normal week after a gap: no step)" if gap else " + 2 km")
                )
            # the engine's base may only be lower than the target it could have had; before any override it
            # is at most what was placed plus the blocked days' share
            target = min(last_normal * growth, float(ceiling))
            # (what rule 7 took off a long run around a B race is no shortfall either)
            got = w.acwr_from if w.acwr_from[0] > p else (p, sum(1 for s in w_now.sessions if s.counts))
            allowed = (
                week_base(float(w.target), got[0] + w.b_cut + w.q_credit + w.review_cut, got[1], None) - w.review_cut
            )
            if w.review_cut <= 0:
                allowed = max(allowed, min(float(w.target), base_floor(ctx)))
            if (
                not ctx.inputs.overrides
                and not calendar_week(w, ctx)
                and not closed_days(w, ctx)
                and not w.history
                and w.base > allowed + EPS_M
            ):
                probs["growth_cap"].append(f"week {w.number}: grows from {km(w.base)} km, placed {km(p)} km")
            last_normal = min(target, float(w.base))
            peak = max(peak, last_normal)
            prev_got = (
                None
                if ctx.inputs.overrides or calendar_week(w, ctx) or closed_days(w, ctx) or w.history
                else (got[0] + w.b_cut, 100.0 * max(1, got[1]))
            )
            if long_s and (ctx.inputs.race_date - long_s[0].date).days >= days_late:
                # the last normal week's long run as placed, not the longest so far (rule 3; rule 7's holds
                # around a B race leave it)
                if step_counts(dataclasses.replace(ctx, rules=rules), long_s[0], weeks):
                    run_long = lmax
                peak_long = max(peak_long, lmax)
            if (ctx.inputs.race_date - (w.start + dt.timedelta(days=long_wd))).days >= days_late:
                early_normal += 1
                early_long += bool(long_s)
                # clean: a long run was due (a target), its day is still open (not today or earlier: a plan
                # built on the long-run day plans nothing on it), and no blocked date, fixed session or B
                # window took it, nor rule 7 (under 10 days after a full-distance triathlon: an easy run), nor a
                # fixed hard session or race next to every day it may go on (one the day before the week too),
                # nor rule 7's cap holding it under the easy minimum (no long run is planned under it) or under
                # the week's easy runs (1.2.0 final review: the held run is an easy run then, so a week rule 7
                # holds and that has no long run is no missing long run)
                events = {
                    d
                    for d in w.days() + [w.start - dt.timedelta(days=1), w.end + dt.timedelta(days=1)]
                    if ctx.event_hard(d)
                }
                b_cap, soon = b_long_limit(
                    dataclasses.replace(ctx, rules=rules), w.start + dt.timedelta(days=long_wd), weeks
                )
                # nor the long run's yield (_long_run_yields) taking it whole: the km the week keeps for its long
                # run and easy runs beside its quality and strides runs hold no long run and one easy run of the
                # minimum, and the rest beside the long run is over LONG_YIELD_SHARE of the week (a 10 km week
                # of seven run days with a 5 km quality run: its 4 km long run left 1.1 km, so easy runs instead;
                # long_run_dropped). Found when the calendar's weeks (D-cal) left only such weeks
                room = (
                    float(w.target)
                    - w.b_cut
                    - math.fsum(float(s.distance) for s in w.sessions if s.counts and s.role not in ("long", "easy"))
                )
                yielded = (
                    not long_s
                    and w.kind in ("normal", "deload")
                    and room < 2 * easy_min_m - EPS_M
                    and room - float(w.long_target) > LONG_YIELD_SHARE * float(w.target)
                )
                early_clean += (
                    w.long_target > 0
                    and not calendar_week(w, ctx)
                    and not yielded
                    and ctx.runnable(w.start + dt.timedelta(days=long_wd))
                    and any(ctx.runnable(d) for d in w.days())
                    and all(ctx.window_factor(d) is None for d in w.days())
                    and any(
                        w.start <= d <= w.end and ctx.runnable(d) and _adjacent_ok(d, events)
                        for d in long_day_options(w, ctx)
                    )
                    and soon is None
                    and (b_cap is None or (_floor_m(b_cap) >= easy_min_m and bool(long_s)))
                )
            prev_reduced = False
        else:
            prev_reduced = True
            if w.kind == "deload" and p > last_normal * float(rules["deload_factor"]) + EPS_M:
                probs["deload_depth"].append(
                    f"week {w.number}: "
                    + over_text(p / 1000.0, last_normal * float(rules["deload_factor"]) / 1000.0, "km", 1)
                )
            if (
                w.kind in ("deload", "taper")
                and prev_got is not None
                and not w.history
                and not calendar_week(w, ctx)
                and p > prev_got[0] + prev_got[1] + EPS_M
            ):
                # rule 2: a reduced week scales the normal weeks as placed: never above the one before it
                probs["deload_depth" if w.kind == "deload" else "a_taper"].append(
                    f"week {w.number}: {km(p)} km > the last normal week's {km(prev_got[0])} km as placed"
                )
            if w.kind == "b_race" and p > last_normal * w.factor + EPS_M:
                probs["b_windows"].append(
                    f"week {w.number}: " + over_text(p / 1000.0, last_normal * w.factor / 1000.0, "km", 1)
                )
            if w.kind in ("taper", "race"):
                f = float(rules["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if p > (peak or last_normal) * f + EPS_M:
                    probs["a_taper"].append(f"week {w.number}: {km(p)} km > {km((peak or last_normal) * f)} km")
            ref = peak_long if peak_long > 0 else float(long_cap(ctx, Meters(last_normal), Meters(step_ref)))
            if lmax > ref + EPS_M:
                probs["long_step"].append(f"week {w.number}: long {km(lmax)} km in a reduced week")
        # rule 3's gap, from the plan as it is: after a week without a long run (long_gap), the first normal
        # week's long run gets no step; deload and B-race long runs between them change nothing
        if long_s and w.kind == "normal":
            gap = False
        elif not long_s and long_gap(w, ctx):
            gap = True
        hard = sum(hard_seconds(s, paces)[0] for s in w.sessions if s.counts)
        total = sum(hard_seconds(s, paces)[1] for s in w.sessions if s.counts)
        if easy_share_over(hard, total, float(rules["easy_share_min"])):
            probs["easy_share"].append(f"week {w.number}: {round(100 * (1 - hard / total))}% easy")
        # and an easy run in every week with a quality session or a long run, a run day left for one and room in
        # its target for one beside them
        used = {s.date for s in w.sessions}
        fixed_m = sum(_built_m(w, s) for s in w.sessions if s.role in QUALITY_ROLES + ("long",))  # before cuts
        room = w.target - w.b_cut  # plan_review's accepted cap of the week holds it too
        room = min(room, w.review_cap) if w.review_cap is not None else room
        if (
            fixed_m > 0
            and not any(s.role in EASY_ROLES for s in w.sessions)
            and not calendar_week(w, ctx)
            and room - fixed_m >= float(rules["easy_min_km"]) * 1000.0
            and any(ctx.runnable(d) and d not in used and ctx.window_factor(d) is None for d in w.days())
        ):
            probs["easy_share"].append(f"week {w.number}: no easy run")
    if early_clean and not early_long:
        # rule 3: a plan needs long runs (a 5K's and 10K's too: the v4 table gives them long runs and feasibility
        # a longest long run); their fallbacks may drop some, never every one (days_late: the distance's
        # late_long_days, 21 for a marathon or half, 14 for a 5K or 10K)
        probs["long_cap"].append(
            f"no long run in any normal week {days_late} or more days before the race ({early_normal} weeks)"
        )
    for k in ("growth_cap", "no_makeup"):
        add(k, probs[k])
    # deload cadence: at most 3 normal weeks in a row, 4 when a B week or the taper follows
    cad: List[str] = []
    run = 0
    real = [w for w in weeks if w.kind != "week0"]
    for i, w in enumerate(real):
        run = run + 1 if w.kind == "normal" else 0
        nxt = real[i + 1].kind if i + 1 < len(real) else None
        allowed = int(rules["normal_weeks_before_deload"]) + (1 if nxt in NO_DELOAD_BEFORE else 0)
        if run > allowed and w.phase not in ("taper", "race"):
            cad.append(f"week {w.number}: {run} normal weeks in a row")
    add("deload_cadence", cad)
    add("deload_depth", probs["deload_depth"])
    add(
        "deload_lower",
        deload_lower_problems(
            weeks,
            ctx,
            "run",
            lambda x: float(planned(x)),
            lambda x: x.cal_credit + x.b_cut + acwr_taken(x),
            lambda x: 100.0 * max(1, sum(1 for s in x.sessions if s.counts)),
            lambda v: f"{km(v)} km",
        ),
    )
    add("long_cap", probs["long_cap"])
    add("long_step", probs["long_step"])
    # peak long run >= 21 days before the A race and outside the B windows
    days_out = int(rules["late_long_days"])
    late: List[str] = []
    for w in real:
        for s in w.sessions:
            if s.role != "long":
                continue
            cap = late_long_limit(dataclasses.replace(ctx, rules=rules), s.date, weeks)
            if cap is not None and s.distance > cap + EPS_M:
                late.append(f"{s.date.isoformat()}: {km(s.distance)} km within {days_out} days of the race")
            if ctx.window_factor(s.date) is not None:
                late.append(f"{s.date.isoformat()}: a long run inside a B window")
    add("peak_long_timing", late)
    add("easy_share", probs["easy_share"])
    add("peak_ceiling", probs["peak_ceiling"])
    pairs = _adjacent_hard_pairs(weeks, ctx)
    add("no_adjacent_hard", [f"{a.isoformat()} and {b.isoformat()}" for a, b in pairs])
    bands: List[str] = []
    lo_lim, hi_lim = (float(x) for x in rules["speed_limits_mps"])
    for w in weeks:
        for s in w.sessions:
            for st in _leaves(s.steps):
                band = paces.raw_band(st.band) if st.band else None
                if (
                    band is not None
                    and not (lo_lim <= band[0] <= band[1] <= hi_lim)
                    and f"pace_targets.{st.band}" not in ctx.missing
                ):
                    # outside the speed limits the step has no pace target: only with it listed as missing
                    bands.append(
                        f"{s.key}: {st.band} band {round(band[0], 3)}-{round(band[1], 3)} m/s outside "
                        f"the speed limits, not reported"
                    )
                if st.band in ("easy", "long") and band is not None and paces.mp:
                    # rule 5: easy and long fast ends well slower than marathon pace
                    gap_s = float(rules["pace_anchors"][f"{st.band}_min_s_slower_than_mp"])
                    if 1000.0 / band[1] < 1000.0 / paces.mp + gap_s - 0.5:
                        bands.append(
                            f"{s.key}: {st.band} fast end {pace_text(band[1])}/km within {int(gap_s)} s/km "
                            f"of marathon pace {pace_text(paces.mp)}/km"
                        )
                if st.band and s.role in ("easy", "long") and st.band not in ("easy", "long"):
                    bands.append(f"{s.key}: {st.band} step in {a_an(s.role)} run")
                if s.role in QUALITY_ROLES and st.kind == "interval" and st.band != s.role:
                    bands.append(f"{s.key}: {st.band} work in {a_an(s.role)} session")
    add("bands_match_roles", bands)
    bw: List[str] = []
    mini_cap = float(rules["b_race"]["mini_taper_max_km"]) * 1000.0
    for w in weeks:
        for s in w.sessions:
            wf = ctx.window_factor(s.date)
            if wf is None or s.role in ("b_race", "race"):  # a B recovery may reach the A race day
                continue
            mini = s.date in _mini_days(ctx)
            if s.role not in (("strides", "easy") if mini else ("easy",)):
                bw.append(f"{s.date.isoformat()}: {s.role} in a B window")
            if mini and s.distance > mini_cap + EPS_M:
                bw.append(f"{s.date.isoformat()}: {km(s.distance)} km in a B race week > {km(mini_cap)} km")
    # rule 7: the long run 5-13 days before a B race and the first one after it
    b_ctx = dataclasses.replace(ctx, rules=rules)
    for w in real:
        for s in w.sessions:
            if s.role != "long":
                continue
            b_limit, soon = b_long_limit(b_ctx, s.date, weeks, skip=s)
            if soon is not None:
                bw.append(f"{s.date.isoformat()}: a long run {(s.date - soon.date).days} days after {a_an(soon.kind)}")
            if b_limit is not None and s.distance > b_limit + EPS_M:
                bw.append(f"{s.date.isoformat()}: long {km(s.distance)} km around a B race > {km(b_limit)} km")
    add("b_windows", bw + probs["b_windows"])
    add("a_taper", probs["a_taper"])
    lq: List[str] = []
    quals = [s for w in weeks for s in w.sessions if s.role in QUALITY_ROLES]
    for s in quals:
        if 0 <= (ctx.inputs.race_date - s.date).days < int(rules["last_quality_days_before_race"]):
            lq.append(f"{s.date.isoformat()}: quality {(ctx.inputs.race_date - s.date).days} days before the race")
    add("last_quality", lq)
    rd: List[str] = []
    days_seen: Dict[dt.date, int] = {}
    for w in weeks:
        for s in w.sessions:
            if s.role in ("b_race", "race"):  # a race on the calendar may be the race itself
                continue
            days_seen[s.date] = days_seen.get(s.date, 0) + 1
            if s.date.weekday() in ctx.inputs.rest_days or s.date in ctx.inputs.blocked_dates:
                rd.append(f"{s.date.isoformat()}: a run on a rest day or blocked date")
    add("rest_days", rd)
    keys_seen: Dict[str, int] = {}
    for w in weeks:
        for s in w.sessions:
            keys_seen[s.key] = keys_seen.get(s.key, 0) + 1
    add(
        "one_run_per_day",
        [f"{d.isoformat()}: {n} runs" for d, n in sorted(days_seen.items()) if n > 1 or (n >= 1 and ctx.fixed_run(d))]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys_seen.items()) if n > 1],
    )  # session_key is per day
    if ctx.load is None or not ctx.load.enforced:  # v2
        reason = ctx.load.reason if ctx.load is not None else None
        out.append({"id": "acwr_cap", "ok": True, "not_enforced": True, "detail": f"not enforced: {reason}"})
    else:
        held, bad = acwr_held(weeks, ctx)
        add("acwr_cap", bad)
        if held:  # allowed (nothing left to cut for them), but listed: ok is never read as "all under the cap"
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r, _o in held]
    # D-cal (1.2.0 app test 1.5): a long calendar run is the week's long run
    add(
        "calendar_counted",
        calendar_counted_problems(
            [w for w in weeks if w.kind != "week0"],
            (f for fs in ctx.fixed.values() for f in fs),
            lambda w, _s: float(w.long_target),
        ),
    )
    out.append(
        long_said(
            weeks,
            plan.get("warnings") or ctx.warnings,
            "run",
            small=lambda w: long_rule_small(w, "run", float(rules["easy_min_km"]) * 1000.0),
            exempt=lambda w: _long_exempt(w, ctx, "run"),
        )
    )
    return out


# --- long_said (owner's Claude-app test, 5.6 and 5.1): a week of a sport with long sessions holds one or says why --

# the warnings that say why a normal or deload week of a sport has no long session (says_long_gone)
LONG_GONE_WARNINGS: Dict[str, FrozenSet[str]] = {
    "run": frozenset(
        {
            "long_dropped",
            "long_run_dropped",
            "b_race_capped",
            "b_race_long_recovery",
            "long_run_acwr_cut",
            "calendar_long",
            "calendar_volume",
        }
    ),
    "bike": frozenset({"long_dropped", "long_ride_dropped", "b_race_capped", "calendar_long", "calendar_volume"}),
    "swim": frozenset({"long_dropped", "long_swim_dropped", "volume_capped", "calendar_long", "calendar_volume"}),
}
LONG_NOUN = {"run": "long run", "bike": "long ride", "swim": "long swim"}


def says_long_gone(x: Mapping[str, Any], sport: str) -> bool:
    """Warning x says why a week has no long `sport` session: the load cap's cut (acwr_cut), the sport's own ids
    (LONG_GONE_WARNINGS); a long_dropped only when it names the sport (a plan of several sports: "long bike
    session"; a planner's own: "long run", "long ride"), a swim's volume_capped only for a week with no swim, a
    calendar_long of the sport (D-cal: a calendar session at least 0.8 x the week's long target, though
    get_daily_status does not call it long, stands in for the week's long session; or the week's days for one are
    within 2 days of another week's long calendar session)."""
    wid, detail = str(x.get("id")), str(x.get("detail"))
    if wid == "acwr_cut":
        return acwr_cut_names_long(detail, sport)
    if wid not in LONG_GONE_WARNINGS[sport]:
        return False
    if wid == "calendar_long":
        return f"long {CALENDAR_NOUN[sport]}" in detail
    if wid == "calendar_volume":  # C1: the calendar's sessions leave the week too small for a long session
        return f"no long {CALENDAR_NOUN[sport]} of the plan" in detail
    if wid == "long_dropped":
        return f"long {sport} " in detail or LONG_NOUN[sport] in detail
    if wid == "volume_capped":
        return "no swim this week" in detail
    return True


# the start of each one-sport planner's acwr_cut detail ("run km cut from ...", "ride time cut ...", "swim metres ...")
_ACWR_CUT_HEAD = {"run": "run km cut", "bike": "ride time cut", "swim": "swim metres cut"}


def acwr_cut_names_long(detail: str, sport: str) -> bool:
    """An acwr_cut detail cuts `sport`'s long session (verifier of final7, V2-F7: any acwr_cut excused any sport's
    missing long session in long_said): a plan of several sports names "<sport> long <date>"; a one-sport
    planner's own cut ("run km cut ...", "ride time cut ...", "swim metres cut ...") names "long run", "long
    ride" or a swim's "long <date>"."""
    if f"{sport} long " in detail:
        return True
    if not detail.startswith(_ACWR_CUT_HEAD[sport]):
        return False
    return LONG_NOUN[sport] in detail or re.search(r"[(,] ?long \d{4}-", detail) is not None


def _long_exempt(w: Week, ctx: Context, sport: str) -> bool:
    """A week long_said does not ask a long session of: a B race in it or its day book's long or hard calendar
    session of the sport on its days or the day before or after (the calendar's own long session, the hard-day
    spacing), a run's rule 7 (an easy run for the long run soon after a B race), a blocked date, or an edit of the
    athlete's there."""
    days = w.days()
    if any(ctx.b_race_on(d) is not None for d in days) or any(d in ctx.inputs.blocked_dates for d in days):
        return True
    near = [w.start - dt.timedelta(days=1)] + days + [w.end + dt.timedelta(days=1)]  # the spacing's neighbours
    if any(f.sport == sport and (f.long or f.hard) and not f.own for d in near for f in ctx.fixed.get(d, ())):
        return True
    if sport == "run" and ctx.windows and any(b_long_limit(ctx, d)[1] is not None for d in days):
        return True  # rule 7: the first days after a B race hold an easy run for the long run
    return edited_week(w, ctx.inputs.overrides, sport)


def edited_week(w: Week, overrides: Iterable[Override], sport: str) -> bool:
    """An edit of the athlete's (given, applied or not: the edit itself is checked against the plan's rules) of
    `sport` (or of no sport) touches week w: long_said asks the week for no long session then (the edit says
    why)."""
    days = w.days()
    for o in overrides:
        day = o.date
        if day is None and len(o.key) >= 8 and o.key[:8].isdigit():
            day = dt.date(int(o.key[:4]), int(o.key[4:6]), int(o.key[6:8]))
        if o.sport in (None, sport) and (
            day in days or o.date_b in days or o.week_start == w.start or o.kind == "long_run_day"
        ):
            return True
    return False


def long_rule_small(w: Week, sport: str, low: float) -> bool:
    """long_said's small(week) of a sport's own week w: a normal week whose long target is under `low` (the
    shortest long session its planner places), a deload whose long_ref (the long session it scales) is."""
    if sport == "run":
        ref = float(w.long_target if w.kind == "normal" else w.long_ref)
    else:
        sw = w.volumes.get(sport) or SportWeek()
        ref = float(sw.long_target if w.kind == "normal" else sw.long_ref)
    return ref < low - 1e-6


def long_said(
    weeks: Sequence[Week],
    warnings: Sequence[Mapping[str, Any]],
    sport: str,
    *,
    kind_of: Optional[Callable[[Week], str]] = None,
    small: Optional[Callable[[Week], bool]] = None,
    exempt: Optional[Callable[[Week], bool]] = None,
    rule: str = "long_said",
) -> Dict[str, Any]:
    """The plan-wide check long_said (owner's Claude-app test, 5.6): every normal or deload week of a sport the plan
    gives long sessions to holds a long session of it, or a warning dated in the week says why (says_long_gone).
    A deload week's long swim the deload factor took under the 1500 m minimum went with no word, and so did a
    layout's long ride slot the planner left unused. kind_of(week): the week's kind on the sport's own grid
    (its B weeks); small(week): a week with no long session by the sport's own rule 3, which needs no word (a
    normal week's long target under the shortest long session the planner places; a deload's long_ref, the long
    session it scales, under it: no long session before it); exempt(week): a week whose calendar, B race,
    blocked dates or the athlete's edits say why."""
    problems: List[str] = []
    mine = [s for w in weeks for s in w.sessions if (s.sport or "run") == sport]
    if not any(s.role == "long" for s in mine):
        return {"id": rule, "ok": True, "detail": "", "problems": []}
    said = {d for x in warnings if says_long_gone(x, sport) for d in x.get("dates") or []}
    for w in weeks:
        kind = kind_of(w) if kind_of is not None else w.kind
        if w.history or kind not in ("normal", "deload"):
            continue
        if any(s.role == "long" and (s.sport or "run") == sport for s in w.sessions):
            continue
        if any(d.isoformat() in said for d in w.days()):
            continue
        if (small is not None and small(w)) or (exempt is not None and exempt(w)):
            continue
        problems.append(f"week {w.number} ({kind}): no {LONG_NOUN[sport]} and no warning says why")
    return {"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def deload_lower_problems(
    weeks: Sequence[Week],
    ctx: Context,
    sport: str,
    amount: Callable[[Week], float],
    credit: Callable[[Week], float],
    slack: Callable[[Week], float],
    unit: Callable[[float], str],
) -> List[str]:
    """The invariant deload_lower (L1, 1.2.0 decision): a deload week of `sport` places no more than the normal
    week right before it as placed (amount) with what that week counts besides (credit: its calendar's share,
    rule 7's cut; the load cap's cut, which can come after the deload was placed: a later pass, or a plan of
    several sports' combined cap),
    within slack(deload) of rounding. Not for a week kept as stored, nor a pair the athlete's edits, a blocked date
    or a B race touches (they say why themselves)."""
    out: List[str] = []
    real = [w for w in weeks if w.kind != "week0"]
    for prev, w in zip(real, real[1:]):
        if prev.kind != "normal" or w.kind != "deload" or w.history or prev.history:
            continue
        days = prev.days() + w.days()
        if (
            any(d in ctx.inputs.blocked_dates or ctx.b_race_on(d) is not None for d in days)
            or edited_week(prev, ctx.inputs.overrides, sport)
            or edited_week(w, ctx.inputs.overrides, sport)
        ):
            continue
        # a plan of several sports routes the edits to the planners, whose own inputs hold none: the applied ones
        # and the sessions an edit changed or removed
        edits = list(ctx.applied_overrides)
        edited = set(ctx.cap_as) | set(ctx.cap_ghosts)
        if (
            edited_week(prev, edits, sport)
            or edited_week(w, edits, sport)
            or any(s.key in edited for s in prev.sessions + w.sessions)
        ):
            continue
        have, ref = amount(w), amount(prev) + credit(prev)
        if have > ref + slack(w) + 1e-6:
            out.append(
                f"week {w.number}: the deload places {unit(have)}, more than the normal week before it ({unit(ref)})"
            )
    return out


def acwr_taken(w: Week) -> float:
    """What the load cap's cuts took off week w (its unit)."""
    return math.fsum(float(op[1]) - float(op[2]) for op in w.acwr_ops.values())


def _leaves(steps: Iterable[Step]) -> Iterable[Step]:
    for st in steps:
        if st.kind == "repeat":
            yield from _leaves(st.children)
        else:
            yield st


# --- feasibility (Engine v1 item 8) ---------------------------------------------------------------------------


def feasibility(
    inputs: PlanInputs,
    snap: Snapshot,
    weeks_to_race: Optional[int],
    peak_km: Optional[float],
    longest_planned_km: Optional[float],
    km0_km: Optional[float],
    rules: Mapping[str, Any] = RULES,
) -> Dict[str, Any]:
    """Checks that warn or fail; never changes the plan. verdict: feasible | ambitious | unrealistic."""
    f = rules["feasibility"][inputs.rules_distance]
    dist = inputs.race_m
    lt = snap.lt_speed_mps
    pred = race_prediction(inputs, snap)
    goal = inputs.goal_time_s
    checks: List[Dict[str, Any]] = []
    missing: List[str] = []

    def check(cid: str, level: str, failed: bool, value: Any, limit: Any) -> None:
        checks.append({"id": cid, "level": level, "ok": not failed, "value": value, "limit": limit})

    if weeks_to_race is not None:
        check("weeks", "fail", weeks_to_race < int(f["min_weeks"]), weeks_to_race, int(f["min_weeks"]))
    if km0_km is not None:
        check("base_km", "warn", km0_km < float(f["min_km0"]), km0_km, float(f["min_km0"]))
    if peak_km is not None:
        check("peak_km", "warn", peak_km < float(f["min_peak_km"]), peak_km, float(f["min_peak_km"]))
    if longest_planned_km is not None:  # None: unknown (no plan); 0: the plan has no long run, not feasible
        check(
            "long_run_km",
            "warn" if longest_planned_km > 0 else "fail",
            longest_planned_km < float(f["min_long_km"]),
            longest_planned_km,
            float(f["min_long_km"]),
        )
    if goal:
        if lt is not None:
            ratio = round((dist / goal) / lt, 3)
            check("goal_vs_threshold", "fail", ratio > float(f["max_goal_of_lt"]), ratio, float(f["max_goal_of_lt"]))
        else:
            missing.append("goal_vs_threshold")
        if pred:
            pct = round(100.0 * (pred - goal) / pred, 1)
            fr = rules["feasibility"]
            check("goal_vs_prediction", "warn", pct > float(fr["ambitious_pct"]), pct, float(fr["ambitious_pct"]))
            check("goal_unrealistic", "fail", pct > float(fr["unrealistic_pct"]), pct, float(fr["unrealistic_pct"]))
        else:
            missing.append("goal_vs_prediction")
    corrected = corrected_goal_s(inputs, snap, rules)  # marathon_pace() uses it too
    failed = [c for c in checks if not c["ok"]]
    verdict = "unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible"
    return {
        "verdict": verdict,
        "checks": checks,
        "corrected_goal_s": corrected,
        "corrected_goal": hms(corrected) if corrected else None,
        "missing": missing,
    }


def hms(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


# --- the answer -----------------------------------------------------------------------------------------------


def step_json(st: Step, paces: Paces) -> Dict[str, Any]:
    if st.kind == "repeat":
        return {"type": "repeat", "times": st.times, "steps": [step_json(c, paces) for c in st.children]}
    out: Dict[str, Any] = {"type": st.kind}
    if st.end == "distance":
        out["distance_m"] = int(round(st.value))
    else:
        out["time_s"] = int(round(st.value))
    band = paces.band(st.band)
    if band is not None:
        out["speed_mps"] = [band[0], band[1]]
        out["pace"] = band_text(band)
    elif st.band:
        out["target"] = st.band
    return out


def mp_label(inputs: PlanInputs) -> str:
    """How a plan's structure text names its "mp" band (Paces.mp_label): "mp" (marathon pace) for a race of the
    marathon's length (the preset, or a custom race of 42.195 km, which plans as the preset does), "race pace" for
    any other (a half's, 10K's, 5K's, custom race's or shorter triathlon run's race-pace steps and sessions are at
    that race's own pace)."""
    return "mp" if abs(float(inputs.race_m) - float(DISTANCES["marathon"])) < 0.5 else "race pace"


# a run that is not the A race (release review RL-3): the "mp" band named by the standalone race whose pace it is
LEG_PACE_LABELS = (
    ("marathon", "standalone marathon pace"),
    ("half", "half-marathon pace"),
    ("10k", "10K pace"),
    ("5k", "5K pace"),
)


def leg_pace_label(inputs: PlanInputs) -> str:
    """How the structure text names the "mp" band of a run planner whose race is not the A race: a triathlon's
    run leg or a supporting sport's runs (plan_multi.RunPlanner). The band is the standalone race's pace at that
    distance (Garmin's prediction, by Riegel for another length), not the pace of the race the plan is for (a
    70.3's run off the bike is slower than a standalone half), so it is named by that distance: "standalone
    marathon pace" (1.2.0 live test: a full's taper said "mp", the race's own marathon pace, at the standalone
    marathon's band), "half-marathon pace", "10K pace", "5K pace" (within 1%: a 70.3's 21.1 km leg is the half),
    else "standalone race pace". Before, mp_label called a 70.3's half-marathon band "race pace", about 1 min/km
    faster than the plan's own race_estimate."""
    for name, label in LEG_PACE_LABELS:
        if abs(float(inputs.race_m) - float(DISTANCES[name])) <= 0.01 * float(DISTANCES[name]):
            return label
    return "standalone race pace"


def structure_text(s: Session, paces: Paces) -> str:
    def one(st: Step) -> str:
        if st.kind == "repeat":
            return f"{st.times} x (" + ", ".join(one(c) for c in st.children) + ")"
        # C13: a time step of whole minutes, 10 min or more (a brick run's 45 min), in minutes, not seconds
        size = (
            f"{km(st.value)} km"
            if st.end == "distance" and st.value >= 1000
            else (
                f"{int(st.value)} m"
                if st.end == "distance"
                else f"{int(st.value) // 60} min"
                if st.value >= 600 and int(st.value) % 60 == 0
                else f"{int(st.value)} s"
            )
        )
        band = paces.mp_label if st.band == "mp" else st.band
        what = {"warmup": "warm-up", "cooldown": "cool-down", "recovery": "jog"}.get(st.kind, band or "run")
        pace = band_text(paces.band(st.band))
        return f"{size} {what}" + (f" at {pace}/km" if pace and st.kind != "recovery" else "")

    return ", ".join(one(st) for st in s.steps)


def invariants_answer(inv: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """A plan answer's "invariants" block from the checked invariants: ok, failed, checked, not_enforced and held,
    in that order. Every planner builds it here (1.4.1 review R6: five copies before)."""
    return {
        "ok": all(i["ok"] for i in inv),
        "failed": [i for i in inv if not i["ok"]],
        "checked": [i["id"] for i in inv if not i.get("not_enforced")],
        "not_enforced": [{"id": i["id"], "detail": i["detail"]} for i in inv if i.get("not_enforced")],
        "held": [
            {
                "id": i["id"],
                "days": len(i["held"]),
                "detail": "above the limit with nothing left to cut: " + "; ".join(i["held"][:5]),
            }
            for i in inv
            if i.get("held")
        ],
    }


def note_missing_load(load: Optional["LoadModel"], missing: List[str]) -> None:
    """The planned-load model's gaps in the answer's missing: training_load without a per-minute load (lpm),
    else garmin_load without Garmin's own load to check it against (shared by every planner, review R6)."""
    if load is not None and not load.lpm:
        missing.append("training_load")
    elif load is not None and not load.checks:
        missing.append("garmin_load")


def b_race_json(s: Session) -> Dict[str, Any]:
    """A B race of any sport as the swim, ride and multisport plans show it (its kind as the structure)."""
    return {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "km": 0.0,
        "minutes": None,
        "pace": None,
        "hard_or_long": True,
        "structure": s.note,
        "steps": [],
    }


def session_json(s: Session, paces: Paces) -> Dict[str, Any]:
    if s.raw is not None:  # a rebuilt plan's day up to today: as stored
        return copy.deepcopy(s.raw)
    secs = session_seconds(s, paces)
    main = next((st for st in _leaves(s.steps) if st.kind == "interval"), None)
    out = {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "km": km(s.distance),
        "minutes": int(round(secs / 60)) if secs is not None and s.role != "b_race" else None,
        "pace": band_text(paces.band(main.band)) if main is not None else None,
        "hard_or_long": s.hard_or_long,
        "structure": structure_text(s, paces) if s.steps else s.note,
        "steps": [step_json(st, paces) for st in s.steps],
    }
    if s.advice:  # only on the sessions that carry one (rule 7's notes), so other plans keep their bytes
        out["note"] = s.advice
    if s.sport != "run":  # v4: only on the sessions of another sport, so run plans keep their bytes
        out["sport"] = s.sport
    return out


def week_json(w: Week, paces: Paces) -> Dict[str, Any]:
    if w.raw is not None:  # a rebuilt plan's week that ended by today: as stored
        return copy.deepcopy(w.raw)
    longs = [s.distance for s in w.sessions if s.role == "long"]
    return {
        "week": w.number,
        "start": w.start.isoformat(),
        "end": w.end.isoformat(),
        "phase": w.phase,
        "kind": w.kind,
        "target_km": km(w.target),
        "planned_km": shown_km(s for s in w.sessions if s.counts),
        "long_km": km(max(longs)) if longs else None,
        "sessions": [session_json(s, paces) for s in w.sessions],
    }


# --- the plan rules on a stored plan (plan_review) ---------------------------------------------------------------
#
# plan_review patches a stored plan (its session JSON; no Week objects) and checks the patch against the three plan
# rules a shortening can break: the long-session step (rule 3), the shortest session and 80% easy. These are the
# planners' own checks on that JSON: the same step chain as the invariants (long_step_chain: the reference is the
# last normal week's long session that counts, rule 7's holds around a B race and the last late_long_days before
# the race left out, no step after a gap week, a reduced week's long session at most the peak one), the same hard
# seconds (hard_seconds on the stored steps, plan_bike.quality_seconds, plan_swim.week_hard_m) and the same limits,
# so the review and the engine cannot read one plan differently (review 1.2.4: the review's own copies refused or
# cut what the engine allows on 6 of the 19 golden plans). Each problem is keyed by its week's start (a short
# session by its date), so a patch is checked week by week.


@dataclasses.dataclass(frozen=True)
class LongWeek:
    """One week of a stored plan for rule 3's long-session step, in the sport's unit: its start (ISO), kind, its
    longest long session (None without one); counts: that session is a step reference (late_long_days or more
    before the race, and rule 7 does not hold it); peak: it may be the peak one (late_long_days or more before the
    race); gap: rule 3's gap week (the next normal week's long session gets no step)."""

    start: str
    kind: str
    long: Optional[float]
    counts: bool = False
    peak: bool = False
    gap: bool = False


def long_step_chain(
    weeks: Sequence[LongWeek], step: float, start: Optional[float], eps: float, floor: float = 0.0
) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-session step over a plan's weeks, as the invariants check it: a normal week's long session at
    most the reference + `step` (+ 0 after a gap week), the reference the last normal week's long session that
    counts (at least `floor`; from `start`, or unknown until the first such session when None), and a reduced
    week's long session at most the peak one. (problems {week start: (long, limit)}, limits {normal week start: the
    most its long session may be, where the reference is known})."""
    problems: Dict[str, Tuple[float, float]] = {}
    limits: Dict[str, float] = {}
    ref = start
    peak = 0.0
    gap = False
    for w in weeks:
        if w.kind == "week0":
            continue
        if w.kind == "normal":
            if ref is not None:
                limit = max(ref, floor) + (0.0 if gap else step)
                limits[w.start] = limit
                if w.long is not None and w.long > limit + eps:
                    problems[w.start] = (w.long, limit)
            if w.long is not None and w.counts:
                ref = w.long
            if w.long is not None and w.peak:
                peak = max(peak, w.long)
        elif w.long is not None and peak > 0 and w.long > peak + eps:
            problems[w.start] = (w.long, peak)
        if w.long is not None and w.kind == "normal":
            gap = False
        elif w.long is None and w.gap:
            gap = True
    return problems, limits


def easy_share_over(hard: float, total: float, share_min: float) -> bool:
    """80% easy (rule 9; a ride's 80%, a swim's 70%): True when the quality share of `total` passes 1 - share_min."""
    return total > 0 and hard / total > 1 - share_min + 1e-6


def b_windows_of_answer(items: Any) -> List[BWindow]:
    """The B windows of a plan answer's "b_races" (b_races_answer: each planned-around B race, its mini-taper and
    recovery days); an item that is not one is left out."""

    def days(pair: Any) -> Tuple[dt.date, ...]:
        if not isinstance(pair, list) or len(pair) != 2:
            return ()
        first, last = dt.date.fromisoformat(str(pair[0])), dt.date.fromisoformat(str(pair[1]))
        return tuple(first + dt.timedelta(days=i) for i in range((last - first).days + 1))

    out: List[BWindow] = []
    for b in items if isinstance(items, list) else []:
        try:
            out.append(
                BWindow(
                    BRace(dt.date.fromisoformat(str(b["date"])), str(b["kind"])),
                    days(b.get("mini_taper")),
                    days(b.get("recovery")),
                )
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def stored_sessions(week: Mapping[str, Any], sport: str) -> List[Dict[str, Any]]:
    """A stored week's sessions of `sport` (its "sport", else run), the races left out."""
    return [
        s
        for s in week.get("sessions") or []
        if isinstance(s, dict)
        and s.get("role") not in ("race", "b_race")
        and plan_sports.session_sport(s, by_slot=False) == sport
    ]


def stored_weeks(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    weeks = plan.get("weeks")
    return [w for w in weeks if isinstance(w, dict)] if isinstance(weeks, list) else []


def stored_race_day(plan: Mapping[str, Any]) -> Optional[dt.date]:
    """The A race's day of a stored plan (a fitness plan: its last day), None when it has none."""
    for raw in (
        (plan.get("race") or {}).get("date") if isinstance(plan.get("race"), dict) else None,
        (plan.get("fitness") or {}).get("end_date") if isinstance(plan.get("fitness"), dict) else None,
    ):
        if raw:
            try:
                return dt.date.fromisoformat(str(raw))
            except ValueError:
                continue
    return None


def stored_steps(raw: Any, band_of: Callable[[Mapping[str, Any]], Optional[str]]) -> Tuple[Step, ...]:
    """The Step tuple of a stored session's "steps" (step_json's inverse: a repeat with its children, a distance or
    a timed step); band_of names each leaf's band."""
    out: List[Step] = []
    for st in raw if isinstance(raw, list) else []:
        if not isinstance(st, dict):
            continue
        if st.get("type") == "repeat":
            out.append(Step("repeat", times=int(st.get("times") or 1), children=stored_steps(st.get("steps"), band_of)))
        elif "time_s" in st:
            out.append(Step(str(st.get("type")), "time", float(st.get("time_s") or 0.0), band_of(st)))
        else:
            out.append(Step(str(st.get("type")), "distance", float(st.get("distance_m") or 0.0), band_of(st)))
    return tuple(out)


class _StoredStepPaces(Paces):
    """The pace bands a stored plan's run steps carry (step_json wrote each as Paces.band gave it), by the band
    name history_session gives the step: hard_seconds then times each step as the plan did. No LT speed when the
    week is counted in metres (a plan built without one, or a week with a step whose pace the plan does not
    store)."""

    def __init__(self, bands: Mapping[str, Tuple[float, float]], timed: bool, rules: Mapping[str, Any]) -> None:
        super().__init__(MetersPerSecond(1.0) if timed else None, None, rules)
        self._stored = dict(bands)

    def raw_band(self, name: Optional[str]) -> Optional[Tuple[float, float]]:
        if name is None or self.lt is None:
            return None
        return self._stored.get(name)


def _stored_bands(raw: Any, steps: Sequence[Step], out: Dict[str, Tuple[float, float]]) -> None:
    """The speeds of each band among a stored session's steps (`raw`) read as `steps` (history_session)."""
    entries = [r for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []
    for st, r in zip(steps, entries):
        if st.kind == "repeat":
            _stored_bands(r.get("steps"), st.children, out)
            continue
        speed = r.get("speed_mps")
        if st.band and isinstance(speed, list) and len(speed) == 2:
            out.setdefault(st.band, (float(speed[0]), float(speed[1])))


def stored_run_hard(
    runs: Sequence[Mapping[str, Any]],
    plan_bands: Mapping[str, Tuple[float, float]],
    timed: bool,
    rules: Mapping[str, Any],
) -> Tuple[float, float]:
    """(quality, all) of a stored week's runs by hard_seconds, each run read by history_session (its steps' bands,
    as a rebuild reads a stored week) and timed at the speeds its own steps carry (a band it has no step of, at the
    plan's: `plan_bands`). A work step whose pace the plan does not store (race-pace work without a marathon pace:
    the planner timed it at its race estimate, which the stored plan does not carry) leaves the week in metres."""
    sessions: List[Tuple[Session, Dict[str, Tuple[float, float]]]] = []
    for raw in runs:
        s = history_session(raw)
        if s is None or not s.counts:
            continue
        own: Dict[str, Tuple[float, float]] = {}
        _stored_bands(raw.get("steps"), s.steps, own)
        sessions.append((s, own))
    timed = timed and all(
        st.end == "time" or st.band is None or st.band in {**plan_bands, **own}
        for s, own in sessions
        for st in _leaves(s.steps)
    )
    hard = total = 0.0
    for s, own in sessions:
        h, t = hard_seconds(s, _StoredStepPaces({**plan_bands, **own}, timed, rules))
        hard, total = hard + h, total + t
    return hard, total


def _stored_gap(w: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], inputs: Optional[PlanInputs]) -> bool:
    """long_gap on a stored week: a normal or deload week without a long run that has no run, or a blocked run
    day (the calendar's long run standing in is not in the stored plan: the week counts as a gap then too)."""
    if w.get("kind") not in ("normal", "deload") or any(s.get("role") == "long" for s in runs):
        return False
    if not runs:
        return True
    if inputs is None:
        return False
    run_days = set(inputs.run_days) - set(inputs.rest_days)
    start = dt.date.fromisoformat(str(w.get("start")))
    return any(
        start + dt.timedelta(days=i) in inputs.blocked_dates and (start + dt.timedelta(days=i)).weekday() in run_days
        for i in range(7)
    )


def stored_run_steps(
    plan: Mapping[str, Any], inputs: Optional[PlanInputs]
) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-run step on a stored plan's runs (long_step_chain in metres, from the longest run of the last
    8 weeks, never under the easy minimum; rule 7's holds from the answer's "b_races"): (problems, limits) by week
    start. `inputs` (the stored echo's) give the distance's rules, the long-run day and the blocked days (None:
    the general rules)."""
    rules = rules_for(RULES, inputs) if inputs is not None else RULES
    long_wd = long_run_weekday(inputs) if inputs is not None else 6
    race_day = stored_race_day(plan)
    windows = b_windows_of_answer(plan.get("b_races"))
    late = int(rules["late_long_days"])
    chain: List[LongWeek] = []
    for w in stored_weeks(plan):
        runs = stored_sessions(w, "run")
        longs = [s for s in runs if s.get("role") == "long"]
        lmax = max((float(s.get("km") or 0.0) * 1000.0 for s in longs), default=None)
        counts = peak = False
        if longs:
            day = dt.date.fromisoformat(str(longs[0].get("date")))
            peak = race_day is None or (race_day - day).days >= late
            counts = peak and all(b_window_side(rules, bw, day, long_wd) is None for bw in windows)
        chain.append(
            LongWeek(str(w.get("start")), str(w.get("kind")), lmax, counts, peak, _stored_gap(w, runs, inputs))
        )
    raw = plan.get("start")
    longest = raw.get("longest_run_8w_km") if isinstance(raw, dict) else None
    first = (
        max(float(longest) * 1000.0, float(rules["easy_min_km"]) * 1000.0)
        if isinstance(longest, (int, float)) and not isinstance(longest, bool)
        else None
    )
    return long_step_chain(chain, float(rules["long_step_m"]), first, EPS_M)


def stored_run_problems(plan: Mapping[str, Any], inputs: Optional[PlanInputs]) -> Dict[str, Dict[str, str]]:
    """Rules 3, 4 and 9 on a stored plan's runs, as _invariant_problems checks them: long_step (stored_run_steps),
    easy_min_km (a long run under the easy minimum: the part of long_cap a shortening can break) and easy_share
    (hard_seconds of each week's runs). {rule: {week start, or a long run's date: detail}}."""
    rules = rules_for(RULES, inputs) if inputs is not None else RULES
    easy_min = float(rules["easy_min_km"]) * 1000.0
    weeks = stored_weeks(plan)
    plan_bands: Dict[str, Tuple[float, float]] = {}
    for w in weeks:
        for raw in stored_sessions(w, "run"):
            read = history_session(raw)
            if read is not None:
                _stored_bands(raw.get("steps"), read.steps, plan_bands)
    out: Dict[str, Dict[str, str]] = {"long_step": {}, "easy_min_km": {}, "easy_share": {}}
    for w in weeks:
        if w.get("kind") == "week0":
            continue
        runs = stored_sessions(w, "run")
        for s in runs:
            if s.get("role") == "long" and float(s.get("km") or 0.0) * 1000.0 < easy_min - EPS_M:
                out["easy_min_km"][str(s.get("date"))] = f"{s.get('date')}: long run {s.get('km')} km"
        hard, total = stored_run_hard(runs, plan_bands, bool(plan_bands), rules)
        if easy_share_over(hard, total, float(rules["easy_share_min"])):
            out["easy_share"][str(w.get("start"))] = (
                f"week of {w.get('start')}: {round(100 * (1 - hard / total))}% easy"
            )
    for start, (long, limit) in stored_run_steps(plan, inputs)[0].items():
        out["long_step"][start] = f"week of {start}: long {km(long)} km > {km(limit)} km"
    return out


def content_hash(rules_version: int, inputs: Mapping[str, Any], weeks: Any) -> str:
    text = json.dumps(
        {"rules_version": rules_version, "inputs": inputs, "weeks": weeks},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def summary(weeks: Sequence[Week]) -> Dict[str, Optional[float]]:
    real = [w for w in weeks if w.kind != "week0"]
    longs = [s.distance for w in real for s in w.sessions if s.role == "long"]
    return {
        "peak_km": max((shown_km(s for s in w.sessions if s.counts) for w in real), default=0.0),  # rule 8
        "peak_long_km": km(max(longs)) if longs else None,
        "weeks": float(len(real)),
    }


def race_block(inputs: PlanInputs, paces: Optional[Paces] = None) -> Dict[str, Any]:
    """The answer's "race": its date, distance and goal, and in a plan the race pace: marathon_pace (its v3 name)
    for the marathon and the half, race_pace for every other distance (app test 8b: a 5K, 10K or custom race
    answered marathon_pace too, beside race_pace). v4: a custom distance adds distance_km."""
    out: Dict[str, Any] = {"date": inputs.race_date.isoformat(), "distance": inputs.race_distance}
    if inputs.race_distance == "custom":
        out["distance_km"] = round(float(inputs.race_m) / 1000.0, 3)
    out["goal_time"] = hms(inputs.goal_time_s) if inputs.goal_time_s else None
    if paces is not None:
        pace = pace_text(paces.mp) if paces.mp else None
        out["marathon_pace" if inputs.race_distance in ("marathon", "half") else "race_pace"] = pace
    return out


def build_plan(
    inputs: PlanInputs,
    snap: Snapshot,
    rules: Mapping[str, Any] = RULES,
    *,
    what_if_runs: bool = True,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """The plan for `inputs` on `snap` as a JSON-ready dict. Raises PlanError for inputs it cannot plan from.
    The "_check" key holds the objects check_invariants() reads; plan_answer() drops it. born: the day an
    existing plan was first built (it keeps that plan's week grid, see _build_core); None for a new plan.
    history: that plan's stored version (its answer, with plan_basis under "basis"): its weeks that ended by
    today and today's sessions up to today are kept as stored and the rest is planned around them (rule 1);
    its B races up to today still count (rule 7); the merged plan is checked whole, and a rule only the kept
    days break is a warning (history_rule), not a failed invariant."""
    if inputs.goal != "race":  # 1.2.2: a fitness plan (plan_fitness: the coordinator under its own rules)
        return _planner("fitness").build(inputs, snap, rules, what_if_runs=what_if_runs, born=born, history=history)
    if multisport(inputs):
        plan_multi = _planner("multi")
        multi = plan_multi.build_multi(inputs, snap, rules, what_if_runs=what_if_runs, born=born, history=history)
        if what_if_runs and inputs.sport in WHAT_IF_SPORT_UNITS and not plan_multi.combined(inputs):
            # v4 step E: a bike or swim plan's variants (a plan of several sports gets what_if_combined in build_multi)
            multi["what_if"] = what_if_sport(inputs, snap, multi, rules, born, history)
        return multi
    rules = rules_for(rules, inputs)
    engine_inputs = inputs
    if history is not None:
        past_b = history_b_races(history, snap.today, inputs)
        if past_b:
            engine_inputs = dataclasses.replace(
                inputs, b_races=tuple(sorted(inputs.b_races + past_b, key=lambda b: b.date))
            )
    weeks, ctx = _build_core(engine_inputs, snap, rules, born, history)
    run_placed = placed_of("run", lambda s: float(s.distance))
    before = {w.start: run_placed(w) for w in weeks} if inputs.overrides else {}
    long_before = long_of(weeks, "run", lambda s: km(s.distance)) if inputs.overrides else {}
    applied, refused = apply_overrides(weeks, ctx)
    q1_strides_after_cuts(weeks, ctx)  # an applied move can make the cap drop a strides run too
    b_notes(weeks, ctx)
    # the week's km as its sessions show them (shown_km, as planned_km): km(run_placed) summed the metres first,
    # so the clause could say 0.1 km off the week's planned_km (fuzz of the warning-number checker, round 5)
    volume_after_passes(
        ctx.warnings,
        weeks,
        "run",
        run_placed,
        before,
        lambda w: f"{shown_km(s for s in w.sessions if s.counts and s.key.endswith('-run'))} of {km(w.target)} km",
        1.0,
    )
    held_after_passes(ctx.warnings, weeks, "run", lambda s: km(s.distance), long_before)
    paces = ctx.paces
    if inputs.easy_band_slowdown:
        # Stage 4 (plan_review A4): the easy and long runs keep their planned distances, only their pace band
        # (and so their minutes) is slower in the answer and the workouts; every rule above ran on the plan's bands,
        # but the long run's time cap (long_time_cap) on the slower band's slow edge.
        paces = Paces(
            ctx.paces.lt, ctx.paces.mp, rules, inputs.easy_band_slowdown, ctx.paces.anchored, ctx.paces.mp_estimate
        )
        paces.mp_label = ctx.paces.mp_label
        report_out_of_limits(paces, ctx.warnings, ctx.missing)
    week_list = [week_json(w, paces) for w in weeks]
    race_sessions_json(week_list, weeks, inputs, ctx.load, rules, run_race_minutes(inputs, snap, ctx.rules))
    echo = inputs.echo()
    summ = summary(weeks)
    real = [w for w in weeks if w.kind != "week0"]
    feas = feasibility(inputs, snap, len(real), summ["peak_km"], summ["peak_long_km"] or 0.0, km(ctx.km0), rules)
    long_check = next((c for c in feas["checks"] if c["id"] == "long_run_km"), None)
    long_cuts = sorted(
        ((op[3], op[1], op[2]) for w in real for op in w.acwr_ops.values() if op[0] == "long" and op[2] < op[1]),
        key=lambda x: x[0],
    )
    if long_check is not None and not long_check["ok"] and long_cuts:
        ctx.warnings.append(
            {
                "id": "long_run_acwr_cut",
                "dates": [d.isoformat() for d, _w, _n in long_cuts],
                "detail": f"the longest planned long run is {long_check['value']} km, under the "
                f"{long_check['limit']} km {a_an(inputs.race_distance)} plan should reach; the "
                f"ratio cap shortened long runs ("
                + ", ".join(f"{d.isoformat()} {km(was)} -> {km(now)} km" for d, was, now in long_cuts)
                + ")",
            }
        )
    acwr = acwr_answer(weeks, ctx)
    pacing = race_pacing(inputs, snap, rules, ctx.warnings)
    held = long_held(
        [w for w in weeks if not w.history],
        "run",
        "km",
        lambda m: f"{km(m)} km",
        lambda x: float(x.distance),
        lambda w: float(w.target),
        run_long_limits(ctx),
        int(rules["long_held_weeks"]),
        100.0,
    )
    if held is not None:
        ctx.warnings.append(held)
    ctx.warnings.extend(blocked_run_warning(weeks))
    ctx.warnings.extend(calendar_warnings(snap.fixed, weeks, inputs, ctx.windows, snap.today))
    drop_unused_band_warnings(weeks, ctx.warnings)
    note_missing_load(ctx.load, ctx.missing)
    plan: Dict[str, Any] = {
        "kind": "training_plan",
        "rules_version": RULES_VERSION,
        "race": race_block(inputs, paces),
        "b_races": b_races_answer(ctx.windows),
        "start": {
            "km0": km(ctx.km0),
            "longest_run_8w_km": km(ctx.longest) if snap.longest_run_8w_m else None,
            "lt_pace": pace_text(snap.lt_speed_mps) if snap.lt_speed_mps else None,
        },
        "summary": summ,
        "weeks": week_list,
        "warnings": _dedupe(ctx.warnings),
        "feasibility": feas,
        "missing": sorted(set(ctx.missing)),
        "overrides": {"applied": applied, "refused": refused},
        "acwr": acwr,
        "inputs": echo,
        "content_hash": content_hash(RULES_VERSION, echo, week_list),
        "_check": {"weeks": weeks, "ctx": ctx},
    }
    if pacing is not None:
        plan["race_pacing"] = pacing
    kept: List[Dict[str, Any]] = []
    if history is None:
        inv = check_invariants(plan, rules)
    else:
        inv, kept = merged_invariants(plan, rules)
    plan["invariants"] = invariants_answer(inv)
    if kept:
        plan["invariants"]["history"] = kept
        plan["warnings"] = _dedupe(
            plan["warnings"]
            + [
                {
                    "id": "history_rule",
                    "dates": [],
                    "detail": f"{k['id']}: {k['detail']} (days up to today, kept as "
                    f"they were; the days after them keep the rule)",
                }
                for k in kept
            ]
        )
    if what_if_runs:
        plan["what_if"] = what_if(inputs, snap, plan, rules, born, history)
    return plan


def merged_invariants(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """A rebuilt plan's invariants (rule 1), checked on the whole merged plan: (check_invariants' list, the
    problems only the days up to today cause). A problem the kept days have on their own (the plan cut at
    today: the same text) is history, a warning; any other one is a failure, so the days planned after today
    keep every rule against the kept ones. Rule 4's easy share of today's week is history when the kept days
    alone already miss it and the days after today add no quality session."""
    out: List[Dict[str, Any]] = []
    kept: List[Dict[str, Any]] = []
    for i, new, history in _classified(plan, rules):
        entry = {k: v for k, v in i.items() if k != "problems"}
        if i.get("problems"):
            entry.update(ok=not new, detail="; ".join(new[:5]))
        out.append(entry)
        if history:
            kept.append({"id": i["id"], "detail": "; ".join(history[:5])})
    return out, kept


def _classified(plan: Mapping[str, Any], rules: Mapping[str, Any]) -> List[Tuple[Dict[str, Any], List[str], List[str]]]:
    """merged_invariants' split: (_invariant_problems' entry, its new problems, its history problems)."""
    weeks: List[Week] = plan["_check"]["weeks"]
    ctx: Context = plan["_check"]["ctx"]
    today = ctx.snapshot.today
    cut = [
        dataclasses.replace(w, sessions=[s for s in w.sessions if s.date <= today]) for w in weeks if w.start <= today
    ]
    before = {
        i["id"]: set(i.get("problems") or [])
        for i in _invariant_problems({"_check": {"weeks": cut, "ctx": ctx}}, rules)
    }
    added_quality = {w.number for w in weeks for s in w.sessions if s.date > today and s.role in QUALITY_ROLES}

    def old(rule: str, problem: str) -> bool:
        if problem in before.get(rule, set()):
            return True
        if rule != "easy_share" or not problem.startswith("week ") or ":" not in problem:
            return False
        subject = problem.split(":", 1)[0]
        number = subject.split(" ", 1)[1]
        return (
            number.isdigit()
            and int(number) not in added_quality
            and any(p.split(":", 1)[0] == subject for p in before.get(rule, set()))
        )

    out: List[Tuple[Dict[str, Any], List[str], List[str]]] = []
    for i in _invariant_problems(plan, rules):
        problems = list(i.get("problems") or [])
        history = [p for p in problems if old(i["id"], p)]
        out.append((i, [p for p in problems if p not in history], history))
    return out


def run_long_limits(ctx: Context) -> List[Tuple[Optional[float], str]]:
    """The fixed limits of a long run, (metres or None, the words for it), in the order long_held names them."""
    t_cap = long_time_cap(ctx.paces, ctx.rules, ctx.inputs.easy_band_slowdown)
    floor = float(long_floor(ctx))
    return [
        (
            float(max_long_m(ctx)),
            (f"the longest long run the race distance and max_long_km allow ({km(max_long_m(ctx))} km)")
            if has_race(ctx.rules)
            else f"the longest long run a fitness plan and max_long_km allow ({km(max_long_m(ctx))} km)",
        ),
        (
            float(t_cap) if t_cap is not None else None,
            f"the long run's {hms(int(ctx.rules['long_max_s']))[:-3]} cap at the long-run pace "
            f"({km(t_cap) if t_cap is not None else 0} km)",
        ),
        (
            floor,
            f"what the race's run leg needs ({km(floor)} km)"
            if ctx.long_need is not None and floor < float(ctx.longest) - EPS_M
            else f"your longest run of the last {ctx.rules['history_weeks']} weeks ({km(ctx.longest)} km): a long run "
            f"is never shorter than it while the week allows it",
        ),
    ]


def long_share_warning(weeks: Sequence[Week], ctx: Context) -> Optional[Dict[str, Any]]:
    """D-long: a triathlon's run (ctx.long_share_max) whose normal week places its long run over that share of the
    km it placed (the cap reads the week's target: a week that places fewer runs than its km need, its other
    days held by the other sports' sessions, calendar sessions or rest days), the warning long_run_share, or
    None."""
    if ctx.long_share_max is None:
        return None
    most = max(ctx.inputs.long_share, ctx.long_share_max)
    over: List[Tuple[Week, float, float]] = []
    for w in weeks:
        if w.kind != "normal" or w.history:
            continue
        runs = [s for s in w.sessions if s.sport == "run" and s.counts]
        longs = [float(s.distance) for s in runs if s.role == "long"]
        total = math.fsum(float(s.distance) for s in runs)
        if longs and total > 0 and longs[0] > most * total + 300.0:
            over.append((w, longs[0], total))
    if not over:
        return None
    return {
        "id": "long_run_share",
        "dates": [w.start.isoformat() for w, _l, _t in over],
        "detail": (
            f"{len(over)} week(s) have a long run over {most:g} of the week's run km: the week places fewer runs than "
            f"its km need (its other days hold two sessions, a calendar session or a rest day), and the long run is "
            f"sized from the week's target ("
            + "; ".join(f"week {w.number} {km(lg)} of {km(t)} km" for w, lg, t in over[:5])
            + (f" and {len(over) - 5} more" if len(over) > 5 else "")
            + ")"
        ),
    }


def long_held(
    weeks: Sequence[Week],
    sport: str,
    noun: str,
    fmt: Callable[[float], str],
    measure: Callable[[Session], float],
    target_of: Callable[[Week], float],
    limits: Sequence[Tuple[Optional[float], str]],
    least: int,
    tol: float,
    kind_of: Optional[Callable[[Week], str]] = None,
) -> Optional[Dict[str, Any]]:
    """D-long (owner's Claude-app test, 2a/2c): the warning long_held when `sport`'s long session is the same
    (as `fmt` shows it) in `least` or more normal weeks in a row (kind_of: the week's kind on the sport's own
    grid; a deload, taper or B week between them neither breaks nor counts; a normal week without one does), or
    None. It names what holds each such run: the first of `limits` the long session sits at (at it or under it
    by less than `tol`, the session's rounding), else the week's
    volume when that is the same in all of them (the peak ceiling or the ramp: the long session is its share),
    else the share of a week growing by less than the long session's step."""
    kind = kind_of or (lambda w: w.kind)
    runs: List[List[Tuple[Week, float]]] = []
    cur: List[Tuple[Week, float]] = []
    for w in weeks:
        if kind(w) != "normal":
            continue
        longs = [x for x in w.sessions if x.sport == sport and x.role == "long"]
        v = measure(longs[0]) if longs else None
        if v is not None and cur and fmt(cur[-1][1]) == fmt(v):
            cur.append((w, v))
            continue
        if len(cur) >= least:
            runs.append(cur)
        cur = [(w, v)] if v is not None else []
    if len(cur) >= least:
        runs.append(cur)
    if not runs:
        return None
    parts = []
    for run in runs:
        v = run[0][1]
        why = next((text for lim, text in limits if lim is not None and -1e-6 <= lim - v < tol), None)
        if why is None:
            sizes = {fmt(target_of(w)) for w, _v in run}
            one = noun == "ride time"  # the verb's number
            why = (
                f"the week's {noun} {'holds' if one else 'hold'} at {sizes.pop()} in those weeks (the peak "
                f"ceiling or the ramp), and the long session is its share of them"
                if len(sizes) == 1
                else f"its share of weeks whose {noun} {'grows' if one else 'grow'} too little for the next step"
            )
        parts.append(
            f"{fmt(v)} in {len(run)} normal weeks in a row (weeks {run[0][0].number} to {run[-1][0].number}): {why}"
        )
    name = {"run": "long run", "bike": "long ride", "swim": "long swim"}.get(sport, f"long {sport} session")
    return {
        "id": "long_held",
        "dates": [w.start.isoformat() for run in runs for w, _v in run],
        "detail": f"the {name} holds at " + "; at ".join(parts),
    }


def drop_unused_band_warnings(weeks: Sequence[Week], warnings: List[Dict[str, Any]]) -> None:
    """Leave out threshold_anchor_conflict when no planned run has a step in the threshold band (owner's second
    live test: a 5K with quality_per_week 0 warned that a band no session uses was narrowed)."""
    if any(st.band == "threshold" for w in weeks for s in w.sessions if s.is_run for st in _leaves(s.steps)):
        return
    warnings[:] = [x for x in warnings if x.get("id") != "threshold_anchor_conflict"]


def _dedupe(warnings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for w in warnings:
        if w not in out:
            out.append(w)
    return out


def plan_answer(plan: Mapping[str, Any]) -> Dict[str, Any]:
    """The plan without its internal "_check" objects (deep-copied, JSON-ready)."""
    return {k: copy.deepcopy(v) for k, v in plan.items() if k != "_check"}


# --- what-if (Engine v1 item 10) ------------------------------------------------------------------------------


def what_if_goal_delta(inputs: PlanInputs, rules: Mapping[str, Any] = RULES) -> Tuple[int, Tuple[str, str]]:
    """The goal variants' delta (s) and their names: a marathon or half 5 min (goal_minus_5min, goal_plus_5min); a
    5K, 10K or custom race goal_delta_share of the goal, rounded to goal_delta_round_s and at least that
    (goal_minus_5pct, goal_plus_5pct)."""
    w = rules["what_if"]
    if inputs.race_distance in ("half", "marathon") or not inputs.goal_time_s:
        return int(w["goal_delta_s"]), ("goal_minus_5min", "goal_plus_5min")
    step = int(w["goal_delta_round_s"])
    delta = max(step, int(round(inputs.goal_time_s * float(w["goal_delta_share"]) / step)) * step)
    pct = round(float(w["goal_delta_share"]) * 100)
    return delta, (f"goal_minus_{pct}pct", f"goal_plus_{pct}pct")


def what_if(
    inputs: PlanInputs,
    snap: Snapshot,
    base: Mapping[str, Any],
    rules: Mapping[str, Any] = RULES,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    variants: List[Tuple[str, PlanInputs]] = []
    delta, names = what_if_goal_delta(inputs, rules)
    if inputs.goal_time_s:
        lo, hi = goal_bounds(inputs, rules)
        for sign, name in zip((-1, 1), names):
            g = inputs.goal_time_s + sign * delta
            if lo <= g <= hi:
                variants.append((name, dataclasses.replace(inputs, goal_time_s=g)))
    for share in rules["what_if"]["long_shares"]:
        variants.append((f"long_share_{share:.2f}", dataclasses.replace(inputs, long_share=float(share))))
    base_ids = {w["id"] for w in base["warnings"]}
    out = []
    for name, var in variants:
        other = build_plan(var, snap, rules, what_if_runs=False, born=born, history=history)
        ids = {w["id"] for w in other["warnings"]}
        bs, os_ = base["summary"], other["summary"]
        out.append(
            {
                "variant": name,
                "goal_time": hms(var.goal_time_s) if var.goal_time_s else None,
                "long_share": var.long_share,
                "peak_km": os_["peak_km"],
                "peak_long_km": os_["peak_long_km"],
                "delta_peak_km": round((os_["peak_km"] or 0) - (bs["peak_km"] or 0), 1),
                "delta_peak_long_km": round((os_["peak_long_km"] or 0) - (bs["peak_long_km"] or 0), 1),
                "verdict": other["feasibility"]["verdict"],
                **checks_changed(base, other),
                "warnings_added": sorted(ids - base_ids),
                "warnings_removed": sorted(base_ids - ids),
                "invariants_ok": other["invariants"]["ok"],
            }
        )
    return out


def checks_changed(base: Mapping[str, Any], other: Mapping[str, Any]) -> Dict[str, List[str]]:
    """A what-if variant's feasibility checks against the base plan's (app test 7e: a variant turned the verdict
    ambitious with nothing to say why): checks_failed, the ids of the checks the base passes and the variant
    fails; checks_passed, the other way round. Each id with its sport ("bike.peak_min") in a plan of several
    sports, as the checks carry it."""

    def ok(plan: Mapping[str, Any]) -> Dict[str, bool]:
        return {
            (f"{c['sport']}.{c['id']}" if c.get("sport") else str(c["id"])): bool(c.get("ok"))
            for c in (plan.get("feasibility") or {}).get("checks") or []
        }

    b, o = ok(base), ok(other)
    return {
        "checks_failed": sorted(k for k, v in o.items() if not v and b.get(k, True)),
        "checks_passed": sorted(k for k, v in o.items() if v and not b.get(k, True)),
    }


def what_if_unchanged(base: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """1.2: True when a what-if variant's plan changes nothing the athlete would see: the same weeks, session for
    session, the same verdict and the same warnings. Such a variant is left out of a bike, swim or multisport
    plan's what_if (the run plan's variants are unchanged, rules v1)."""
    return (
        other["weeks"] == base["weeks"]
        and other["feasibility"]["verdict"] == base["feasibility"]["verdict"]
        and {w["id"] for w in other["warnings"]} == {w["id"] for w in base["warnings"]}
    )


# --- what-if for a bike or swim A race (v4 step E) -------------------------------------------------------------
#
# The run's variants are its goal +-5 min (5% for a 5K, 10K or custom race) and a long-run share of 0.35 and 0.45.
# A bike or swim plan takes no long_share (its long session's share is a fixed rule of its sport), so its variants
# are the goal +-5% (the goal is the event's duration, as for a custom run) when a goal is given, and one quality
# session a week fewer and one more (bike_quality, swim_quality: 0 to 2). Each variant is the whole plan built
# again with that one input changed; one the planner refuses (PlanError) is left out, and so is one whose plan is the
# base plan again (what_if_unchanged, 1.2). Volume in the sport's unit: minutes for a ride, metres for a swim.

WHAT_IF_SPORT_UNITS: Dict[str, Tuple[str, str, str]] = {
    "bike": ("min", "peak_min", "peak_long_min"),
    "swim": ("m", "peak_m", "peak_long_m"),
}


def _sport_goal_bounds(inputs: PlanInputs) -> Tuple[int, int]:
    if inputs.sport == "swim":
        return _planner("swim").goal_bounds(inputs)
    lo, hi = (int(x) for x in _planner("bike").RULES["event_s"])
    return lo, hi


def _sport_quality(inputs: PlanInputs) -> Tuple[str, int]:
    if inputs.sport == "swim":
        return "swim_quality", int(inputs.swim_quality)
    return "bike_quality", int(_planner("ride").bike_quality(inputs))


def what_if_sport(
    inputs: PlanInputs,
    snap: Snapshot,
    base: Mapping[str, Any],
    rules: Mapping[str, Any] = RULES,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """A bike or swim plan's what-if variants: [{variant, goal_time, quality, unit, peak, peak_long, delta_peak,
    delta_peak_long, verdict, checks_failed, checks_passed, warnings_added, warnings_removed, invariants_ok}]."""
    unit, peak_key, long_key = WHAT_IF_SPORT_UNITS[inputs.sport]
    variants: List[Tuple[str, PlanInputs]] = []
    delta, names = what_if_goal_delta(inputs, rules)
    if inputs.goal_time_s:
        lo, hi = _sport_goal_bounds(inputs)
        for sign, name in zip((-1, 1), names):
            g = inputs.goal_time_s + sign * delta
            if lo <= g <= hi:
                variants.append((name, dataclasses.replace(inputs, goal_time_s=g)))
    field, quality = _sport_quality(inputs)
    for n in (quality - 1, quality + 1):
        if 0 <= n <= 2:
            var = (
                dataclasses.replace(inputs, swim_quality=n)
                if field == "swim_quality"
                else dataclasses.replace(inputs, bike_quality=n)
            )
            variants.append((f"{field}_{n}", var))
    base_ids = {w["id"] for w in base["warnings"]}
    bs = base["summary"]
    out = []
    for name, var in variants:
        try:
            other = build_plan(var, snap, rules, what_if_runs=False, born=born, history=history)
        except PlanError:
            continue
        if what_if_unchanged(base, other):
            continue
        ids = {w["id"] for w in other["warnings"]}
        os_ = other["summary"]
        out.append(
            {
                "variant": name,
                "goal_time": hms(var.goal_time_s) if var.goal_time_s else None,
                "quality": _sport_quality(var)[1],
                "unit": unit,
                "peak": os_.get(peak_key),
                "peak_long": os_.get(long_key),
                "delta_peak": round(float(os_.get(peak_key) or 0) - float(bs.get(peak_key) or 0), 1),
                "delta_peak_long": round(float(os_.get(long_key) or 0) - float(bs.get(long_key) or 0), 1),
                "verdict": other["feasibility"]["verdict"],
                **checks_changed(base, other),
                "warnings_added": sorted(ids - base_ids),
                "warnings_removed": sorted(base_ids - ids),
                "invariants_ok": other["invariants"]["ok"],
            }
        )
    return out


# --- assess (plan_assess) --------------------------------------------------------------------------------------


def assess(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any] = RULES) -> Dict[str, Any]:
    """plan_assess' numbers: the history, the start values and the feasibility of the goal (with the peak
    and longest run the engine would plan), and what is missing."""
    if inputs.goal != "race":  # 1.2.2: a fitness plan (plan_fitness)
        return _planner("fitness").assess(inputs, snap, rules)
    if multisport(inputs):
        return _planner("multi").assess_multi(inputs, snap, rules)
    check_inputs(inputs)
    weeks_m = list(snap.week_m)
    recent = weeks_m[-int(rules["km0_weeks"]) :]
    km0 = km(sum(recent) / len(recent)) if recent and sum(recent) > 0 else None
    peak = longest = None
    n: Optional[int] = None
    missing: List[str] = []
    try:
        plan = build_plan(inputs, snap, rules, what_if_runs=False)
        peak, longest = plan["summary"]["peak_km"], plan["summary"]["peak_long_km"]
        n = int(plan["summary"]["weeks"] or 0)
        missing = list(plan["missing"])
    except PlanError as exc:
        missing.append(f"plan: {exc}")
        first = week1_start(snap.today)
        if inputs.race_date > first:
            n = (monday(inputs.race_date) - first).days // 7 + 1
    feas = feasibility(inputs, snap, n, peak, (longest or 0.0) if peak is not None else None, km0, rules)
    pred = race_prediction(inputs, snap)
    if snap.vo2max is None:  # live test A17: answered as null, and not listed missing
        missing.append("vo2max")
    return {
        "kind": "plan_assessment",
        "rules_version": RULES_VERSION,
        "race": race_block(inputs),
        "weeks_to_race": n,
        "history": [{"km": km(m), "runs": r} for m, r in zip(weeks_m, snap.week_runs)],
        "avg_km_4w": km0,
        "longest_run_8w_km": km(snap.longest_run_8w_m) if snap.longest_run_8w_m else None,
        "lt_speed_mps": round(snap.lt_speed_mps, 3) if snap.lt_speed_mps else None,
        "lt_pace": pace_text(snap.lt_speed_mps) if snap.lt_speed_mps else None,
        "vo2max": snap.vo2max,
        "prediction": hms(pred) if pred else None,
        "prediction_s": pred,
        "acwr": snap.acwr,
        "projected_peak_km": peak,
        "projected_long_km": longest,
        "feasibility": feas,
        "missing": sorted(set(missing + feas["missing"])),
    }


# --- selfcheck -------------------------------------------------------------------------------------------------


def sample_loads(
    today: dt.date,
    week_m: Sequence[float],
    *,
    garmin_gap: float = 0.03,
    run_lpm: float = 1.6,
    bike_min: float = 90.0,
    swim_min: float = 45.0,
    rules: Mapping[str, Any] = RULES,
) -> Tuple[Tuple[ActivityLoad, ...], Tuple[GarminLoad, ...]]:
    """Representative recorded loads for the full weeks before today's (oldest first in week_m): runs on
    Tue, Wed, Thu, Sat and a long run on Sunday (35%) at 3.0 m/s, a ride on Monday and a swim on Friday; and
    Garmin's acute/chronic on the check days, the model's ratio raised by garmin_gap. Test and selfcheck data."""
    acts: List[ActivityLoad] = []
    first = monday(today) - dt.timedelta(days=7 * len(week_m))
    for i, m in enumerate(week_m):
        start = first + dt.timedelta(days=7 * i)
        shares = ((1, 0.1625), (2, 0.1625), (3, 0.1625), (5, 0.1625), (6, 0.35))
        for offset, share in shares:
            meters = Meters(float(m) * share)
            secs = Seconds(meters / 3.0)
            acts.append(
                ActivityLoad(start + dt.timedelta(days=offset), "run", secs, round(secs / 60 * run_lpm, 1), meters)
            )
        if bike_min:
            acts.append(ActivityLoad(start, "bike", Seconds(bike_min * 60), round(bike_min * 1.1, 1)))
        if swim_min:
            acts.append(
                ActivityLoad(start + dt.timedelta(days=4), "swim", Seconds(swim_min * 60), round(swim_min * 0.9, 1))
            )
    daily: Dict[dt.date, float] = {}
    for a in acts:
        daily[a.date] = daily.get(a.date, 0.0) + a.load
    garmin = []
    for back in rules["acwr"]["check_days_ago"]:
        day = today - dt.timedelta(days=int(back))
        acute = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(7))
        chronic = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(28)) / 4
        if chronic > 0:
            garmin.append(GarminLoad(day, round(acute + garmin_gap * chronic, 1), round(chronic, 1)))
    return tuple(acts), tuple(garmin)


def sample_snapshot(today: dt.date = dt.date(2027, 11, 24)) -> Snapshot:
    weeks = tuple(Meters(m) for m in (36000.0, 41000.0, 38000.0, 44000.0, 39000.0, 42000.0, 37000.0, 42000.0))
    acts, garmin = sample_loads(today, weeks)
    return Snapshot(
        today=today,
        week_m=weeks,
        week_runs=(4, 5, 4, 5, 4, 5, 4, 5),
        longest_run_8w_m=Meters(19600.0),
        lt_speed_mps=MetersPerSecond(3.55),
        prediction_s=(("marathon", 3 * 3600 + 57 * 60), ("half", 3600 + 53 * 60)),
        activity_load=acts,
        garmin_load=garmin,
    )


def selfcheck() -> None:
    """A sample plan (marathon with a B race) builds, is deterministic and passes every invariant."""
    inputs = PlanInputs(
        race_date=dt.date(2028, 2, 25),
        goal_time_s=3 * 3600 + 52 * 60,
        b_races=(BRace(dt.date(2028, 1, 28), "tri_half"),),
    )
    a = build_plan(inputs, sample_snapshot(), what_if_runs=False)
    b = build_plan(inputs, sample_snapshot(), what_if_runs=False)
    if a["content_hash"] != b["content_hash"]:
        raise RuntimeError("plan_engine: the same inputs gave two plans")
    if not a["invariants"]["ok"]:
        raise RuntimeError(
            "plan_engine: the sample plan fails " + ", ".join(i["id"] for i in a["invariants"]["failed"])
        )
