"""The multisport coordinator's rules: MULTI_RULES, SPORT_INVARIANTS, the input checks, each sport's inputs and check_combined."""

from __future__ import annotations

import dataclasses
from typing import Any, Dict, Mapping, Optional, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_sports
import plan_swim
import plan_tri


# --- inputs ----------------------------------------------------------------------------------------------------

TEXT_SPORT = "sport must be run, bike, swim or tri"


def check_inputs(i: pe.PlanInputs) -> None:
    """The inputs of a plan plan_engine hands over (multisport); PlanError with a fixed text. A bike A race with
    rides only is checked by plan_ride, a swim A race with swims only by plan_swim, a triathlon or a plan of several
    sports by check_combined."""
    if i.sport not in plan_sports.SPORTS and i.sport != "tri":
        raise pe.PlanError(TEXT_SPORT)
    sports = i.sports
    if not sports or any(s not in plan_sports.SPORTS for s in sports) or len(set(sports)) != len(sports):
        raise pe.PlanError("plan_sports must name run, bike or swim, each once")
    if i.sport != "tri" and i.sport not in sports:
        raise pe.PlanError("plan_sports must include the race's own sport")
    if combined(i):
        check_combined(i)
        return
    if i.quality_given:
        raise pe.PlanError(pe.TEXT_QUALITY_GIVEN)
    if i.tri_preset is not None or i.legs_m is not None or i.brick_day is not None:
        raise pe.PlanError(TEXT_TRI_ONLY)
    if i.sport == "swim":
        _check_swim(i)
        return
    pr.check_ride_inputs(i)


def _check_swim(i: pe.PlanInputs) -> None:
    """A swim A race: swims only, no ride inputs, then plan_swim's own checks."""
    if i.sports != ("swim",):
        raise pe.PlanError(
            "a swim race's plan schedules swims only so far: plan_sports swim (runs and rides on the "
            "Garmin calendar count as fixed sessions)"
        )
    if i.bike_days or i.long_ride_day is not None or i.bike_quality is not None or i.max_long_ride_min is not None:
        raise pe.PlanError(
            "bike_days, long_ride_day, bike_quality and max_long_ride_min are for a plan that "
            "schedules rides (plan_sports bike)"
        )
    plan_swim.check_inputs(i)


MULTI_RULES: Dict[str, Any] = {
    # quality sessions a week per sport when the input is its default (quality_per_week 2, bike_quality None,
    # swim_quality 2). A triathlon: one per sport (all presets), since one hard session a day and D5 never fit
    # 2/2/2 with three long sessions. A brick week keeps one run quality session when a layout fits it (one hard
    # session a day, D5, nothing hard the day before or after the brick); when none fits, its defaulted count steps
    # down as any other (the ladder, in MultiLayout.turn_order's order: a run and a swim that do not both fit take
    # turns week by week) and the brick run stands for it (warning brick_run_quality).
    "tri_quality": {
        "sprint": {"swim": 1, "bike": 1, "run": 1},
        "olympic": {"swim": 1, "bike": 1, "run": 1},
        "70.3": {"swim": 1, "bike": 1, "run": 1},
        "full": {"swim": 1, "bike": 1, "run": 1},
    },
    "brick_week_run_quality": 1,
    # D-hard (owner's Claude-app test): at most this many days in a row hold a hard or long session of any sport
    # (D5 alone let a land and a water day alternate: a quality ride, a long swim, a quality run on three days);
    # the long pair is two, so the days around it hold none. A layout constraint first; a week no layout fits
    # with it is laid out without it (warning hard_days_relaxed names the days)
    "max_hard_days_in_a_row": 2,
    # another multisport plan: the race's sport keeps its own default (2), each other sport 1
    "race_quality": 2,
    "support_quality": 1,
    # the defaults step down in this order, one session at a time, when a week has no layout
    "ladder": ["swim", "run", "bike"],
    # the sports whose quality sessions take turns when a normal week holds one of them but not both
    # (MultiLayout.turn_order); the ride keeps its place, last: a turn given away cost a ride week on two ride
    # days its second ride (its only day beside the long ride) and the bike chain fell week after week
    "turns": ["swim", "run"],
    # the long ride's cap in a triathlon (the plan's volume model): 4 h sprint and olympic, 5 h 70.3, 6 h full;
    # a ride that supports another race: 3 h
    "tri_long_ride_s": {"sprint": 14400.0, "olympic": 14400.0, "70.3": 18000.0, "full": 21600.0},
    # 1.2.0 live test (B2): the long ride's floor in a triathlon, x the bike leg's duration (RIDE_RULES)
    "tri_long_ride_of_leg": pr.RIDE_RULES["tri_long_ride_of_leg"],
    # 1.2.0 live test (B4): a triathlon sport whose longest long session is under this share of what its leg
    # needs warns long_short_of_race (plan_multi.long_short_of_race)
    "long_of_race_warn": 0.8,
    # 1.2.0 live test (B4): a cut long ride yields to one easy ride over this share of the week (RIDE_RULES)
    "cut_long_yield_share": pr.RIDE_RULES["cut_long_yield_share"],
    "support_long_ride_s": 10800.0,
    # the race distance a sport's planner follows when it is not the race's sport (its long-session caps):
    # runs as for a 10K, rides as for a 60 km ride, swims as for 1500 m
    "support_run_distance": "10k",
    "support_bike_m": 60000.0,
    "support_swim_m": 1500.0,
    # rules v5 (C7): a supporting sport whose biggest planned week is this many times its start or more says so
    # (warning support_ramp): it builds beside the race's own sport, on the ceiling of a race of its own
    "support_ramp_warn": 1.25,
    # a new runner in a multisport plan (no run in the last 4 weeks): starts at 15 km a week (warning sport_new)
    "run_start_m": 15000.0,
    # rule 12, combined: cut steps (easy run 1 km, easy ride 5 min, easy swim 200 m; a long session 5% of its
    # week's target) and floors (easy run: easy_min_km; easy ride 45 min; easy swim SWIM_RULES floor_m; every
    # sport's week not under acwr min_keep_of_target x its target)
    "cut": {"run_easy_m": 1000.0, "bike_easy_s": 300.0, "swim_easy_m": 200.0, "long_share": 0.05},
    "peak_ceiling": 1.3,  # split_peak's ceiling on each sport's own history (the run's of_max_week)
    # feasibility: the fewest weeks per preset (fail below)
    "min_weeks": {"sprint": 6, "olympic": 8, "70.3": 12, "full": 16},
}


