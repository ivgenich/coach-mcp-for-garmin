"""Triathlon pieces of plan rules v7 (since v4 step D, 1.2.0), pure and standard library only.

Step D of release 1.2.0 plans a triathlon A race. This module holds its self-contained parts, which the
coordinator (plan_multi) and the tools call; nothing here reads Garmin or writes anything:

- the presets (RULES["triathlon"]["presets"], TRI_PRESETS): each one's legs, time share per sport and peak
  hours a week;
- custom legs ("1.9,90,21.1", km: swim, bike, run): parse_legs, validate_legs;
- a race-time estimate (race_estimate, estimate_race_s) with documented fallbacks for a missing speed, and
  nearest_preset, the preset a custom race follows;
- the peak volume split per sport (split_peak);
- the brick run's length (brick_run) and its checker (brick_problems, brick_ok);
- the week layout search (week_layout_candidates): the days of the long sessions, the quality sessions of each
  sport and the brick, under the rest days, the allowed days, at most 2 sessions a day, at most 1 hard session a
  day (a brick is one) and the hard-day spacing of decision D5 (with long_pair, a triathlon's long ride and long
  run may be on adjacent days, its only exception). It is bounded, deterministic and measured
  (test_plan_tri.LayoutSpeed); layout_problems re-checks a layout independently.

Numbers and their sources: the presets' legs are the standard triathlon distances (sprint, olympic, Ironman
70.3, Ironman); the time shares and peak hours are the approved plan's ("Volume model: triathlon presets"); the
fallback speeds, transitions, leg bounds and brick minutes are this module's, each documented where it is set.

Weekdays are indexes 0 (Monday) to 6 (Sunday), as plan_engine.WEEKDAYS. Units: Meters, Seconds and
MetersPerSecond are plan_engine's NewTypes.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

import plan_sports
from plan_engine import WEEKDAYS, Meters, MetersPerSecond, Seconds, hms

TRI_SPORTS: Tuple[str, ...] = ("swim", "bike", "run")   # the race's order; shares and legs follow it

RULES: Dict[str, Any] = {
    "triathlon": {
        # legs: the standard distances in metres (swim, bike, run). share: the share of the weekly training time
        # per sport (swim, bike, run) at peak; peak_hours: the most hours a week the plan builds to. Shares and
        # hours: the approved plan's table ("Volume model: triathlon presets").
        "presets": {
            "sprint": {"legs": [750.0, 20000.0, 5000.0], "share": [0.20, 0.45, 0.35], "peak_hours": 7.0},
            "olympic": {"legs": [1500.0, 40000.0, 10000.0], "share": [0.20, 0.45, 0.35], "peak_hours": 9.0},
            "70.3": {"legs": [1900.0, 90000.0, 21100.0], "share": [0.15, 0.50, 0.35], "peak_hours": 11.0},
            "full": {"legs": [3800.0, 180000.0, 42200.0], "share": [0.15, 0.55, 0.30], "peak_hours": 14.0},
        },
        # Custom legs accepted, in metres (inclusive). Swim: from a 200 m pool super-sprint to 5 km (above a full
        # distance's 3.8 km with room for a long course; a 10 km swim is not a triathlon this plans). Bike: 5 km
        # to 200 km (a full distance's 180 km with room). Run: 1 km to 42.2 km (the marathon, as the full preset
        # rounds it; ultras are refused, as for run plans, step A).
        "leg_bounds_m": {"swim": [200.0, 5000.0], "bike": [5000.0, 200000.0], "run": [1000.0, 42200.0]},
        # race_estimate's fallbacks for a missing (None, zero, negative or not finite) input. They are this
        # module's assumptions for a mid-pack age-group athlete, not measured medians: swim 2:10 per 100 m, bike
        # 28.8 km/h, run off the bike 5:45 per km, transitions T1 + T2 together 5 minutes.
        "fallback": {"swim_pace_s_per_100m": 130.0, "bike_mps": 8.0, "run_mps": 1000.0 / 345.0,
                     "transitions_s": 300.0},
        # brick_run minutes: build weeks from `build_min` growing by `step_min` a week to `build_max_min`; peak
        # weeks up to `peak_max_min` (45) for 70.3 and full, else `build_max_min` (30). The plan's numbers
        # ("Bricks": 15-30 min, up to 45 min in peak weeks for 70.3 and full); the 5-minute step is this module's.
        # 70.3 and full (owner's Claude-app test, 2d): after 30 min the build's brick run grows `step_min` every
        # `build_long_every` build weeks up to `peak_max_min`, and a peak week never runs less than the build's last
        "brick": {"build_min": 15, "step_min": 5, "build_max_min": 30, "peak_max_min": 45, "build_long_every": 2,
                  "long_peak_presets": ["70.3", "full"], "phases": ["build", "peak"]},
        # week_layout_candidates: at most this many search nodes (placements tried), then no_week_layout; at most
        # this many sessions a day (fixed ones included), quality sessions a sport a week.
        "layout": {"max_nodes": 20000, "max_sessions_per_day": 2, "max_quality_per_sport": 3},
    },
}

_TRI: Dict[str, Any] = RULES["triathlon"]
NO_WEEK_LAYOUT = "no_week_layout"


class TriInputError(ValueError):
    """A bad triathlon argument; str() is a fixed detail without the value (the tools answer "Invalid input:
    <detail>")."""


@dataclasses.dataclass(frozen=True)
class Legs:
    swim_m: Meters
    bike_m: Meters
    run_m: Meters

    def of(self, sport: str) -> Meters:
        return {"swim": self.swim_m, "bike": self.bike_m, "run": self.run_m}[sport]


@dataclasses.dataclass(frozen=True)
class TriPreset:
    name: str
    legs: Legs
    share: Mapping[str, float]   # swim, bike, run; sums to 1
    peak_hours: float


def _preset(name: str, raw: Mapping[str, Any]) -> TriPreset:
    swim, bike, run = (float(x) for x in raw["legs"])
    return TriPreset(name, Legs(Meters(swim), Meters(bike), Meters(run)),
                     dict(zip(TRI_SPORTS, (float(x) for x in raw["share"]))), float(raw["peak_hours"]))


# In order of length; nearest_preset breaks a tie toward the earlier (shorter) one.
TRI_PRESETS: Dict[str, TriPreset] = {name: _preset(name, raw) for name, raw in _TRI["presets"].items()}
PRESET_NAMES: Tuple[str, ...] = tuple(TRI_PRESETS)


def preset(name: str) -> TriPreset:
    """The preset `name`; TriInputError for another name."""
    found = TRI_PRESETS.get(name)
    if found is None:
        raise TriInputError("tri_preset must be sprint, olympic, 70.3 or full")
    return found


# --- legs ------------------------------------------------------------------------------------------------------

_LEGS_TEXT = "legs must be three distances in km, swim,bike,run, for example 1.9,90,21.1"


def validate_legs(legs: Legs) -> Legs:
    """`legs` when every leg is a finite distance within RULES leg_bounds_m; else TriInputError naming the leg
    and its bounds (never the value)."""
    for sport in TRI_SPORTS:
        lo, hi = (float(x) for x in _TRI["leg_bounds_m"][sport])
        value = float(legs.of(sport))
        if not math.isfinite(value) or not lo <= value <= hi:
            raise TriInputError(f"the {sport} leg must be from {lo / 1000:g} to {hi / 1000:g} km")
    return legs


def legs_json(legs: Legs) -> Dict[str, Any]:
    """The legs as the answer shows them (the race block of a plan and of plan_assess): the swim in whole metres,
    the bike and run in km (1.2.0 app test: a sprint's 750 m swim read 0.8 km when every leg was in km)."""
    return {"swim_m": int(round(float(legs.swim_m))), "bike_km": round(float(legs.bike_m) / 1000.0, 1),
            "run_km": round(float(legs.run_m) / 1000.0, 1)}


def legs_text(legs: Legs) -> str:
    """The legs as text, the swim in metres: "swim 750 m, bike 20.0 km, run 5.0 km" (the race session)."""
    j = legs_json(legs)
    return f"swim {j['swim_m']} m, bike {j['bike_km']} km, run {j['run_km']} km"


def parse_legs(text: str) -> Legs:
    """Custom legs from "swim,bike,run" in km (spaces allowed, for example "1.9, 90, 21.1"), validated
    (validate_legs). TriInputError with a fixed text otherwise."""
    if not isinstance(text, str) or len(text) > 64:
        raise TriInputError(_LEGS_TEXT)
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 3 or any(not p for p in parts):
        raise TriInputError(_LEGS_TEXT)
    values: List[float] = []
    for p in parts:
        if not all(c.isdigit() or c == "." for c in p):   # no sign, exponent, "nan" or "inf"
            raise TriInputError(_LEGS_TEXT)
        try:
            values.append(float(p))
        except ValueError:
            raise TriInputError(_LEGS_TEXT) from None
    swim, bike, run = (round(v * 1000.0, 1) for v in values)   # 1.001 km is 1001.0 m, not 1000.9999999999999
    return validate_legs(Legs(Meters(swim), Meters(bike), Meters(run)))


# --- race time -------------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class RaceEstimate:
    total_s: Seconds
    swim_s: Seconds
    bike_s: Seconds
    run_s: Seconds
    transitions_s: Seconds
    fallbacks: Tuple[str, ...]   # the inputs that took RULES fallback values, in argument order


def _or_fallback(value: Optional[float], name: str) -> float:
    """`value` when it is a positive finite number, else RULES fallback `name`."""
    if value is not None and math.isfinite(value) and value > 0:
        return float(value)
    return float(_TRI["fallback"][name])


def race_estimate(legs: Legs, swim_pace_s_per_100m: Optional[float] = None,
                  bike_mps: Optional[MetersPerSecond] = None, run_mps: Optional[MetersPerSecond] = None,
                  transitions: Optional[Seconds] = None) -> RaceEstimate:
    """The race time of `legs`: swim distance at the swim pace, bike and run distances at their speeds, plus the
    transitions (T1 + T2 together). A missing input (None, zero, negative or not finite; transitions: None,
    negative or not finite, 0 is kept) takes its RULES fallback and is named in `fallbacks`."""
    fb = _TRI["fallback"]
    used: List[str] = []

    def pick(name: str, value: Optional[float], allow_zero: bool = False) -> float:
        if value is not None and math.isfinite(value) and (value > 0 or (allow_zero and value == 0)):
            return float(value)
        used.append(name)
        return float(fb[name])

    pace = pick("swim_pace_s_per_100m", swim_pace_s_per_100m)
    bike = pick("bike_mps", bike_mps)
    run = pick("run_mps", run_mps)
    trans = pick("transitions_s", transitions, allow_zero=True)
    swim_s = float(legs.swim_m) / 100.0 * pace
    bike_s = float(legs.bike_m) / bike
    run_s = float(legs.run_m) / run
    return RaceEstimate(Seconds(swim_s + bike_s + run_s + trans), Seconds(swim_s), Seconds(bike_s),
                        Seconds(run_s), Seconds(trans), tuple(used))


def estimate_text(legs: Legs, est: RaceEstimate) -> str:
    """race_estimate's answer as the plan's assumption text, naming every speed it used and where it came from:
    "the race takes about 1:33:11: swim 2:00/100 m, bike 27.0 km/h and run 5:45/km from the recent activities;
    transitions 5 min assumed". A sport with no recorded activity with a distance takes this module's fallback,
    named as assumed. 1.2.0 app test: the text said "with assumed speeds (transitions 5 min)" and named no speed;
    with a fallback it named the fallback but never the recorded speeds beside it."""
    def mmss(seconds: float) -> str:
        s = int(round(seconds))
        return f"{s // 60}:{s % 60:02d}"

    def listed(items: List[str]) -> str:
        return (", ".join(items[:-1]) + " and " if len(items) > 1 else "") + items[-1]

    named = (("swim_pace_s_per_100m", f"swim {mmss(float(est.swim_s) / (float(legs.swim_m) / 100.0))}/100 m"),
             ("bike_mps", f"bike {round(float(legs.bike_m) / float(est.bike_s) * 3.6, 1)} km/h"),
             ("run_mps", f"run {mmss(float(est.run_s) / (float(legs.run_m) / 1000.0))}/km"))
    recorded = [text for name, text in named if name not in est.fallbacks]
    assumed = [text for name, text in named if name in est.fallbacks]
    parts = []
    if recorded:
        parts.append(f"{listed(recorded)} from the recent activities")
    if assumed:
        parts.append(f"{listed(assumed)} assumed, with no recorded activity of the sport")
    parts.append(f"transitions {int(round(float(est.transitions_s) / 60.0))} min"
                 + (" assumed" if "transitions_s" in est.fallbacks else ""))
    return f"the race takes about {hms(int(round(float(est.total_s))))}: " + "; ".join(parts)


def estimate_race_s(legs: Legs, swim_pace_s_per_100m: Optional[float] = None,
                    bike_mps: Optional[MetersPerSecond] = None, run_mps: Optional[MetersPerSecond] = None,
                    transitions: Optional[Seconds] = None) -> Seconds:
    """race_estimate's total in seconds (same fallbacks)."""
    return race_estimate(legs, swim_pace_s_per_100m, bike_mps, run_mps, transitions).total_s


def nearest_preset(legs: Legs, swim_pace_s_per_100m: Optional[float] = None,
                   bike_mps: Optional[MetersPerSecond] = None, run_mps: Optional[MetersPerSecond] = None,
                   transitions: Optional[Seconds] = None) -> str:
    """The preset whose estimated race time (the same speeds and transitions, fallbacks included) is nearest to
    that of `legs`, by time ratio (|log(t / t_preset)|, as step A's nearest prediction is by distance ratio).
    A tie goes to the shorter preset."""
    t = float(estimate_race_s(legs, swim_pace_s_per_100m, bike_mps, run_mps, transitions))
    best, best_gap = PRESET_NAMES[0], math.inf
    for name in PRESET_NAMES:
        tp = float(estimate_race_s(TRI_PRESETS[name].legs, swim_pace_s_per_100m, bike_mps, run_mps, transitions))
        gap = abs(math.log(t / tp))
        if gap < best_gap - 1e-12:
            best, best_gap = name, gap
    return best


# --- peak volume split -----------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class PeakSplit:
    total_hours: float                 # min(preset hours, all-sport history x ceiling)
    hours: Mapping[str, float]         # per planned sport: min(share x total, own history x ceiling)
    limited_by: Mapping[str, str]      # per planned sport: "share" or "history"
    new_sports: Tuple[str, ...]        # planned sports with no history (peak 0 here; step D's sport_new rule)
    bike_s: Optional[Seconds]          # the plan's units: bike in seconds, swim and run in metres
    swim_m: Optional[Meters]
    run_m: Optional[Meters]


def split_peak(preset_name: str, history_hours_by_sport: Mapping[str, float], peak_ceiling: float,
               sports: Sequence[str] = TRI_SPORTS, swim_pace_s_per_100m: Optional[float] = None,
               run_mps: Optional[MetersPerSecond] = None) -> PeakSplit:
    """The peak week's volume per planned sport (Volume model, "Triathlon presets").

    history_hours_by_sport: hours a week per sport of the history the plan reads (the biggest full week of the
    last 8, as plan_engine.peak_ceiling's), keys "swim", "bike", "run" and optionally "all" (every sport,
    strength and the rest included); without "all" the all-sport history is the sum of the three.
    Total = min(the preset's peak hours, all-sport history x peak_ceiling). A planned sport's peak hours =
    min(its share x total, its own history x peak_ceiling). Share not used by a sport is not given to another,
    and a sport not in `sports` (on the calendar instead) keeps its share unplanned. A planned sport without
    history gets 0 and is listed in new_sports (step D starts it at its start volume, warning sport_new).
    Units: bike seconds; swim metres at the swim pace and run metres at the run speed (race_estimate's
    fallbacks when missing). ValueError for an unknown sport or a ceiling that is not a positive number."""
    p = preset(preset_name)
    if not (math.isfinite(peak_ceiling) and peak_ceiling > 0):
        raise ValueError("plan_tri: peak_ceiling must be a positive number")
    for s in sports:
        if s not in TRI_SPORTS:
            raise ValueError("plan_tri: unknown sport")

    def hist(key: str) -> float:
        v = float(history_hours_by_sport.get(key, 0.0))
        return v if math.isfinite(v) and v > 0 else 0.0

    all_hist = hist("all") if "all" in history_hours_by_sport else sum(hist(s) for s in TRI_SPORTS)
    total = min(p.peak_hours, all_hist * peak_ceiling)
    hours: Dict[str, float] = {}
    limited: Dict[str, str] = {}
    for s in TRI_SPORTS:
        if s not in sports:
            continue
        by_share, own = p.share[s] * total, hist(s) * peak_ceiling
        hours[s] = min(by_share, own)
        limited[s] = "share" if by_share <= own else "history"
    pace = _or_fallback(swim_pace_s_per_100m, "swim_pace_s_per_100m")
    speed = _or_fallback(run_mps, "run_mps")
    return PeakSplit(
        total_hours=total, hours=hours, limited_by=limited,
        new_sports=tuple(s for s in TRI_SPORTS if s in sports and hist(s) == 0.0),
        bike_s=Seconds(hours["bike"] * 3600.0) if "bike" in hours else None,
        swim_m=Meters(hours["swim"] * 3600.0 / pace * 100.0) if "swim" in hours else None,
        run_m=Meters(hours["run"] * 3600.0 * speed) if "run" in hours else None)


# --- bricks ----------------------------------------------------------------------------------------------------

def brick_cap(phase: str, preset_name: str) -> int:
    """The longest brick run of a phase in minutes (0: the phase has no brick): 30, a 70.3's and a full's 45 (in
    build too since D-long's brick, 2d)."""
    b = _TRI["brick"]
    preset(preset_name)
    if phase not in b["phases"]:
        return 0
    if preset_name in b["long_peak_presets"]:
        return int(b["peak_max_min"])
    return int(b["build_max_min"])


def brick_run(phase: str, preset_name: str, week_index: int, build_weeks: int = 0) -> int:
    """The brick run's minutes in a week of `phase`, `week_index` its 0-based index within that phase;
    `build_weeks`: the brick weeks of the build before a peak week.

    Build: 15 min, +5 a week, up to 30; a 70.3 and a full then +5 every other build week (build_long_every), up
    to 45 (owner's Claude-app test, 2d: a 70.3's build held its brick run at 30 min for 10 weeks). Peak: a 70.3
    and a full the build's last (15 min without one: 10 + 5) + 5 x (index + 1), at most 45; sprint and olympic 30. Other
    phases (base, taper, race, a B week): 0, no brick."""
    b = _TRI["brick"]
    cap = brick_cap(phase, preset_name)
    if cap == 0:
        return 0
    i = max(0, int(week_index))
    first = int(b["build_max_min"])
    if phase == "build":
        ramp = int(b["build_min"]) + int(b["step_min"]) * i
        if ramp <= first or cap <= first:
            return min(cap, ramp)
        reach = (first - int(b["build_min"])) // int(b["step_min"])   # the index that reaches 30
        return min(cap, first + int(b["step_min"]) * ((i - reach) // int(b["build_long_every"])))
    if cap > first:
        # verifier of final7 (V2-F5): from the build's last brick (15 min without one), +5 a peak week; it was
        # max(built, 30) + 5, so a short plan's build that ended at 20 min jumped to 35 in its peak week
        built = brick_run("build", preset_name, build_weeks - 1) if build_weeks > 0 else 0
        start = built if built > 0 else int(b["build_min"]) - int(b["step_min"])
        return min(cap, start + int(b["step_min"]) * (i + 1))
    return cap


def brick_problems(sessions: Iterable[Tuple[dt.date, str, float]], cap_min: float) -> List[str]:
    """What breaks the brick shape among `sessions` (date, session-key slot, minutes): a brick run (slot
    "brick") needs a ride (slot "bike") the same date, at most one brick a date, no other run that date
    (one_run_per_day counts "-brick"), and at most `cap_min` minutes. Empty when the shape holds."""
    by_day: Dict[dt.date, List[Tuple[str, float]]] = {}
    for day, slot, minutes in sessions:
        by_day.setdefault(day, []).append((slot, float(minutes)))
    problems: List[str] = []
    for day in sorted(by_day):
        slots = [s for s, _ in by_day[day]]
        bricks = [m for s, m in by_day[day] if s == "brick"]
        if not bricks:
            continue
        if "bike" not in slots:
            problems.append(f"{day.isoformat()}: a brick run without a ride the same day")
        if len(bricks) > 1:
            problems.append(f"{day.isoformat()}: more than one brick run")
        if "run" in slots:
            problems.append(f"{day.isoformat()}: a brick run and another run the same day")
        if any(m > cap_min + 1e-9 for m in bricks):
            problems.append(f"{day.isoformat()}: a brick run longer than {cap_min:g} min")
    return problems


def brick_ok(sessions: Iterable[Tuple[dt.date, str, float]], cap_min: float) -> bool:
    """True when brick_problems finds nothing."""
    return not brick_problems(sessions, cap_min)


# --- week layout -----------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class FixedSession:
    """A calendar session the plan does not schedule (another sport's plan, a club ride, TrainingPeaks).
    sport: run, bike, swim or other (strength and the rest: it counts toward the sessions and the hard
    session of its day, not toward the spacing). hard: a hard or long session. brick: a brick (or a triathlon)
    on that day, so no hard session of any sport goes on the day before or after (step D passes the previous
    week's brick and the race this way)."""
    date: dt.date
    sport: str
    hard: bool
    brick: bool = False


@dataclasses.dataclass(frozen=True)
class WeekSpec:
    """What week_layout_candidates places in the week starting `week_start` (a Monday).

    sports: the planned sports. quality: quality sessions per planned sport (0 to 3; missing 0). long_sports:
    the planned sports with a long session this week (None: all of them). long_day: a fixed weekday per sport
    for its long session (None or missing: searched). brick: this week has a brick (build and peak weeks);
    brick_day: its weekday (None: the long ride's day; the brick ride is then the long ride). rest_days: no
    planned session. allowed_days: weekdays a planned sport may take (missing: every day not a rest day).
    fixed: calendar sessions; those on the day before or after the week count only toward the spacing.
    long_pair: the long ride (with its brick when the brick is on the long ride's day) and the long run may be on
    adjacent days, a triathlon's weekend (Saturday's long ride, Sunday's long run): the one exception to D5 and
    the brick rule, never for a quality session, a brick on a day of its own or a calendar session. first: the
    sport whose long session and quality sessions the search places before the other sports' (another plan of
    several sports: the race's own sport); None: the long ride, long run and long swim, then the bike, run and
    swim quality sessions. swim_share: a long swim may share its day with one bike or run quality session (the
    other D5 group: an aerobic swim and a land session, the day's two sessions), never with a long ride or run, a
    brick, a quality swim or a calendar session; one hard session a day otherwise. run_ride_pair: with long_pair,
    the pair the other way round too, the long run the day before the long ride (with its brick): only when the
    athlete chose those days (plan_multi passes it for a long_run_day the day before long_ride_day or brick_day).
    max_hard_run: at most that many days in a row hold a hard or long session of any sport (a swim, a ride, a run,
    a brick or a calendar session; a day of swim_share is one such day), counted over the week and the two days
    on each side of it (the fixed sessions there); the long pair is two of them, so the days around it hold no
    hard session (owner's Claude-app test, D-hard). 0: no such limit. A run of calendar days alone is never the
    layout's."""
    week_start: dt.date
    sports: Tuple[str, ...]
    quality: Mapping[str, int] = dataclasses.field(default_factory=dict)
    long_sports: Optional[Tuple[str, ...]] = None
    long_day: Mapping[str, int] = dataclasses.field(default_factory=dict)
    brick: bool = False
    brick_day: Optional[int] = None
    rest_days: Tuple[int, ...] = ()
    allowed_days: Mapping[str, Tuple[int, ...]] = dataclasses.field(default_factory=dict)
    fixed: Tuple[FixedSession, ...] = ()
    long_pair: bool = False
    first: Optional[str] = None
    swim_share: bool = False
    run_ride_pair: bool = False
    max_hard_run: int = 0


@dataclasses.dataclass(frozen=True)
class WeekLayout:
    long_days: Mapping[str, int]                  # sport -> weekday
    quality_days: Mapping[str, Tuple[int, ...]]   # sport -> ascending weekdays
    brick_day: Optional[int]                      # the weekday of the ride + brick run

    def sessions(self) -> List[Tuple[int, str, str]]:
        """(weekday, slot, kind) of every placed session, by weekday then slot order; kind: long, quality,
        brick_ride (a brick's ride that is not the long ride) or brick (the run off the bike)."""
        out: List[Tuple[int, str, str]] = []
        for sport, day in self.long_days.items():
            out.append((day, sport, "long"))
        for sport, days in self.quality_days.items():
            out.extend((day, sport, "quality") for day in days)
        if self.brick_day is not None:
            if self.long_days.get("bike") != self.brick_day:
                out.append((self.brick_day, "bike", "brick_ride"))
            out.append((self.brick_day, "brick", "brick"))
        order = {slot: i for i, slot in enumerate(plan_sports.SESSION_SLOTS)}
        return sorted(out, key=lambda x: (x[0], order[x[1]], x[2]))


@dataclasses.dataclass(frozen=True)
class LayoutResult:
    layout: Optional[WeekLayout]
    reason: Optional[str]   # "no_week_layout: <why>" when layout is None
    nodes: int              # placements tried


# The fixed day order of the search, per item (a fixed long_day or brick_day replaces it): the long ride
# Saturday first, the long run Sunday first, then Monday to Friday; swims and quality sessions Monday to Sunday.
_LONG_ORDER: Dict[str, Tuple[int, ...]] = {"bike": (5, 6, 0, 1, 2, 3, 4), "run": (6, 5, 0, 1, 2, 3, 4),
                                           "swim": (0, 1, 2, 3, 4, 5, 6)}
_WEEK = range(7)


def _group(sport: str) -> Optional[str]:
    """The spacing group of a fixed or planned session's sport; None for "other" (not spaced)."""
    return plan_sports.spec(sport).group if sport in plan_sports.SPORTS else None


def _validate_spec(spec: WeekSpec) -> None:
    max_q = int(_TRI["layout"]["max_quality_per_sport"])

    def day_ok(d: object) -> bool:
        return isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6

    if spec.week_start.weekday() != 0:
        raise ValueError("plan_tri: week_start must be a Monday")
    if not spec.sports or len(set(spec.sports)) != len(spec.sports) or any(s not in TRI_SPORTS for s in spec.sports):
        raise ValueError("plan_tri: sports must be distinct of swim, bike, run")
    for s, n in spec.quality.items():
        if s not in spec.sports or not isinstance(n, int) or not 0 <= n <= max_q:
            raise ValueError("plan_tri: quality is 0 to 3 sessions of a planned sport")
    for s in spec.long_sports or ():
        if s not in spec.sports:
            raise ValueError("plan_tri: long_sports must be planned sports")
    for s, d in spec.long_day.items():
        if s not in spec.sports or not day_ok(d):
            raise ValueError("plan_tri: long_day is a weekday 0-6 of a planned sport")
    for s, days in spec.allowed_days.items():
        if s not in spec.sports or not all(day_ok(d) for d in days):
            raise ValueError("plan_tri: allowed_days are weekdays 0-6 of a planned sport")
    if not all(day_ok(d) for d in spec.rest_days):
        raise ValueError("plan_tri: rest_days are weekdays 0-6")
    if not all(isinstance(x, bool) for x in (spec.long_pair, spec.swim_share, spec.run_ride_pair)):
        raise ValueError("plan_tri: long_pair, swim_share and run_ride_pair are true or false")
    if not isinstance(spec.max_hard_run, int) or isinstance(spec.max_hard_run, bool) or spec.max_hard_run < 0:
        raise ValueError("plan_tri: max_hard_run is a whole number of days (0: no limit)")
    if spec.brick_day is not None and not day_ok(spec.brick_day):
        raise ValueError("plan_tri: brick_day is a weekday 0-6")
    if spec.brick and not {"bike", "run"} <= set(spec.sports):
        raise ValueError("plan_tri: a brick needs bike and run planned")
    if spec.first is not None and spec.first not in spec.sports:
        raise ValueError("plan_tri: first must be a planned sport")
    for f in spec.fixed:
        if f.sport not in TRI_SPORTS + ("other",):
            raise ValueError("plan_tri: a fixed session's sport is swim, bike, run or other")


def _allowed(spec: WeekSpec, sport: str) -> Set[int]:
    rest = set(spec.rest_days)
    base = set(spec.allowed_days[sport]) if sport in spec.allowed_days else set(_WEEK)
    return base - rest


@dataclasses.dataclass
class _Day:
    sessions: int = 0
    sports: Set[str] = dataclasses.field(default_factory=set)   # run, bike, swim (a brick run is "run")
    hard: Set[str] = dataclasses.field(default_factory=set)     # its hard sessions' groups (land, water, other, brick)
    long: Optional[str] = None   # the sport of the planned long ride (its brick too) or long run there
    planned: List["_Item"] = dataclasses.field(default_factory=list)   # the search's sessions placed there


def _calendar(spec: WeekSpec) -> Dict[int, _Day]:
    """Days -2..8 (the two days before and after the week too: D5 reads the next one, max_hard_run both) with the
    fixed sessions."""
    days = {d: _Day() for d in range(-2, 9)}
    for f in spec.fixed:
        d = (f.date - spec.week_start).days
        if d not in days:
            continue
        day = days[d]
        day.sessions += 1
        if f.sport != "other":
            day.sports.add(f.sport)
        if f.hard:
            day.hard.add(_group(f.sport) or "other")
        if f.brick:
            day.hard.add("brick")
    return days


@dataclasses.dataclass(frozen=True)
class _Item:
    sport: str       # the session's sport ("bike" for a brick)
    kind: str        # "long", "long+brick" (the long ride with the brick run), "brick" or "quality"
    days: Tuple[int, ...]
    after: int = -1  # a quality item: the index of the same sport's previous quality item (its day must be later)

    @property
    def label(self) -> str:
        return {"long": f"long {self.sport}", "long+brick": "long ride with the brick",
                "brick": "brick", "quality": f"{self.sport} quality session"}[self.kind]


def _items(spec: WeekSpec) -> List[_Item]:
    """The sessions to place, in the search's fixed order: the long ride (with the brick when the brick has no
    day of its own), the brick on its own day, the long run, the long swim, then the quality sessions of bike,
    run and swim; with `first`, that sport's long session and quality sessions first, then the others' in that
    order."""
    longs = spec.sports if spec.long_sports is None else spec.long_sports
    items: List[_Item] = []
    lead = (spec.first,) if spec.first is not None else ()

    def long_days(sport: str) -> Tuple[int, ...]:
        if sport in spec.long_day:
            return (spec.long_day[sport],)
        return _LONG_ORDER[sport]

    brick_with_long = spec.brick and "bike" in longs and (
        spec.brick_day is None or spec.long_day.get("bike") == spec.brick_day)
    if "bike" in longs:
        if brick_with_long and spec.brick_day is not None:
            items.append(_Item("bike", "long+brick", (spec.brick_day,)))
        else:
            items.append(_Item("bike", "long+brick" if brick_with_long else "long", long_days("bike")))
    if spec.brick and not brick_with_long:
        items.append(_Item("bike", "brick", (spec.brick_day,) if spec.brick_day is not None else tuple(_WEEK)))
    for sport in ("run", "swim"):
        if sport in longs:
            items.append(_Item(sport, "long", long_days(sport)))
    later: List[_Item] = []
    if lead:   # the first sport's long session and quality sessions, then the others' long sessions
        later = [it for it in items if it.sport not in lead]
        items = [it for it in items if it.sport in lead]
    for sport in lead + tuple(x for x in ("bike", "run", "swim") if x not in lead):
        if sport not in lead and later:
            items += later
            later = []
        prev = -1
        for _ in range(int(spec.quality.get(sport, 0))):
            items.append(_Item(sport, "quality", tuple(_WEEK), after=prev))
            prev = len(items) - 1
    return items


def _fits(item: _Item, d: int, days: Mapping[int, _Day], spec: WeekSpec, max_per_day: int) -> bool:
    """True when `item` may go on weekday `d` given the sessions already on the days."""
    day = days[d]
    brick = item.kind in ("brick", "long+brick")
    need = 2 if brick else 1
    sports = ("bike", "run") if brick else (item.sport,)
    if any(d not in _allowed(spec, s) for s in sports):
        return False
    if day.sessions + need > max_per_day or any(s in day.sports for s in sports):
        return False
    if day.hard and not (spec.swim_share and _shares(item, day)):   # one hard session a day (a brick is one)
        return False
    group = _group(item.sport)
    for n in (d - 1, d + 1):
        nh = days[n].hard
        if not nh or _long_pair(spec, item, days[n], n > d):
            continue
        if brick or "brick" in nh:   # no other hard session the day before or after a brick
            return False
        if group in nh:   # D5: land against land, water against water
            return False
    if spec.max_hard_run and _hard_run(days, d) > spec.max_hard_run:   # D-hard: no third hard day in a row
        return False
    return True


def _hard_run(days: Mapping[int, _Day], d: int) -> int:
    """The days in a row with a hard session that day `d` would make, `d` counted as hard."""
    n = 1
    for step in (-1, 1):
        k = d + step
        while k in days and days[k].hard:
            n += 1
            k += step
    return n


def hard_runs(hard_days: Iterable[int], mine: Iterable[int], limit: int) -> List[Tuple[int, int]]:
    """(first, last) of each run of more than `limit` days in a row in `hard_days` holding a day of `mine` (a
    planned hard session: a run of calendar days alone is not the plan's)."""
    days, own = sorted(set(hard_days)), set(mine)
    out: List[Tuple[int, int]] = []
    i = 0
    while i < len(days):
        j = i
        while j + 1 < len(days) and days[j + 1] == days[j] + 1:
            j += 1
        if j - i + 1 > limit and own & set(range(days[i], days[j] + 1)):
            out.append((days[i], days[j]))
        i = j + 1
    return out


def _long_pair(spec: WeekSpec, item: _Item, near: _Day, near_after: bool) -> bool:
    """True when `item` and the planned session on the neighbouring day are the long ride, then the long run on
    the day after, of a spec with long_pair (one hard session a day: that long session is the day's only hard
    one). Never the other way round (a long run the day before the long ride and its brick run is two days of
    running load in a row) unless the athlete chose those days (run_ride_pair)."""
    if not spec.long_pair or item.kind not in ("long", "long+brick") or near.long is None:
        return False
    first, second = (item.sport, near.long) if near_after else (near.long, item.sport)
    return (first, second) == ("bike", "run") or (spec.run_ride_pair and (first, second) == ("run", "bike"))


def _swim_share_pair(kinds: Iterable[Tuple[str, str]]) -> bool:
    """True when (sport, kind) of a day's two planned hard sessions are a long swim and one bike or run quality
    session (WeekSpec.swim_share)."""
    pair = sorted(kinds)
    return (len(pair) == 2 and ("swim", "long") in pair
            and any(k == "quality" and sp in ("bike", "run") for sp, k in pair))


def _shares(item: _Item, day: _Day) -> bool:
    """True when `item` may join the one planned session of `day` under swim_share (the day holds nothing else
    hard: no calendar session, so its hard groups are that session's)."""
    if len(day.planned) != 1:
        return False
    other = day.planned[0]
    return day.hard == {_group(other.sport)} and _swim_share_pair([(item.sport, item.kind),
                                                                  (other.sport, other.kind)])


def _hard_of(item: _Item) -> str:
    return "brick" if item.kind in ("brick", "long+brick") else _group(item.sport) or "other"


def _place(item: _Item, d: int, days: Dict[int, _Day]) -> None:
    day = days[d]
    if item.kind in ("long", "long+brick") and item.sport in ("bike", "run"):
        day.long = item.sport
    if item.kind in ("brick", "long+brick"):
        day.sessions += 2
        day.sports |= {"bike", "run"}
    else:
        day.sessions += 1
        day.sports.add(item.sport)
    day.planned.append(item)
    day.hard = {_hard_of(x) for x in day.planned}


def _unplace(item: _Item, d: int, days: Dict[int, _Day]) -> None:
    day = days[d]
    if item.kind in ("brick", "long+brick"):
        day.sessions -= 2
        day.sports -= {"bike", "run"}
    else:
        day.sessions -= 1
        day.sports.discard(item.sport)
    day.planned.remove(item)
    day.hard = {_hard_of(x) for x in day.planned}
    day.long = next((x.sport for x in day.planned if x.kind in ("long", "long+brick")
                     and x.sport in ("bike", "run")), None)


def _layout_of(items: Sequence[_Item], chosen: Sequence[int]) -> WeekLayout:
    longs: Dict[str, int] = {}
    quality: Dict[str, List[int]] = {}
    brick: Optional[int] = None
    for item, d in zip(items, chosen):
        if item.kind in ("long", "long+brick"):
            longs[item.sport] = d
        if item.kind in ("brick", "long+brick"):
            brick = d
        if item.kind == "quality":
            quality.setdefault(item.sport, []).append(d)
    return WeekLayout(longs, {s: tuple(sorted(v)) for s, v in quality.items()}, brick)


def iter_week_layouts(spec: WeekSpec, max_nodes: Optional[int] = None) -> Iterator[WeekLayout]:
    """Every valid layout of `spec`, in the search's fixed order (_items' order; each item's days in its day
    order), until `max_nodes` placements have been tried (RULES layout max_nodes when None). A depth-first
    search with forward checking: after each placement every later item must still have a day that fits."""
    for layout, _ in _search(spec, max_nodes):
        if layout is not None:
            yield layout


def _search(spec: WeekSpec,
            max_nodes: Optional[int]) -> Iterator[Tuple[Optional[WeekLayout], Tuple[int, str]]]:
    """Yields (layout, (nodes, reason)) per layout found; a final (None, (nodes, reason)) when the search ends
    (reason: the session stuck at the deepest level, or the node bound).

    A brick on a brick_day of its own with the long ride's day searched: first the long ride on another day and the
    brick (its own ride and run) on brick_day, then the long ride itself on brick_day with the brick run after it
    (a layout_problems-valid shape the first item order never reaches: the brick takes both of brick_day's
    sessions before the long ride is placed)."""
    _validate_spec(spec)
    limit = int(_TRI["layout"]["max_nodes"]) if max_nodes is None else int(max_nodes)
    per_day = int(_TRI["layout"]["max_sessions_per_day"])
    longs = spec.sports if spec.long_sports is None else spec.long_sports
    variants = [_items(spec)]
    if spec.brick and spec.brick_day is not None and "bike" in longs and "bike" not in spec.long_day:
        variants.append(_items(dataclasses.replace(spec, long_day={**spec.long_day, "bike": spec.brick_day})))
    items = variants[0]
    days = _calendar(spec)
    chosen: List[int] = []
    state = {"nodes": 0, "depth": -1, "stuck": 0, "bound": 0}
    stuck_label = [items[0].label if items else "week"]

    def candidates(i: int) -> Iterator[int]:
        item = items[i]
        floor = chosen[item.after] if item.after >= 0 else -1
        for d in item.days:
            if d > floor and _fits(item, d, days, spec, per_day):
                yield d

    def later_ok(i: int) -> bool:
        for j in range(i + 1, len(items)):
            item = items[j]
            floor = chosen[item.after] if 0 <= item.after <= i else -1
            if not any(d > floor and _fits(item, d, days, spec, per_day) for d in item.days):
                note_stuck(i, j)
                return False
        return True

    def note_stuck(depth: int, j: int) -> None:
        if depth >= state["depth"]:
            state["depth"], state["stuck"] = depth, j
            stuck_label[0] = items[j].label

    def dfs(i: int) -> Iterator[WeekLayout]:
        if i == len(items):
            yield _layout_of(items, chosen)
            return
        tried = False
        for d in candidates(i):
            tried = True
            if state["nodes"] >= limit:
                state["bound"] = 1
                return
            state["nodes"] += 1
            _place(items[i], d, days)
            chosen.append(d)
            if later_ok(i):
                yield from dfs(i + 1)
            chosen.pop()
            _unplace(items[i], d, days)
            if state["bound"]:
                return
        if not tried:
            note_stuck(i, i)

    for variant in variants:
        items = variant   # the closures read the current variant
        for layout in dfs(0):
            yield layout, (state["nodes"], "")
        if state["bound"]:
            break
    if state["bound"]:
        why = f"the search stopped after {limit} placements"
    else:
        why = (f"no day fits the {stuck_label[0]} with the rest days, allowed days, calendar sessions, "
               f"{per_day} sessions a day, one hard session a day and the hard-day spacing")
    yield None, (state["nodes"], why)


def week_layout_candidates(spec: WeekSpec, max_nodes: Optional[int] = None) -> LayoutResult:
    """The first valid layout of `spec` in the search's fixed order (iter_week_layouts), or no layout and the
    reason "no_week_layout: <why>" (the session the search could not place at its deepest, or the node bound).

    The rules every layout keeps (layout_problems checks them again): a planned session only on a day its sport
    is allowed and not a rest day; at most 2 sessions a day and one per sport (a brick run counts as the day's
    run), fixed sessions included; at most one hard (or long) session a day, a brick's ride and run counting as
    one; D5: hard or long run and bike days (and brick days) never on adjacent days, hard or long swims never
    adjacent to each other; no hard session of any sport the day before or after a brick; with long_pair, the
    long ride (with its brick) and the long run may still be on adjacent days. Fixed sessions on the days just
    before and after the week count for the spacing. ValueError for a malformed spec."""
    first: Optional[WeekLayout] = None
    nodes, why = 0, ""
    for layout, (n, reason) in _search(spec, max_nodes):
        nodes, why = n, reason
        if layout is not None:
            first = layout
            break
    if first is not None:
        return LayoutResult(first, None, nodes)
    return LayoutResult(None, f"{NO_WEEK_LAYOUT}: {why}", nodes)


def layout_problems(spec: WeekSpec, layout: WeekLayout) -> List[str]:
    """What breaks the layout rules (week_layout_candidates' docstring) or misses the spec, checked from the
    day table alone (independently of the search). Empty when the layout is valid."""
    problems: List[str] = []
    longs = spec.sports if spec.long_sports is None else spec.long_sports
    if set(layout.long_days) != set(longs):
        problems.append("long sessions do not match long_sports")
    for s in spec.sports:
        if len(layout.quality_days.get(s, ())) != int(spec.quality.get(s, 0)):
            problems.append(f"{s}: wrong number of quality sessions")
    for s, d in spec.long_day.items():
        if s in layout.long_days and layout.long_days[s] != d:
            problems.append(f"{s}: long session not on its long_day")
    if spec.brick != (layout.brick_day is not None):
        problems.append("brick missing or unexpected")
    if layout.brick_day is not None:
        want = spec.brick_day if spec.brick_day is not None else layout.long_days.get("bike", layout.brick_day)
        if layout.brick_day != want:
            problems.append("brick not on brick_day (or the long ride's day)")
    # day table: (sport, hard group or None, is_planned) per day -2..8
    table: Dict[int, List[Tuple[str, Optional[str], bool]]] = {d: [] for d in range(-2, 9)}
    kinds: Dict[int, List[Tuple[str, str]]] = {d: [] for d in range(-2, 9)}   # the planned (sport, kind)
    for f in spec.fixed:
        d = (f.date - spec.week_start).days
        if d in table:
            table[d].append((f.sport, "brick" if f.brick else (_group(f.sport) or "other") if f.hard else None,
                             False))
    for d, slot, kind in layout.sessions():
        if not 0 <= d <= 6:
            problems.append("a session outside the week")
            continue
        sport = "run" if slot == "brick" else slot
        hard = "brick" if kind in ("brick", "brick_ride") or (kind == "long" and d == layout.brick_day
                                                                and sport == "bike") else _group(sport)
        table[d].append((sport, hard, True))
        kinds[d].append((sport, kind))
    # Calendar facts alone are never a problem of the layout: a day is checked when it holds a planned
    # session, a pair of days when a planned hard session takes part in the clash.
    rest = set(spec.rest_days)
    every: Dict[int, Set[str]] = {d: {h for _, h, _ in table[d] if h is not None} for d in table}
    planned_hard: Dict[int, Set[str]] = {d: {h for _, h, p in table[d] if p and h is not None} for d in table}
    for d in _WEEK:
        entries = table[d]
        name = WEEKDAYS[d]
        planned = [s for s, _, p in entries if p]
        if not planned:
            continue
        for s in planned:
            if d in rest:
                problems.append(f"{name}: a session on a rest day")
            elif d not in _allowed(spec, s):
                problems.append(f"{name}: {s} on a day it is not allowed")
        if len(entries) > int(_TRI["layout"]["max_sessions_per_day"]):
            problems.append(f"{name}: more than 2 sessions")
        spts = [s for s, _, _ in entries if s != "other"]
        if len(spts) != len(set(spts)):
            problems.append(f"{name}: two sessions of one sport")
        hard_count = sum(1 for _, h, _ in entries if h is not None and h != "brick")
        shared = (spec.swim_share and hard_count == 2 and all(p for _, h, p in entries if h is not None)
                  and _swim_share_pair(kinds[d]))
        if hard_count + (1 if "brick" in every[d] else 0) > 1 and not shared:
            problems.append(f"{name}: more than one hard session")

    # long_pair: the long ride's day (with its brick) and the long run's day may be adjacent when each holds its
    # long session as its only hard session and no calendar session there is hard
    long_at = {sport: d for sport, d in layout.long_days.items() if sport in ("bike", "run")}

    def paired(a: int, b: int) -> bool:   # the long ride on a, the long run on b (the day after); run_ride_pair: or
        # the long run on a, the long ride on b
        if not spec.long_pair or len(long_at) != 2:
            return False
        if (long_at["bike"], long_at["run"]) != (a, b) and not (spec.run_ride_pair
                                                                and (long_at["run"], long_at["bike"]) == (a, b)):
            return False
        return all(sum(1 for _, h, p in table[x] if h is not None and p) == (2 if x == layout.brick_day else 1)
                   and not any(h is not None and not p for _, h, p in table[x]) for x in (a, b))

    def clash(x: Set[str], y: Set[str]) -> Optional[str]:
        if x & {"land", "brick"} and y & {"land", "brick"}:
            return "hard run or bike days adjacent"
        if "water" in x and "water" in y:
            return "hard swims adjacent"
        if ("brick" in x and y) or ("brick" in y and x):
            return "a hard session next to a brick"
        return None

    for d in range(-1, 7):
        if paired(d, d + 1):
            continue
        why = clash(planned_hard[d], every[d + 1]) or clash(every[d], planned_hard[d + 1])
        if why:
            problems.append(f"days {d} and {d + 1}: {why}")
    if spec.max_hard_run:
        for first, last in hard_runs([d for d in table if every[d]], [d for d in table if planned_hard[d]],
                                     spec.max_hard_run):
            problems.append(f"days {first} to {last}: more than {spec.max_hard_run} hard days in a row")
    return problems
