"""The plan's inputs (plan_engine): BRace, Override, PlanInputs, FixedSession, the loads, Course and Snapshot.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, Optional, Tuple

from plan_engine.rules import DISTANCES, Meters, MetersPerSecond, RULES, Seconds, WEEKDAYS
from plan_engine.planners import _planner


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