SPORT_ORDER: Tuple[str, ...] = ("run", "bike", "swim")  # ties in the load cut; the answer's by_sport order


PLACE_ORDER: Tuple[str, ...] = ("swim", "bike", "run")  # placement: swims (the fewest days), rides, runs


TEXT_TRI_ONLY = "tri_preset, legs and brick_day are for a triathlon (sport tri)"


# the per-sport invariants each planner checks on its own sessions (ids prefixed "<sport>.")
SPORT_INVARIANTS: Tuple[str, ...] = (
    "growth_cap",
    "deload_depth",
    "deload_lower",
    "long_cap",
    "long_step",
    "peak_long_timing",
    "easy_share",
    "peak_ceiling",
    "bands_match_roles",
    "a_taper",
    "last_quality",
)


def combined(i: pe.PlanInputs) -> bool:
    """A plan the coordinator builds: a triathlon, or more than one sport scheduled."""
    return i.sport == "tri" or len(i.sports) > 1 or i.goal != "race"  # 1.2.2: a fitness plan of any sports


def tri_legs(i: pe.PlanInputs) -> "plan_tri.Legs":
    if i.legs_m is not None:
        return plan_tri.Legs(
            pe.Meters(float(i.legs_m[0])), pe.Meters(float(i.legs_m[1])), pe.Meters(float(i.legs_m[2]))
        )
    return plan_tri.preset(str(i.tri_preset)).legs


def _run_speed(snap: pe.Snapshot) -> Optional[float]:
    meters = seconds = 0.0
    for a in snap.activity_load:
        if a.sport == "run" and a.meters > 0 and a.seconds > 0 and a.date <= snap.today:
            meters += float(a.meters)
            seconds += float(a.seconds)
    return meters / seconds if seconds > 0 else None


def _swim_pace(snap: pe.Snapshot) -> Optional[float]:
    speed = plan_swim.mean_speed(snap)
    return 100.0 / speed if speed else None


def tri_preset_of(i: pe.PlanInputs, snap: pe.Snapshot) -> str:
    """The preset a triathlon follows: tri_preset, or for custom legs the nearest by estimated race time."""
    if i.tri_preset is not None:
        return i.tri_preset
    bike = pb.ride_speed(snap)
    run = _run_speed(snap)
    return plan_tri.nearest_preset(
        tri_legs(i),
        _swim_pace(snap),
        pe.MetersPerSecond(bike) if bike else None,
        pe.MetersPerSecond(run) if run else None,
    )


def _defaulted(i: pe.PlanInputs) -> Dict[str, bool]:
    """Per sport: its quality input is the default (the coordinator's default then applies). A run or swim count
    the athlete gave (quality_given) is never the default, even when it equals the sport-alone default 2 (F5)."""
    return {
        "run": "run" not in i.quality_given and i.quality_per_week == 2,
        "bike": i.bike_quality is None,
        "swim": "swim" not in i.quality_given and i.swim_quality == 2,
    }


