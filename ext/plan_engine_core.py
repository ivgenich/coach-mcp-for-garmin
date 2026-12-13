"""The plan engine's base (plan_engine, rules v7): units, RULES, the inputs and the snapshot, steps and sessions,
and the one entry to the other planners (_planner).

Pure and standard library only. plan_engine re-exports every name here; the rules are in plan_engine's docstring
and docs/training-plan.md.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterable,
    List,
    Literal,
    Mapping,
    NewType,
    Optional,
    Protocol,
    Tuple,
    overload,
)

import plan_sports

if TYPE_CHECKING:
    from plan_engine_weeks import BWindow, Context, Week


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


def long_run_weekday(inputs: PlanInputs) -> int:
    """Rule 6: the weekday the long runs go on. The long-run day, or, when it is a rest day or not a run day,
    the run day nearest to it within the week (the later of two equally near)."""
    run_days = set(inputs.run_days) - set(inputs.rest_days)
    if inputs.long_run_day in run_days or not run_days:
        return inputs.long_run_day
    return min(run_days, key=lambda d: (abs(d - inputs.long_run_day), -d))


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


def hms(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def mp_label(inputs: PlanInputs) -> str:
    """How a plan's structure text names its "mp" band (Paces.mp_label): "mp" (marathon pace) for a race of the
    marathon's length (the preset, or a custom race of 42.195 km, which plans as the preset does), "race pace" for
    any other (a half's, 10K's, 5K's, custom race's or shorter triathlon run's race-pace steps and sessions are at
    that race's own pace)."""
    return "mp" if abs(float(inputs.race_m) - float(DISTANCES["marathon"])) < 0.5 else "race pace"
