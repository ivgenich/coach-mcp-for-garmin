"""PlanInputs from the tool arguments: a run plan's, a fitness plan's, a triathlon's, multisport's and swim's."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_fitness
import plan_swim
import plan_tri
import status_common as sc

from plan_tools.texts import HISTORY_WEEKS, MAX_PLAN_DAYS, MIN_PLAN_DAYS
from plan_tools.parse import (
    _DATE_RE,
    _items,
    _optional_number,
    BadInput,
    parse_b_races,
    parse_bike_km,
    parse_blocked,
    parse_course_id,
    parse_date,
    parse_days,
    parse_distance_km,
    parse_goal,
    parse_overrides,
    parse_plan_sports,
    parse_sport,
    parse_weekday,
)


def _race_distance(
    race_sport: str, race_distance: Any, distance_km: Any, tri_preset: Any, legs: Any, brick_day: Any
) -> Tuple[Dict[str, Any], str, Optional[float]]:
    """(a triathlon's fields, race_distance as PlanInputs takes it, distance_m) for the race's sport, or BadInput."""
    tri: Dict[str, Any] = {}
    distance_m: Optional[float]
    if race_sport == "tri":
        tri, distance = tri_fields(race_distance, distance_km, tri_preset, legs, brick_day)
        distance_m = None
    elif race_sport == "swim":
        if str(race_distance or "").strip().lower() not in ("", "custom", "marathon"):
            raise BadInput("race_distance is for running; a swim takes distance_km")
        distance, distance_m = "custom", parse_swim_distance(distance_km)
    elif race_sport != "run":
        if str(race_distance or "").strip().lower() not in ("", "custom", "marathon"):  # marathon: the default
            raise BadInput("race_distance is for running races: a bike race takes distance_km (or goal_time)")
        distance, distance_m = "custom", parse_bike_km(distance_km)
    else:
        distance = str(race_distance or "marathon").strip().lower()
        if distance not in pe.RACE_DISTANCES:
            raise BadInput("race_distance must be 5k, 10k, half, marathon or custom")
        distance_m = parse_distance_km(distance, distance_km)
    return tri, distance, distance_m


def _run_limits(
    run_given: bool,
    quality_per_week: Any,
    max_long_km: Any,
    race: dt.date,
    distance: str,
    distance_m: Optional[float],
    race_sport: str,
) -> Tuple[int, float]:
    """(quality_per_week, max_long_km) checked, or BadInput; quality_per_week not given is the default, 2."""
    try:
        quality = int(quality_per_week) if run_given else 2  # not given: the default, told apart from 2 (F5)
        long_km = float(max_long_km)
    except (TypeError, ValueError):
        raise BadInput("quality_per_week and max_long_km must be numbers") from None
    if quality not in (0, 1, 2):
        raise BadInput("quality_per_week must be 0, 1 or 2")
    long_min = (
        float(
            pe.RULES["max_long_km_min"][
                pe.PlanInputs(race_date=race, race_distance=distance, distance_m=distance_m).rules_distance
            ]
        )
        if race_sport == "run"
        else 6.0
    )
    if not long_min <= long_km <= 32:
        raise BadInput(f"max_long_km must be from {long_min:g} to 32")
    return quality, long_km


def _with_quality_given(
    inputs: pe.PlanInputs, run_given: bool, rides_given: bool, swims_planned: bool, swim: Mapping[str, Any]
) -> pe.PlanInputs:
    """A triathlon's or a plan of several sports' inputs with quality_given: the sports whose quality count the
    athlete gave."""
    # 1.2 (F5): the run and swim counts given in a plan of several sports, so one equal to the sport-alone
    # default (2) is kept instead of the coordinator's default
    # 1.2.0 live test (B3): a bike_quality given is recorded too, so the plan says when a week cannot keep it
    given = (
        (("run",) if run_given and "run" in inputs.sports else ())
        + (("bike",) if rides_given and "bike" in inputs.sports else ())
        + (("swim",) if swims_planned and str(swim.get("swim_quality") or "").strip() else ())
    )
    return dataclasses.replace(inputs, quality_given=given)


def plan_inputs(
    today: dt.date,
    race_date: Any = "",
    race_distance: Any = "marathon",
    goal_time: Any = "",
    b_races: Any = "",
    run_days: Any = "",
    rest_days: Any = "",
    long_run_day: Any = "sun",
    quality_per_week: Any = None,
    max_long_km: Any = 32,
    blocked_dates: Any = "",
    overrides: Any = "",
    course_id: Any = "",
    distance_km: Any = "",
    sport: Any = "run",
    plan_sports: Any = "",
    bike_days: Any = "",
    long_ride_day: Any = "",
    bike_quality: Any = None,
    max_long_ride_min: Any = None,
    tri_preset: Any = "",
    legs: Any = "",
    brick_day: Any = "",
    goal: Any = "",
    target_hours: Any = None,
    sport_hours: Any = "",
    weeks: Any = None,
    **swim: Any,
) -> pe.PlanInputs:
    """PlanInputs from the tool arguments, or BadInput. sport swim (v4) with swims only: swim_inputs, with the swim
    arguments in `swim` (SWIM_ARGS). A triathlon (sport tri: tri_preset or legs, brick_day) or a plan of several
    sports (plan_sports) takes every sport's arguments here (step D). goal fitness (1.2.2): fitness_inputs."""
    mode = str(goal or "").strip().lower()
    if mode not in ("", "race", plan_fitness.GOAL):
        raise BadInput("goal must be race (the default) or fitness")
    if mode == plan_fitness.GOAL:
        return fitness_inputs(
            today,
            target_hours,
            sport_hours,
            weeks,
            plan_sports,
            race={
                "race_date": race_date,
                "race_distance": race_distance,
                "goal_time": goal_time,
                "b_races": b_races,
                "course_id": course_id,
                "distance_km": distance_km,
                "sport": sport,
                "tri_preset": tri_preset,
                "legs": legs,
                "brick_day": brick_day,
            },
            common={
                "run_days": run_days,
                "rest_days": rest_days,
                "long_run_day": long_run_day,
                "quality_per_week": quality_per_week,
                "max_long_km": max_long_km,
                "blocked_dates": blocked_dates,
                "overrides": overrides,
                "bike_days": bike_days,
                "long_ride_day": long_ride_day,
                "bike_quality": bike_quality,
                "max_long_ride_min": max_long_ride_min,
                **swim,
            },
        )
    if any(str(v if v is not None else "").strip() for v in (target_hours, sport_hours, weeks)):
        raise BadInput("target_hours, sport_hours and weeks are for a fitness plan (goal fitness)")
    kind = parse_sport(sport)
    unknown = sorted(set(swim) - set(SWIM_ARGS))
    if unknown:
        raise BadInput("unknown argument")
    given_sports = parse_plan_sports(plan_sports, kind)
    tri_given = any(str(v if v is not None else "").strip() for v in (tri_preset, legs, brick_day))
    if kind != "tri" and tri_given:
        raise BadInput("tri_preset, legs and brick_day are for a triathlon (sport tri)")
    if kind == "swim" and not given_sports:
        if any(
            str(v if v is not None else "").strip() for v in (bike_days, long_ride_day, bike_quality, max_long_ride_min)
        ):
            raise BadInput("bike_days, long_ride_day, bike_quality and max_long_ride_min are for a bike race")
        return swim_inputs(
            today,
            race_date,
            race_distance,
            goal_time,
            b_races,
            rest_days,
            blocked_dates,
            overrides,
            course_id,
            distance_km,
            **swim,
        )
    swims_planned = "swim" in (given_sports or (("swim", "bike", "run") if kind == "tri" else ()))
    if any(str(v if v is not None else "").strip() for v in swim.values()) and not swims_planned:
        raise BadInput(", ".join(SWIM_ARGS) + " are for a plan that schedules swims (sport swim or plan_sports swim)")
    race = parse_date(race_date, "race_date")
    if not MIN_PLAN_DAYS <= (race - today).days <= MAX_PLAN_DAYS:
        raise BadInput(f"race_date must be {MIN_PLAN_DAYS} to {MAX_PLAN_DAYS} days from today")
    race_sport = parse_sport(sport)
    tri, distance, distance_m = _race_distance(race_sport, race_distance, distance_km, tri_preset, legs, brick_day)
    run_given = str(quality_per_week if quality_per_week is not None else "").strip() != ""
    quality, long_km = _run_limits(run_given, quality_per_week, max_long_km, race, distance, distance_m, race_sport)
    defaults = pe.PlanInputs(race_date=race)
    rest = parse_days(rest_days, "rest_days")
    run = parse_days(run_days, "run_days")
    bikes = parse_days(bike_days, "bike_days") or ()
    swim_given = parse_days(swim.get("swim_days", ""), "swim_days") if swims_planned else None
    rest_t = rest if rest is not None else (tuple(d for d in range(7) if d not in run) if run else defaults.rest_days)
    run_t = run if run is not None else tuple(d for d in range(7) if d not in rest_t)
    if rest is None:
        # v4: rest days not given are never a ride day given in bike_days; 1.2 (live test A2): nor a swim day
        # (swim_days, else the swims' default days), so they are the days in none of the plan's day lists.
        # 1.2.0 final review V2-4: the swims' default days are left out only while a rest day remains, or when the
        # swims would have no day at all: before, a triathlete giving only run_days (mon-fri) trained every day of
        # the week, the rest days run_days implied (sat, sun) all taken by the default swim days, with nothing said
        rest_t = tuple(d for d in rest_t if d not in bikes and d not in (swim_given or ()))
        if swims_planned and swim_given is None:
            without = tuple(d for d in rest_t if d not in defaults.swim_days)
            if without or not set(defaults.swim_days) - set(rest_t):
                rest_t = without
    b = parse_b_races(b_races)
    if any(not today < x.date < race for x in b):
        raise BadInput("every B race must be after today and before race_date")
    lo_m, hi_m = (float(x) for x in pb.RULES["max_long_ride_min"])
    quality_rides = _optional_number(bike_quality, "bike_quality", 0, 2, whole=True)
    inputs = pe.PlanInputs(
        race_date=race,
        race_distance=distance,
        goal_time_s=parse_goal(goal_time),
        b_races=b,
        run_days=run_t,
        rest_days=rest_t,
        long_run_day=parse_weekday(long_run_day or "sun", "long_run_day"),
        quality_per_week=quality,
        max_long_km=long_km,
        blocked_dates=parse_blocked(blocked_dates),
        overrides=parse_overrides(overrides),
        course_id=parse_course_id(course_id),
        distance_m=distance_m,
        sport=race_sport,
        plan_sports=given_sports,
        bike_days=bikes,
        long_ride_day=parse_weekday(long_ride_day, "long_ride_day") if str(long_ride_day or "").strip() else None,
        bike_quality=int(quality_rides) if quality_rides is not None else None,
        max_long_ride_min=_optional_number(max_long_ride_min, "max_long_ride_min", lo_m, hi_m),
        **(swim_fields(swim) if swims_planned else {}),
        **tri,
    )
    if race_sport == "tri" or len(inputs.sports) > 1:
        inputs = _with_quality_given(inputs, run_given, quality_rides is not None, swims_planned, swim)
    check_days_left(
        inputs, rest is not None, {"run": run is not None, "bike": bool(bikes), "swim": swim_given is not None}
    )
    try:
        pe.check_inputs(inputs)
    except pe.PlanError as exc:
        raise BadInput(str(exc)) from None
    return inputs


# --- a fitness plan's inputs (1.2.2, plan_fitness) ---------------------------------------------------------------


def parse_sport_hours(value: Any) -> Tuple[Tuple[str, float], ...]:
    """sport_hours ('run:2,bike:3.5': hours a week per planned sport) as (sport, hours) pairs, () when empty."""
    out: List[Tuple[str, float]] = []
    for item in _items(value):
        name, sep, hours = item.partition(":")
        try:
            number = float(hours)
        except ValueError:
            number = math.nan
        if not sep or name.strip().lower() not in ("run", "bike", "swim") or not math.isfinite(number):
            raise BadInput("sport_hours is 'sport:hours' items separated by commas, for example run:2,bike:3.5")
        out.append((name.strip().lower(), number))
    return tuple(out)


def fitness_inputs(
    today: dt.date,
    target_hours: Any,
    sport_hours: Any,
    weeks: Any,
    sports: Any,
    race: Mapping[str, Any],
    common: Mapping[str, Any],
) -> pe.PlanInputs:
    """A fitness plan's PlanInputs (goal fitness), or BadInput: the planned sports (required), target_hours or
    sport_hours (the athlete's own split, whose sum is then the target), weeks (the block's length) and the day,
    quality and limit arguments of a plan of several sports (`common`). The race arguments (`race`) are refused."""
    fr = plan_fitness.FITNESS_RULES
    defaults = {"race_distance": ("", "marathon"), "sport": ("", "run")}
    if any(str(v if v is not None else "").strip().lower() not in defaults.get(k, ("",)) for k, v in race.items()):
        raise BadInput(plan_fitness.TEXT_RACE_FIELDS + "; the sports go in plan_sports, not sport")
    names = [x.lower() for x in _items(sports)]
    if not names or any(x not in ("run", "bike", "swim") for x in names) or len(set(names)) != len(names):
        raise BadInput(plan_fitness.TEXT_SPORTS)
    lo, hi = (float(x) for x in fr["target_hours"])
    total = _optional_number(target_hours, "target_hours", lo, hi)
    split = parse_sport_hours(sport_hours)
    if total is None and not split:
        raise BadInput(plan_fitness.TEXT_HOURS.format(lo=lo, hi=hi))
    w_lo, w_hi = (int(x) for x in fr["block_weeks_range"])
    n = _optional_number(weeks, "weeks", w_lo, w_hi, whole=True)
    counts = {
        "run": common.get("quality_per_week"),
        "bike": common.get("bike_quality"),
        "swim": common.get("swim_quality"),
    }
    given = tuple(s for s in ("run", "bike", "swim") if str(counts[s] if counts[s] is not None else "").strip())
    for s in given:
        count = counts[s]
        try:
            over = count is not None and float(count) > int(fr["quality_max"])
        except (TypeError, ValueError):
            over = False  # not a number: the sport's own check below says so
        if over:
            raise BadInput(plan_fitness.TEXT_QUALITY.format(n=int(fr["quality_max"])))
    end = plan_fitness.end_for(today, int(n) if n is not None else int(fr["block_weeks"]))
    lead = plan_fitness.lead_fields(names)
    # every other argument as a plan of several sports reads it (its checks and texts), on the block's horizon
    base = plan_inputs(
        today,
        plan_fitness.horizon(end).isoformat(),
        race_distance=lead["race_distance"] if lead["sport"] == "run" else "",
        distance_km="" if lead["distance_m"] is None else f"{float(lead['distance_m']) / 1000.0:g}",
        sport=lead["sport"],
        plan_sports=",".join(names),
        **common,
    )
    inputs = dataclasses.replace(
        base,
        goal=plan_fitness.GOAL,
        plan_sports=tuple(s for s in plan_fitness.ORDER if s in names),
        target_hours=total if total is not None else round(math.fsum(h for _s, h in split), 2),
        sport_hours=tuple(sorted(split, key=lambda x: plan_fitness.ORDER.index(x[0]))),
        quality_given=tuple(s for s in given if s in names),
    )
    inputs = plan_fitness.run_numbers(inputs)  # the runs' numbers as the plan uses them (the echo shows them)
    try:
        pe.check_inputs(inputs)
    except pe.PlanError as exc:
        raise BadInput(str(exc)) from None
    return inputs


def stored_day(inputs: pe.PlanInputs) -> dt.date:
    """The day a plan runs to, as the store keeps it (plans.race_date; an active plan is finished after it): the
    A race's date, a fitness plan's last day."""
    return plan_fitness.block_end(inputs) if inputs.goal != "race" else inputs.race_date


def _days_text(days: Iterable[int]) -> str:
    return ", ".join(pe.WEEKDAYS[d] for d in sorted(set(days))) or "none"


DAY_NOUNS = {"run": "run", "bike": "ride", "swim": "swim"}


def check_days_left(
    inputs: pe.PlanInputs,
    rest_given: bool,
    given: Mapping[str, bool],
    shown: Optional[Mapping[str, Tuple[int, ...]]] = None,
) -> None:
    """BadInput when a planned sport has no day left once the rest days are taken out, naming the arguments
    (1.2, live test A2: "no swim day is left once the rest days are taken out" came back for rest days the athlete
    never gave): the sport's day list as given (or the default it fell back to: `shown`, else the plan's) and
    rest_days as given (or, not given, the days it came to)."""
    rest = set(inputs.rest_days)
    for sport in inputs.sports:
        name = f"{sport}_days"
        days = (
            inputs.run_days
            if sport == "run"
            else inputs.bike_days or inputs.run_days
            if sport == "bike"
            else inputs.swim_days
        )
        if set(days) - rest:
            continue
        days = tuple((shown or {}).get(sport, days))
        if given.get(sport):
            own = f"{name} ({_days_text(days)})"
        elif sport == "bike":
            own = f"bike_days (not given, so run_days: {_days_text(days)})"
        else:
            own = f"{name} (not given, so {_days_text(days)})"
        how = (
            f"rest_days ({_days_text(rest)})"
            if rest_given
            else f"the rest days (rest_days not given, so {_days_text(rest)}: the days in none of the plan's day lists)"
        )
        raise BadInput(
            f"no {DAY_NOUNS[sport]} day is left once the rest days are taken out: every day of {own} is "
            f"in {how}; give other {name} or rest_days"
        )


# --- triathlon and multisport inputs (v4, step D) ------------------------------------------------------------


def tri_fields(
    race_distance: Any, distance_km: Any, tri_preset: Any, legs: Any, brick_day: Any
) -> Tuple[Dict[str, Any], str]:
    """A triathlon's PlanInputs fields (tri_preset or legs_m, brick_day) and its race_distance (the preset's
    name, or custom for legs), or BadInput."""
    preset = str(tri_preset if tri_preset is not None else "").strip().lower()
    legs_text = str(legs if legs is not None else "").strip()
    if bool(preset) == bool(legs_text):
        raise BadInput(
            "a triathlon needs tri_preset (sprint, olympic, 70.3 or full) or legs (swim,bike,run in km), not both"
        )
    if str(distance_km or "").strip():
        raise BadInput("a triathlon takes tri_preset or legs, not distance_km")
    distance = str(race_distance or "").strip().lower()
    out: Dict[str, Any] = {}
    if preset:
        if preset not in plan_tri.PRESET_NAMES:
            raise BadInput("tri_preset must be sprint, olympic, 70.3 or full")
        out["tri_preset"] = preset
    else:
        try:
            parsed = plan_tri.parse_legs(legs_text)
        except plan_tri.TriInputError as exc:
            raise BadInput(str(exc)) from None
        out["legs_m"] = (float(parsed.swim_m), float(parsed.bike_m), float(parsed.run_m))
    if distance not in ("", "marathon", "custom", preset):
        raise BadInput("race_distance is for running; a triathlon takes tri_preset or legs")
    if str(brick_day or "").strip():
        out["brick_day"] = parse_weekday(brick_day, "brick_day")
    return out, preset or "custom"


def swim_fields(swim: Mapping[str, Any]) -> Dict[str, Any]:
    """The swim arguments of a multisport plan as PlanInputs fields (only those given; the planner's defaults
    otherwise), or BadInput."""
    out: Dict[str, Any] = {}
    days = parse_days(swim.get("swim_days", ""), "swim_days")
    if days is not None:
        out["swim_days"] = days
    if str(swim.get("long_swim_day") or "").strip():
        out["long_swim_day"] = parse_weekday(swim["long_swim_day"], "long_swim_day")
        out["long_swim_day_given"] = True  # a given Sunday too (F6)
    try:
        if str(swim.get("swim_quality") or "").strip():
            out["swim_quality"] = int(str(swim["swim_quality"]).strip())
        if str(swim.get("max_long_swim_m") or "").strip():
            out["max_long_swim_m"] = float(str(swim["max_long_swim_m"]).strip())
    except ValueError:
        raise BadInput("swim_quality and max_long_swim_m must be numbers") from None
    if not math.isfinite(float(out.get("max_long_swim_m", 0.0))):
        raise BadInput("max_long_swim_m must be a number")
    threshold = parse_swim_threshold(swim.get("swim_threshold", ""))
    if threshold is not None:
        out["swim_threshold_s"] = threshold
    pool = parse_pool_length(swim.get("pool_length", ""))
    if pool is not None:
        out["pool_length_m"] = pool
    return out


# --- swim inputs (v4, step C) ------------------------------------------------------------------------------------

SWIM_ARGS = ("swim_days", "long_swim_day", "swim_quality", "max_long_swim_m", "swim_threshold", "pool_length")
POOL_LENGTHS = {"25m": 25.0, "25": 25.0, "50m": 50.0, "50": 50.0, "25yd": 22.86}
_SWIM_DISTANCE_RE = re.compile(r"([0-9]{1,5}(?:\.[0-9]{1,3})?)\s*(km|m)?", re.ASCII)
_SWIM_PACE_RE = re.compile(r"([0-9]):([0-5][0-9])", re.ASCII)


def parse_swim_distance(value: Any) -> float:
    """A swim's distance in metres: distance_km as km ("3.8") or with a unit ("3800m", "3.8km")."""
    text = str(value if value is not None else "").strip().lower().replace(" ", "")
    m = _SWIM_DISTANCE_RE.fullmatch(text)
    if not m:
        raise BadInput("a swim needs distance_km, for example 3.8 (km) or 3800m")
    number = float(m.group(1))
    meters = number if m.group(2) == "m" else number * 1000.0
    lo, hi = (float(x) for x in plan_swim.SWIM_RULES["distance_m"])
    if not lo <= meters <= hi:
        raise BadInput(f"a swim's distance_km must be from {lo / 1000:g} to {hi / 1000:g}")
    return round(meters, 1)


def parse_swim_threshold(value: Any) -> Optional[float]:
    """swim_threshold "M:SS" per 100 m -> seconds, or None (empty: estimated from the recent pool swims)."""
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    m = _SWIM_PACE_RE.fullmatch(text)
    if not m:
        raise BadInput("swim_threshold must be M:SS per 100 m, for example 1:45")
    return float(int(m.group(1)) * 60 + int(m.group(2)))


def parse_pool_length(value: Any) -> Optional[float]:
    text = str(value if value is not None else "").strip().lower().replace(" ", "")
    if not text:
        return None
    if text not in POOL_LENGTHS:
        raise BadInput("pool_length must be 25m, 50m or 25yd")
    return POOL_LENGTHS[text]


def swim_inputs(
    today: dt.date,
    race_date: Any,
    race_distance: Any,
    goal_time: Any,
    b_races: Any,
    rest_days: Any,
    blocked_dates: Any,
    overrides: Any,
    course_id: Any,
    distance_km: Any,
    swim_days: Any = "",
    long_swim_day: Any = "",
    swim_quality: Any = "",
    max_long_swim_m: Any = "",
    swim_threshold: Any = "",
    pool_length: Any = "",
) -> pe.PlanInputs:
    """PlanInputs of a swim A race (sport swim), or BadInput. The run arguments other than rest_days do not apply
    (race_distance stays empty, marathon or custom)."""
    race = parse_date(race_date, "race_date")
    if not MIN_PLAN_DAYS <= (race - today).days <= MAX_PLAN_DAYS:
        raise BadInput(f"race_date must be {MIN_PLAN_DAYS} to {MAX_PLAN_DAYS} days from today")
    if str(race_distance or "marathon").strip().lower() not in ("marathon", "custom"):
        raise BadInput("race_distance is for running; a swim takes distance_km")
    if parse_course_id(course_id) is not None:
        raise BadInput("course_id (race pacing) is for running")
    distance_m = parse_swim_distance(distance_km)
    defaults = pe.PlanInputs(race_date=race)
    rest = parse_days(rest_days, "rest_days")
    days = parse_days(swim_days, "swim_days")
    rest_t = rest if rest is not None else (tuple(d for d in range(7) if d not in days) if days else defaults.rest_days)
    days_t = days if days is not None else tuple(d for d in defaults.swim_days if d not in rest_t)
    try:
        quality = int(str(swim_quality).strip()) if str(swim_quality or "").strip() else defaults.swim_quality
        long_max = (
            float(str(max_long_swim_m).strip()) if str(max_long_swim_m or "").strip() else defaults.max_long_swim_m
        )
    except ValueError:
        raise BadInput("swim_quality and max_long_swim_m must be numbers") from None
    if not math.isfinite(long_max):
        raise BadInput("max_long_swim_m must be a number")
    b = parse_b_races(b_races)
    if any(not today < x.date < race for x in b):
        raise BadInput("every B race must be after today and before race_date")
    long_given = bool(str(long_swim_day or "").strip())  # a given Sunday too (verifier of final6, F6)
    long_day = parse_weekday(long_swim_day, "long_swim_day") if long_given else defaults.long_swim_day
    inputs = pe.PlanInputs(
        race_date=race,
        race_distance="custom",
        goal_time_s=parse_goal(goal_time),
        b_races=b,
        rest_days=rest_t,
        run_days=tuple(d for d in range(7) if d not in rest_t),
        blocked_dates=parse_blocked(blocked_dates),
        overrides=parse_overrides(overrides),
        sport="swim",
        distance_m=distance_m,
        swim_days=days_t,
        long_swim_day=long_day,
        long_swim_day_given=long_given,
        swim_quality=quality,
        max_long_swim_m=long_max,
        swim_threshold_s=parse_swim_threshold(swim_threshold),
        pool_length_m=parse_pool_length(pool_length),
    )
    check_days_left(
        inputs, rest is not None, {"swim": days is not None}, None if days is not None else {"swim": defaults.swim_days}
    )
    try:
        pe.check_inputs(inputs)
    except pe.PlanError as exc:
        raise BadInput(str(exc)) from None
    return inputs


def swim_activities(activities: Any, today: dt.date) -> Tuple[pe.SwimActivity, ...]:
    """Every swim of the history weeks up to today: day, metres, moving seconds (else the duration), pool or open
    water (the type key), and the pool's length in metres. The activity list gives poolLength in centimetres
    (2500.0 for 25 m, 2286.0 for 25 yd, with unitOfPoolLength's factor 100 or 91.44 cm per unit); a value of 100 or
    less is read as already in the pool's unit. Names are never read."""
    first = pe.monday(today) - dt.timedelta(days=7 * HISTORY_WEEKS)
    out = []
    for a in activities if isinstance(activities, list) else []:
        if not isinstance(a, dict):
            continue
        key = str(sc.dig(a, "activityType", "typeKey") or "").lower()
        if sc.sport_group(key) != "swim":
            continue
        day = _activity_day(a)
        meters = sc.num(a.get("distance"))
        secs = sc.num(a.get("movingDuration")) or sc.num(a.get("duration"))
        if (
            day is None
            or not first <= day <= today
            or meters is None
            or not 0 < meters <= 30_000
            or secs is None
            or not 0 < secs <= 86400
        ):
            continue
        pool = "open_water" not in key
        length: Optional[float] = None
        raw = sc.num(a.get("poolLength"))
        factor = sc.num(sc.dig(a, "unitOfPoolLength", "factor")) or 100.0
        if pool and raw is not None and raw > 0:
            meters_pool = raw / 100.0 if raw > 100 else raw * factor / 100.0
            length = round(meters_pool, 2) if 10 <= meters_pool <= 100 else None
        out.append(pe.SwimActivity(day, float(meters), float(secs), pool, length))
    return tuple(sorted(out, key=lambda s: (s.date, s.meters, s.moving_s)))


def _activity_day(a: Mapping[str, Any]) -> Optional[dt.date]:
    text = a.get("startTimeLocal")
    if isinstance(text, str) and _DATE_RE.match(text[:10]):
        try:
            return dt.date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None
