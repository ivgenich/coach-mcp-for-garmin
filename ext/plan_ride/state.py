"""The ride planner's inputs and state: RIDE_RULES, the input checks, the ride days, BikePlan and the start."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Set

import plan_bike as pb
import plan_engine as pe
import plan_sports


EPS_S = 1.0  # rounding slack for the invariants, in seconds


DELOAD_LEFTOVER_SAID_S = 900.0  # a deload with no easy ride says a leftover from 15 min (_say_small_leftover)


DEFAULT_LONG_RIDE_DAY = 5  # Saturday


DEFAULT_BIKE_QUALITY = 2


# rules v5 (1.2.2): a bike A race on this many ride days or fewer plans one quality ride a week when bike_quality
# is not given, so a normal week keeps an easy ride beside the long ride and the quality ride (two quality rides
# and the long ride took all three days, and every week ended short: volume_capped); a count given is kept
FEW_RIDE_DAYS = 3


FEW_RIDE_DAYS_BIKE_QUALITY = 1


# the bike planner's rules from the coordinator's table (plan_multi.MULTI_RULES holds both keys too, as these)
RIDE_RULES: Dict[str, Any] = {
    # 1.2.0 live test (B2): in a triathlon the longest recent ride is the long ride's floor only up to this many
    # times the bike leg's estimated duration (a sprint's 20 km leg about 1.5 h, an olympic's 40 km about 3 h;
    # a 70.3's and a full's are over their caps), so a short race's long ride leaves room for the quality ride
    "tri_long_ride_of_leg": 2.0,
    # 1.2.0 live test (B4): a long ride history_floor cut yields to one easy ride (_event_long_yields) only when
    # the week's leftover beside it is over this share of the week
    "cut_long_yield_share": 0.10,
}


_FALLBACK_TEXT = {
    "q2_dropped": "the second quality ride did not fit without two hard days in a row",
    "q1_dropped": "the quality ride became an easy ride to keep hard days apart",
    "long_dropped": "no day for the long ride without two hard days in a row (or the days are blocked)",
}


def check_ride_inputs(i: pe.PlanInputs) -> None:
    """A bike A race with rides only (check_inputs has checked the sports and what every such plan refuses)."""
    if i._swim_echo():
        raise pe.PlanError(pe.TEXT_SWIM_INPUTS)
    br = pb.RULES
    if i.race_distance != "custom":
        raise pe.PlanError("a bike race takes distance_km (or a goal_time, its duration), not race_distance")
    if i.distance_m is None and not i.goal_time_s:
        raise pe.PlanError("a bike race needs distance_km or goal_time (its expected duration)")
    lo_km, hi_km = (float(x) for x in br["event_km"])
    if i.distance_m is not None and not (
        math.isfinite(i.distance_m) and lo_km * 1000.0 - 1e-6 <= i.distance_m <= hi_km * 1000.0 + 1e-6
    ):
        raise pe.PlanError(f"a bike race's distance_km must be from {lo_km:g} to {hi_km:g}")
    lo_s, hi_s = (int(x) for x in br["event_s"])
    if i.goal_time_s is not None and not lo_s <= i.goal_time_s <= hi_s:
        raise pe.PlanError(f"a bike race's goal_time must be from {pe.hms(lo_s)} to {pe.hms(hi_s)}")
    for b in i.b_races:  # v4 (step E): a B race of any kind (a swim one is not planned around: D5)
        if b.kind not in pe.B_RACE_KINDS:
            raise pe.PlanError(pe.TEXT_B_RACE_KIND)
    for o in i.overrides:  # v4 (step E): the move and reduce overrides (plan_sport_overrides)
        if o.kind not in pe.OVERRIDE_KINDS:
            raise pe.PlanError("unknown override kind")
    if i.course_id is not None:
        raise pe.PlanError("course_id (race pacing) is for running races")
    if i.easy_band_slowdown:
        raise pe.PlanError("easy_band_slowdown is for running plans")
    if (
        not set(i.run_days) <= set(range(7))
        or not set(i.rest_days) <= set(range(7))
        or not set(i.bike_days) <= set(range(7))
    ):
        raise pe.PlanError("run_days, bike_days and rest_days are weekdays")
    if not ride_days(i):
        raise pe.PlanError("no ride day is left once the rest days are taken out")
    if i.long_ride_day is not None and i.long_ride_day not in range(7):
        raise pe.PlanError("long_ride_day must be a weekday")
    if i.bike_quality is not None and not 0 <= i.bike_quality <= 2:
        raise pe.PlanError("bike_quality must be 0, 1 or 2")
    lo_m, hi_m = (int(x) for x in br["max_long_ride_min"])
    if i.max_long_ride_min is not None and not (
        math.isfinite(i.max_long_ride_min) and lo_m <= i.max_long_ride_min <= hi_m
    ):
        raise pe.PlanError(f"max_long_ride_min must be from {lo_m} to {hi_m}")


def ride_days(i: pe.PlanInputs) -> Set[int]:
    """The weekdays rides go on: bike_days (else the training days, run_days) without the rest days."""
    return set(i.bike_days or i.run_days) - set(i.rest_days)


def long_ride_day(i: pe.PlanInputs) -> int:
    return DEFAULT_LONG_RIDE_DAY if i.long_ride_day is None else i.long_ride_day


def default_bike_quality(i: pe.PlanInputs) -> int:
    """A bike A race's quality rides a week when bike_quality is not given: 2, or 1 on FEW_RIDE_DAYS ride days
    or fewer."""
    return FEW_RIDE_DAYS_BIKE_QUALITY if len(ride_days(i)) <= FEW_RIDE_DAYS else DEFAULT_BIKE_QUALITY


def bike_quality(i: pe.PlanInputs) -> int:
    return default_bike_quality(i) if i.bike_quality is None else i.bike_quality


def long_ride_weekday(i: pe.PlanInputs) -> int:
    """The long-ride day, or the ride day nearest to it (the later of two equally near) when it is not one."""
    days = ride_days(i)
    pref = long_ride_day(i)
    if pref in days or not days:
        return pref
    return min(days, key=lambda d: (abs(d - pref), -d))


# --- the plan's state ------------------------------------------------------------------------------------------


@dataclasses.dataclass
class BikePlan:
    """What a bike plan is built from and checked against (the run planner's Context carries the load model)."""

    ctx: pe.Context
    targets: pb.Targets
    v0: float  # the start (s a week): the 4-week mean, or start_v0 for a new sport
    v0_recorded: float  # the 4-week mean as recorded
    new: bool  # a new sport: fixed growth steps
    longest: float  # the longest ride of the last 8 weeks (s)
    ceiling: float
    biggest: float
    cap: float  # the event's long-ride cap (s)
    event_s: Optional[float]
    assumptions: List[Dict[str, Any]]
    peak_long: float = 0.0
    built: bool = False  # the plan is built (its long rides are the ACWR's references from now on)
    # 1.2.0 app test: what holds the ceiling when a triathlon's peak split lowered it (the capped warning says it)
    ceiling_note: Optional[str] = None
    # 1.2.0 live test (B2): in a plan of several sports the longest recent ride is the long ride's floor only up to
    # what leaves the week room for its quality ride, and in a triathlon only up to tri_need_s (RIDE_RULES
    # tri_long_ride_of_leg x the bike leg's estimated duration); the normal weeks it cut (long_ride_shortened)
    tri_need_s: Optional[float] = None
    quality_room: bool = False
    floor_cut: Dict[dt.date, Set[str]] = dataclasses.field(default_factory=dict)
    # final5 open 1: an easy ride that took the minutes of an easy ride left off a run's day (_easy_rides) keeps
    # their floor (key -> s): the combined load cap never shortens it under what the 45-minute rides it stands
    # for would have kept, so leaving the run its day costs the rides nothing under the cap
    easy_floors: Dict[str, float] = dataclasses.field(default_factory=dict)

    @property
    def inputs(self) -> pe.PlanInputs:
        return self.ctx.inputs

    @property
    def today(self) -> dt.date:
        return self.ctx.snapshot.today

    def rideable(self, day: dt.date) -> bool:
        i = self.inputs
        return (
            day.weekday() in ride_days(i)
            and day not in i.blocked_dates
            and not any(f.sport == pb.SPORT for f in self.ctx.fixed.get(day, ()))
            and self.ctx.b_race_on(day) is None  # v4 (step E): no ride on a B race day
            and (self.ctx.opens_after or self.today) < day < i.race_date
            and (self.ctx.layout is None or self.ctx.layout.easy_ok(pb.SPORT, day))
        )

    def open_day(self, day: dt.date) -> bool:
        """A ride day of the plan, blocked or not."""
        return self.rideable(day) or (
            day in self.inputs.blocked_dates
            and day.weekday() in ride_days(self.inputs)
            and self.ctx.b_race_on(day) is None
            and (self.ctx.opens_after or self.today) < day < self.inputs.race_date
        )

    def event_hard(self, day: dt.date) -> bool:
        """Hard-or-long days the plan does not place: a fixed run, ride or other land session on the calendar
        that is hard or long (D5: a swim does not count) and the A race."""
        return day == self.inputs.race_date or any(
            (f.hard or f.long) and f.sport != "swim" for f in self.ctx.fixed.get(day, ())
        )


def sw(w: pe.Week) -> pe.SportWeek:
    """Week w's bike volume (created on first use)."""
    if pb.SPORT not in w.volumes:
        w.volumes[pb.SPORT] = pe.SportWeek(plan_sports.spec(pb.SPORT).unit)
    return w.volumes[pb.SPORT]


def planned_s(w: pe.Week) -> float:
    return float(sum(pb.ride_seconds(s) for s in w.sessions if s.counts and s.sport == pb.SPORT))


def _start(
    snap: pe.Snapshot, inputs: pe.PlanInputs, rules: Mapping[str, Any], basis: Optional[Mapping[str, Any]] = None
) -> BikePlan:
    """The bike plan's start from the ride history; a rebuilt plan's (`basis`: its stored plan_basis) from the
    start it was first built with, as plan_swim's and the run's, so its volume chain goes on as stored."""
    br = pb.RULES
    warnings: List[Dict[str, Any]] = []
    missing: List[str] = []
    recent = [float(x) for x in list(snap.bike_week_s)[-int(br["v0_weeks"]) :]]
    v0_rec = sum(recent) / len(recent) if recent else 0.0
    if len(recent) < int(br["v0_weeks"]):
        missing.append("bike_history_weeks")
    stored = (
        basis
        if isinstance(basis, Mapping) and basis.get("sport") == pb.SPORT and pe._number(basis.get("v0_s")) is not None
        else None
    )
    if stored is not None:
        raw = pe._number(stored.get("v0_raw_s"))  # fuzz cluster R2: a stored 0.0 (no rides recorded) is kept
        v0_rec = float(stored["v0_s"]) if raw is None else raw
    new = v0_rec < float(br["min_v0_s"])
    v0 = float(br["start_v0_s"]) if new else v0_rec
    if new:
        warnings.append(
            {
                "id": "sport_new",
                "dates": [],
                "detail": f"under {pb.minutes(float(br['min_v0_s']))} min of riding a week recorded "
                f"({pb.minutes(v0_rec)} min): the plan starts at {pb.minutes(v0)} min a week and "
                f"grows {pb.minutes(float(br['new_step_s']))} min a normal week",
            }
        )
    longest = float(snap.longest_ride_8w_s or 0.0)
    if snap.longest_ride_8w_s is None:
        missing.append("longest_ride_8w")
    if stored is not None:
        longest = float(pe._number(stored.get("longest_s")) or 0.0)
    targets = pb.targets_of(snap)
    if targets.mode != "power":
        missing.append("ftp")
        warnings.append(
            {
                "id": "bike_targets_hr" if targets.mode == "hr" else "bike_no_targets",
                "dates": [],
                "detail": "no cycling FTP from Garmin: the rides target the watch's cycling heart-rate zones"
                if targets.mode == "hr"
                else "no cycling FTP and no cycling heart-rate zones from Garmin: the rides carry no "
                "target (ride the easy ones conversationally)",
            }
        )
    event_s, how = pb.event_seconds(inputs, snap)
    assumptions: List[Dict[str, Any]] = []
    if event_s is not None:
        assumptions.append(
            {
                "id": "event_duration",
                "minutes": pb.minutes(event_s),
                "detail": f"the race takes about {pe.hms(int(round(event_s)))} ({how})",
            }
        )
    else:
        missing.append("event_duration")
    biggest = max([float(x) for x in list(snap.bike_week_s)[-int(br["history_weeks"]) :]], default=0.0)
    if stored is not None:
        biggest = float(pe._number(stored.get("biggest_s")) or 0.0)
    pc = br["peak_ceiling"]
    ceiling = max(float(pc["of_max_week"]) * biggest, v0 + float(pc["over_v0_s"]))
    fixed: Dict[dt.date, List[pe.FixedSession]] = {}
    for f in snap.fixed:
        fixed.setdefault(f.date, []).append(f)
    ctx = pe.Context(
        inputs, snap, rules, pe.Paces(None, None, rules), pe.Meters(0.0), pe.Meters(0.0), [], fixed, warnings, missing
    )
    if long_ride_weekday(inputs) != long_ride_day(inputs):
        warnings.append(
            {
                "id": "long_ride_day_not_a_ride_day",
                "dates": [],
                "detail": f"the long-ride day ({pe.WEEKDAYS[long_ride_day(inputs)]}) is not a ride day: the "
                f"long rides go on the nearest ride day ({pe.WEEKDAYS[long_ride_weekday(inputs)]})",
            }
        )
    return BikePlan(
        ctx, targets, v0, v0_rec, new, longest, ceiling, biggest, pb.long_cap_s(inputs, event_s), event_s, assumptions
    )