def resolved_quality(i: pe.PlanInputs, preset_name: Optional[str]) -> Dict[str, int]:
    """Quality sessions a week per planned sport: the input, or the coordinator's default (MULTI_RULES)."""
    given = {"run": i.quality_per_week, "bike": i.bike_quality, "swim": i.swim_quality}
    out: Dict[str, int] = {}
    for s in i.sports:
        if not _defaulted(i)[s]:
            out[s] = int(given[s] or 0)
        elif preset_name is not None:
            out[s] = int(MULTI_RULES["tri_quality"][preset_name][s])
        else:
            # 1.2.2: a fitness plan has no race's own sport (every sport one quality session a week)
            own = s == i.sport and i.goal == "race"
            out[s] = int(
                MULTI_RULES["support_quality"]
                if not own
                else pr.default_bike_quality(i)
                if s == "bike"
                else MULTI_RULES["race_quality"]
            )
    return out


def sport_b_races(i: pe.PlanInputs, sport: str) -> Tuple[pe.BRace, ...]:
    """The B races one sport's planner plans around in a multisport plan (D5, plan_engine.b_race_blocks): a run
    or bike B race the runs and rides, a swim B race the swims, a triathlon B race all three."""
    return tuple(b for b in i.b_races if pe.b_race_blocks(b.kind, sport))


def sub_inputs(i: pe.PlanInputs, sport: str, quality: Optional[Mapping[str, int]] = None) -> pe.PlanInputs:
    """The inputs of one sport's planner in a multisport plan: the race (the leg of a triathlon, the A race when
    it is this sport's, else MULTI_RULES' supporting distance), this sport's own days and limits, the shared
    days, rest days and blocked dates, and the B races that shape this sport (sport_b_races). The overrides are
    the coordinator's (apply_overrides below), never a planner's own."""
    legs = tri_legs(i) if i.sport == "tri" else None
    race = i.sport == sport
    q = quality or {}
    base = pe.PlanInputs(
        race_date=i.race_date,
        run_days=i.run_days,
        rest_days=i.rest_days,
        blocked_dates=i.blocked_dates,
        b_races=sport_b_races(i, sport),
    )
    goal = i.goal_time_s if race else None
    if sport == "run":
        if legs is not None:
            dist: Dict[str, Any] = {
                "race_distance": "custom",
                "distance_m": min(42195.0, max(3000.0, float(legs.run_m))),
            }
        elif race:
            dist = {"race_distance": i.race_distance, "distance_m": i.distance_m}
        else:
            dist = {"race_distance": str(MULTI_RULES["support_run_distance"])}
        return dataclasses.replace(
            base,
            goal_time_s=goal,
            long_run_day=i.long_run_day,
            quality_per_week=int(q.get("run", i.quality_per_week)),
            max_long_km=i.max_long_km,
            long_share=i.long_share,
            **dist,
        )
    if sport == "bike":
        # a triathlon's bike leg at least the bike planner's shortest event (a 5-19 km custom leg follows a 20 km
        # ride's rules, as the run and swim legs follow their planners' shortest races)
        bike_min_m = float(pb.RULES["event_km"][0]) * 1000.0
        bike_m = (
            max(bike_min_m, float(legs.bike_m))
            if legs is not None
            else (i.distance_m if race else float(MULTI_RULES["support_bike_m"]))
        )
        return dataclasses.replace(
            base,
            sport="bike",
            race_distance="custom",
            distance_m=bike_m,
            goal_time_s=goal,
            plan_sports=("bike",),
            bike_days=i.bike_days,
            long_ride_day=i.long_ride_day,
            bike_quality=q.get("bike", i.bike_quality),
            max_long_ride_min=i.max_long_ride_min,
        )
    swim_m = (
        max(400.0, float(legs.swim_m))
        if legs is not None
        else (i.distance_m if race else float(MULTI_RULES["support_swim_m"]))
    )
    return dataclasses.replace(
        base,
        sport="swim",
        race_distance="custom",
        distance_m=swim_m,
        goal_time_s=goal,
        plan_sports=("swim",),
        swim_days=i.swim_days,
        long_swim_day=i.long_swim_day,
        long_swim_day_given=i.long_swim_day_given,
        swim_quality=min(2, int(q.get("swim", i.swim_quality))),
        max_long_swim_m=i.max_long_swim_m,
        swim_threshold_s=i.swim_threshold_s,
        pool_length_m=i.pool_length_m,
    )


def check_combined(i: pe.PlanInputs) -> None:
    """A multisport plan's inputs (PlanError with a fixed text): the shared ones here, each planned sport's own
    through its planner's checks on its sub_inputs (the same input names)."""
    sports = i.sports
    days_ok = all(set(x) <= set(range(7)) for x in (i.run_days, i.rest_days, i.bike_days, i.swim_days))
    if not days_ok:
        raise pe.PlanError("run_days, bike_days, swim_days and rest_days are weekdays")
    for name, d in (
        ("long_run_day", i.long_run_day),
        ("long_ride_day", i.long_ride_day),
        ("long_swim_day", i.long_swim_day),
        ("brick_day", i.brick_day),
    ):
        if d is not None and d not in range(7):
            raise pe.PlanError(f"{name} must be a weekday")
    for b in i.b_races:  # 1.2: every kind; each planner plans around those that shape its sport (D5)
        if b.kind not in pe.B_RACE_KINDS:
            raise pe.PlanError(pe.TEXT_B_RACE_KIND)
    for o in i.overrides:  # 1.2: routed to their sport's planner by the coordinator (apply_overrides)
        if o.kind not in pe.OVERRIDE_KINDS:
            raise pe.PlanError("unknown override kind")
        if o.sport is not None and o.sport not in plan_sports.SPORTS:
            raise pe.PlanError("an override sport must be run, bike or swim")
    if i.course_id is not None or i.easy_band_slowdown:
        raise pe.PlanError("course_id and easy_band_slowdown are for running plans")
    if "bike" not in sports and (
        i.bike_days or i.long_ride_day is not None or i.bike_quality is not None or i.max_long_ride_min is not None
    ):
        raise pe.PlanError(
            "bike_days, long_ride_day, bike_quality and max_long_ride_min are for a plan that "
            "schedules rides (plan_sports bike)"
        )
    given = i.quality_given
    if (
        len(set(given)) != len(given)
        or not set(given) <= {"run", "bike", "swim"} & set(sports)
        or ("bike" in given and i.bike_quality is None)
    ):
        raise pe.PlanError(pe.TEXT_QUALITY_GIVEN)
    if "swim" not in sports and i._swim_echo():
        raise pe.PlanError(pe.TEXT_SWIM_INPUTS)
    if i.sport == "tri":
        if (i.tri_preset is None) == (i.legs_m is None):
            raise pe.PlanError("a triathlon needs tri_preset (sprint, olympic, 70.3 or full) or legs, not both")
        try:
            if i.tri_preset is not None:
                plan_tri.preset(i.tri_preset)
            else:
                plan_tri.validate_legs(tri_legs(i))
        except plan_tri.TriInputError as exc:
            raise pe.PlanError(str(exc)) from None
        if i.race_distance != (i.tri_preset or "custom") or i.distance_m is not None:
            raise pe.PlanError("a triathlon takes tri_preset or legs, not race_distance or distance_km")
        lo, hi = (int(x) for x in MULTI_RULES_TRI_GOAL_S)
        if i.goal_time_s is not None and not lo <= i.goal_time_s <= hi:
            raise pe.PlanError(f"a triathlon's goal_time must be from {pe.hms(lo)} to {pe.hms(hi)}")
        if i.brick_day is not None and not {"bike", "run"} <= set(sports):
            raise pe.PlanError("brick_day needs bike and run in plan_sports")
    elif i.tri_preset is not None or i.legs_m is not None or i.brick_day is not None:
        raise pe.PlanError(TEXT_TRI_ONLY)
    q = {"run": i.quality_per_week, "bike": i.bike_quality if i.bike_quality is not None else 1, "swim": i.swim_quality}
    for s in sports:
        sub = sub_inputs(i, s, q)
        if s == "run":
            pe.check_inputs(sub)
        elif s == "bike":
            check_inputs(sub)
        else:
            plan_swim.check_inputs(sub)


MULTI_RULES_TRI_GOAL_S = (1800, 17 * 3600)  # a triathlon's goal_time: 0:30:00 to 17:00:00 (a full's cut-off)


# the quality roles of each sport (quality_said), and the warnings that say why a week has none of them
QUALITY_OF = {
    "run": frozenset(pe.QUALITY_ROLES),
    "bike": frozenset(pb.QUALITY_ROLES),
    "swim": frozenset(plan_swim.QUALITY_SWIMS),
}


QUALITY_NOUN = {"run": "quality runs", "bike": "quality rides", "swim": "quality swims"}


QUALITY_FIELDS: Dict[str, str] = {"run": "quality_per_week", "bike": "bike_quality", "swim": "swim_quality"}
