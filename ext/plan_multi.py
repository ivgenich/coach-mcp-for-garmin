"""The multisport planner and coordinator (plan rules v6; since v4, 1.2.0): the plans plan_engine's run planner does not build.

plan_engine.build_plan hands a plan to build_multi() when its A race is not a run or it schedules another sport
than running (plan_engine.multisport). A bike A race plans rides (plan_sports "bike"; runs and swims on the Garmin
calendar stay fixed sessions: step B); a swim A race goes to plan_swim, which builds it whole (step C);
build_combined coordinates triathlons and plans of several sports (step D). Pure and standard library only, like
plan_engine; plan_bike holds the bike rules and the ride library, plan_swim the swim planner.

A bike plan, by the same fixed rules as a run plan where they apply (docs/training-plan.md, "Plan rules v6"):
 1. the run planner's weeks, phases and deloads (plan_engine.skeleton; week 0, the rest of this week, easy rides);
 2. weekly ride time: s0 = the mean of the last 4 full weeks; +8% per normal week at most on the last normal week
    as placed, never above max(1.3 x the biggest week of the last 8, s0 + 3 h); deload x0.78, taper x0.70 and race
    week x0.45 (pro rata to the race day) of the peak week; under 1 h a week the sport is new: the plan starts at
    1:30 and grows 30 min a normal week (warning sport_new);
 3. the long ride in normal weeks <= min(max(0.45 x the week, the longest ride of the last 8 weeks), the last
    normal week's long ride + 20 min, the event's cap: 4 h under 100 km, 5 h under 150 km, else 6 h, and
    max_long_ride_min); reduced weeks scale it; none within 14 days of the race above 0.80 x the peak long ride;
 4. quality rides by phase (sweet spot, threshold, intervals) inside their dose caps, >= 80% of the time easy;
 5. targets: % FTP, else the watch's cycling heart-rate zones, else none (D1);
 6. placement: the long ride, then the quality rides, no two hard-or-long days touching (a fixed run or ride on the
    calendar that is hard or long counts, a swim does not: D5), with the run planner's fallbacks and warnings;
 8. feasibility from the weeks, the start, the peak week and the long ride against the event's duration;
 9. the invariants checked on the finished plan; 12. the planned all-sport ACWR, ride minutes x the ride load per
    minute (the all-sport rate without one: warning load_rate_fallback), cut like the run planner's.
Step E: B races (plan_bike, the B races block), overrides (plan_sport_overrides), the what-if variants
(plan_engine.what_if_sport, which build_plan adds) and the weekly review in minutes (plan_review). Race pacing
(course_id) stays for running races (check_inputs refuses it).
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import itertools
import math
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sport_overrides as pso
import plan_sports
import plan_swim
import plan_tri

EPS_S = 1.0   # rounding slack for the invariants, in seconds
DELOAD_LEFTOVER_SAID_S = 900.0   # a deload with no easy ride says a leftover from 15 min (_say_small_leftover)
DEFAULT_LONG_RIDE_DAY = 5   # Saturday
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


# --- inputs ----------------------------------------------------------------------------------------------------

TEXT_SPORT = "sport must be run, bike, swim or tri"


def check_inputs(i: pe.PlanInputs) -> None:
    """The inputs of a plan plan_engine hands over (multisport); PlanError with a fixed text. A bike A race with
    rides only is checked here, a swim A race with swims only by plan_swim, a triathlon or a plan of several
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
    check_ride_inputs(i)


def _check_swim(i: pe.PlanInputs) -> None:
    """A swim A race: swims only, no ride inputs, then plan_swim's own checks."""
    if i.sports != ("swim",):
        raise pe.PlanError("a swim race's plan schedules swims only so far: plan_sports swim (runs and rides on the "
                           "Garmin calendar count as fixed sessions)")
    if i.bike_days or i.long_ride_day is not None or i.bike_quality is not None or i.max_long_ride_min is not None:
        raise pe.PlanError("bike_days, long_ride_day, bike_quality and max_long_ride_min are for a plan that "
                           "schedules rides (plan_sports bike)")
    plan_swim.check_inputs(i)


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
    if i.distance_m is not None and not (math.isfinite(i.distance_m)
                                         and lo_km * 1000.0 - 1e-6 <= i.distance_m <= hi_km * 1000.0 + 1e-6):
        raise pe.PlanError(f"a bike race's distance_km must be from {lo_km:g} to {hi_km:g}")
    lo_s, hi_s = (int(x) for x in br["event_s"])
    if i.goal_time_s is not None and not lo_s <= i.goal_time_s <= hi_s:
        raise pe.PlanError(f"a bike race's goal_time must be from {pe.hms(lo_s)} to {pe.hms(hi_s)}")
    for b in i.b_races:   # v4 (step E): a B race of any kind (a swim one is not planned around: D5)
        if b.kind not in pe.B_RACE_KINDS:
            raise pe.PlanError(pe.TEXT_B_RACE_KIND)
    for o in i.overrides:   # v4 (step E): the move and reduce overrides (plan_sport_overrides)
        if o.kind not in pe.OVERRIDE_KINDS:
            raise pe.PlanError("unknown override kind")
    if i.course_id is not None:
        raise pe.PlanError("course_id (race pacing) is for running races")
    if i.easy_band_slowdown:
        raise pe.PlanError("easy_band_slowdown is for running plans")
    if not set(i.run_days) <= set(range(7)) or not set(i.rest_days) <= set(range(7)) \
            or not set(i.bike_days) <= set(range(7)):
        raise pe.PlanError("run_days, bike_days and rest_days are weekdays")
    if not ride_days(i):
        raise pe.PlanError("no ride day is left once the rest days are taken out")
    if i.long_ride_day is not None and i.long_ride_day not in range(7):
        raise pe.PlanError("long_ride_day must be a weekday")
    if i.bike_quality is not None and not 0 <= i.bike_quality <= 2:
        raise pe.PlanError("bike_quality must be 0, 1 or 2")
    lo_m, hi_m = (int(x) for x in br["max_long_ride_min"])
    if i.max_long_ride_min is not None and not (math.isfinite(i.max_long_ride_min)
                                                and lo_m <= i.max_long_ride_min <= hi_m):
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
    v0: float                 # the start (s a week): the 4-week mean, or start_v0 for a new sport
    v0_recorded: float        # the 4-week mean as recorded
    new: bool                 # a new sport: fixed growth steps
    longest: float            # the longest ride of the last 8 weeks (s)
    ceiling: float
    biggest: float
    cap: float                # the event's long-ride cap (s)
    event_s: Optional[float]
    assumptions: List[Dict[str, Any]]
    peak_long: float = 0.0
    built: bool = False       # the plan is built (its long rides are the ACWR's references from now on)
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
        return (day.weekday() in ride_days(i) and day not in i.blocked_dates
                and not any(f.sport == pb.SPORT for f in self.ctx.fixed.get(day, ()))
                and self.ctx.b_race_on(day) is None   # v4 (step E): no ride on a B race day
                and (self.ctx.opens_after or self.today) < day < i.race_date
                and (self.ctx.layout is None or self.ctx.layout.easy_ok(pb.SPORT, day)))

    def open_day(self, day: dt.date) -> bool:
        """A ride day of the plan, blocked or not."""
        return self.rideable(day) or (day in self.inputs.blocked_dates and day.weekday() in ride_days(self.inputs)
                                      and self.ctx.b_race_on(day) is None
                                      and (self.ctx.opens_after or self.today) < day < self.inputs.race_date)

    def event_hard(self, day: dt.date) -> bool:
        """Hard-or-long days the plan does not place: a fixed run, ride or other land session on the calendar
        that is hard or long (D5: a swim does not count) and the A race."""
        return day == self.inputs.race_date or any(
            (f.hard or f.long) and f.sport != "swim" for f in self.ctx.fixed.get(day, ()))


def sw(w: pe.Week) -> pe.SportWeek:
    """Week w's bike volume (created on first use)."""
    if pb.SPORT not in w.volumes:
        w.volumes[pb.SPORT] = pe.SportWeek(plan_sports.spec(pb.SPORT).unit)
    return w.volumes[pb.SPORT]


def planned_s(w: pe.Week) -> float:
    return float(sum(pb.ride_seconds(s) for s in w.sessions if s.counts and s.sport == pb.SPORT))


def _start(snap: pe.Snapshot, inputs: pe.PlanInputs, rules: Mapping[str, Any],
           basis: Optional[Mapping[str, Any]] = None) -> BikePlan:
    """The bike plan's start from the ride history; a rebuilt plan's (`basis`: its stored plan_basis) from the
    start it was first built with, as plan_swim's and the run's, so its volume chain goes on as stored."""
    br = pb.RULES
    warnings: List[Dict[str, Any]] = []
    missing: List[str] = []
    recent = [float(x) for x in list(snap.bike_week_s)[-int(br["v0_weeks"]):]]
    v0_rec = sum(recent) / len(recent) if recent else 0.0
    if len(recent) < int(br["v0_weeks"]):
        missing.append("bike_history_weeks")
    stored = basis if isinstance(basis, Mapping) and basis.get("sport") == pb.SPORT \
        and pe._number(basis.get("v0_s")) is not None else None
    if stored is not None:
        raw = pe._number(stored.get("v0_raw_s"))   # fuzz cluster R2: a stored 0.0 (no rides recorded) is kept
        v0_rec = float(stored["v0_s"]) if raw is None else raw
    new = v0_rec < float(br["min_v0_s"])
    v0 = float(br["start_v0_s"]) if new else v0_rec
    if new:
        warnings.append({"id": "sport_new", "dates": [],
                         "detail": f"under {pb.minutes(float(br['min_v0_s']))} min of riding a week recorded "
                                   f"({pb.minutes(v0_rec)} min): the plan starts at {pb.minutes(v0)} min a week and "
                                   f"grows {pb.minutes(float(br['new_step_s']))} min a normal week"})
    longest = float(snap.longest_ride_8w_s or 0.0)
    if snap.longest_ride_8w_s is None:
        missing.append("longest_ride_8w")
    if stored is not None:
        longest = float(pe._number(stored.get("longest_s")) or 0.0)
    targets = pb.targets_of(snap)
    if targets.mode != "power":
        missing.append("ftp")
        warnings.append({"id": "bike_targets_hr" if targets.mode == "hr" else "bike_no_targets", "dates": [],
                         "detail": "no cycling FTP from Garmin: the rides target the watch's cycling heart-rate zones"
                                   if targets.mode == "hr" else
                                   "no cycling FTP and no cycling heart-rate zones from Garmin: the rides carry no "
                                   "target (ride the easy ones conversationally)"})
    event_s, how = pb.event_seconds(inputs, snap)
    assumptions: List[Dict[str, Any]] = []
    if event_s is not None:
        assumptions.append({"id": "event_duration", "minutes": pb.minutes(event_s),
                            "detail": f"the race takes about {pe.hms(int(round(event_s)))} ({how})"})
    else:
        missing.append("event_duration")
    biggest = max([float(x) for x in list(snap.bike_week_s)[-int(br["history_weeks"]):]], default=0.0)
    if stored is not None:
        biggest = float(pe._number(stored.get("biggest_s")) or 0.0)
    pc = br["peak_ceiling"]
    ceiling = max(float(pc["of_max_week"]) * biggest, v0 + float(pc["over_v0_s"]))
    fixed: Dict[dt.date, List[pe.FixedSession]] = {}
    for f in snap.fixed:
        fixed.setdefault(f.date, []).append(f)
    ctx = pe.Context(inputs, snap, rules, pe.Paces(None, None, rules), pe.Meters(0.0), pe.Meters(0.0), [], fixed,
                     warnings, missing)
    if long_ride_weekday(inputs) != long_ride_day(inputs):
        warnings.append({"id": "long_ride_day_not_a_ride_day", "dates": [],
                         "detail": f"the long-ride day ({pe.WEEKDAYS[long_ride_day(inputs)]}) is not a ride day: the "
                                   f"long rides go on the nearest ride day ({pe.WEEKDAYS[long_ride_weekday(inputs)]})"})
    return BikePlan(ctx, targets, v0, v0_rec, new, longest, ceiling, biggest, pb.long_cap_s(inputs, event_s),
                    event_s, assumptions)


# --- weekly targets (assign_targets_for) -----------------------------------------------------------------------

def history_floor(bp: BikePlan, target: float, quality_s: float = 0.0) -> Tuple[float, Set[str]]:
    """The longest recent ride as long_room's floor, and why it was cut ("event", "quality"). 1.2.0 live test
    (B2): a sprint or olympic triathlete whose longest recent ride took most of the week rode that one ride every
    week and no quality ride in the whole plan. In a triathlon the floor is at most tri_need_s (twice the bike
    leg's estimated duration: a sprint's 20 km leg needs no 3 h ride), and in a plan of several sports at most
    what leaves the week its quality rides (quality_s: their seconds this week). Without them it is the longest
    ride of the last 8 weeks, as in a bike plan."""
    hist, why = bp.longest, set()
    if bp.tri_need_s is not None and hist > bp.tri_need_s:
        hist, why = bp.tri_need_s, {"event"}
    if bp.quality_room and quality_s > 0 and hist > target - quality_s:
        hist = max(0.0, target - quality_s)
        why.add("quality")
    return hist, why


def long_room(bp: BikePlan, target: float, quality_s: float = 0.0) -> float:
    """Rule 3's share part of a normal week's long ride: the larger of long_share x the week's ride time, the
    longest ride of the last 8 weeks (history_floor: in a plan of several sports never so long that the week's
    quality ride has no room, in a triathlon at most twice the bike leg) and (1.2.0 app test) the event's expected
    duration within the event's cap and long_event_share x the week. Without the event's part a rider whose
    longest ride was already more than 0.45 of the week never rode longer, however far the event (the long ride
    held at the longest recent one for the whole plan); the 20 min step still limits it."""
    br = pb.RULES
    event = (min(float(bp.event_s), bp.cap, float(br["long_event_share"]) * target) if bp.event_s else 0.0)
    return max(float(br["long_share"]) * target, history_floor(bp, target, quality_s)[0], event)


def long_cap(bp: BikePlan, target: float, last_long: float, quality_s: float = 0.0) -> float:
    """Rule 3 for a normal week's long ride."""
    br = pb.RULES
    return min(long_room(bp, target, quality_s), last_long + float(br["long_step_s"]), bp.cap)


def week_quality_s(bp: BikePlan, w: pe.Week, target: float) -> float:
    """The seconds of normal week w's quality rides at the week's ride time `target`: the kinds the week layout
    gives the bike (a plan of several sports), each its full set, else its short one, else none."""
    layout = bp.ctx.layout
    if layout is None or w.kind != "normal":
        return 0.0
    n = int(layout.week_quality.get(w.start, {}).get(pb.SPORT, 0))
    total = 0.0
    for kind in w.quality[:n]:
        role = kind.split("_short")[0]
        if role not in pb.QUALITY_ROLES:
            continue
        work = pb.quality_work(role, target, short=kind.endswith("_short")) or pb.quality_work(role, target,
                                                                                                short=True)
        if work is not None:
            total += pb.ride_seconds(pb.make_ride("q", w.start, role, work=work))
    return total


def late_long_limit(bp: BikePlan, day: dt.date, weeks: Sequence[pe.Week]) -> Optional[float]:
    """Within 14 days of the A race: 0.80 x the peak long ride (before one, of the longest ride so far)."""
    br = pb.RULES
    if (bp.inputs.race_date - day).days >= int(br["late_long_days"]):
        return None
    ref = bp.peak_long
    if ref <= 0:
        ref = max([pb.ride_seconds(s) for w in weeks for s in w.sessions if s.role == "long" and s.date < day
                   and s.sport == pb.SPORT] + [bp.longest])
    return ref * float(br["late_long_of_peak"]) if ref > 0 else None


def step_counts(bp: BikePlan, s: pe.Session, weeks: Sequence[pe.Week]) -> bool:
    """Rule 3: a normal week's long ride the next 20-minute step counts from, unless rule 7 limits it (5-13 days
    before a B race, or the first after one), as the run's plan_engine.step_counts. Rules v5 (C5): before, the
    long ride rule 7 held before a B race was the step's reference, so the long rides after the B race rebuilt
    from it 20 minutes a week, under the long rides before it, with no warning (a 70.3 with an olympic B race:
    175 min, the hold's 120, then 140, 160, 180; the long runs returned to their km at once)."""
    if not bp.ctx.windows:
        return True
    return pb.b_long_limit_s(bp.ctx, s.date, weeks, pb.b_ref_s(weeks, s.date, bp.inputs.race_date, bp.longest),
                             skip=s)[0] is None


def growth_limit(bp: BikePlan, last_normal: float) -> float:
    if bp.new:
        return last_normal + float(pb.RULES["new_step_s"])
    return last_normal * (1 + float(bp.ctx.rules["growth_max"]))


def week_base(target: float, placed: float, n: int) -> float:
    """plan_engine.week_base in seconds: the round_s rounding of each ride is not a shortfall."""
    if placed >= target - float(pb.RULES["round_s"]) * max(1, n):
        return target
    return min(target, placed)


def base_floor(bp: BikePlan) -> float:
    """Rule 2's floor of the ride time (the run's base_floor_of_km0 x the start): the weeks after a normal week
    never grow from less (at most that week's target)."""
    return float(bp.ctx.rules.get("base_floor_of_km0", 0.0)) * bp.v0


def assign_targets_for(bp: BikePlan, weeks: List[pe.Week], hard: Set[dt.date]) -> None:
    """Each week's ride time and long-ride target by plan_engine's one generic chain (pe.assign_targets_for:
    growth, deload, taper and race-week factors), the ride's own rounding and late-long limit, then fill_week;
    the step and the peak long ride follow the long rides as placed."""
    br = pb.RULES
    last_long = max(bp.longest, float(br["long_start_s"])) if bp.longest < float(br["easy_min_s"]) else bp.longest

    def capped(w: pe.Week) -> None:
        if bp.ceiling_note is not None:
            bp.ctx.warnings.append({"id": "peak_capped", "dates": [w.start.isoformat()], "detail": (
                f"weekly ride time held at {pb.minutes(bp.ceiling)} min: {bp.ceiling_note}"
                + (f", never under the start {pb.minutes(bp.v0)} min" if bp.ceiling <= bp.v0 + EPS_S else "")
                + "; deloads still apply")})
            return
        bp.ctx.warnings.append({
            "id": "peak_capped", "dates": [w.start.isoformat()],
            "detail": f"weekly ride time held at {pb.minutes(bp.ceiling)} min, the larger of "
                      f"{br['peak_ceiling']['of_max_week']} x the biggest week of the last "
                      f"{br['history_weeks']} ({pb.minutes(bp.biggest)} min) and the start "
                      f"{pb.minutes(bp.v0)} min + {pb.minutes(float(br['peak_ceiling']['over_v0_s']))} "
                      f"min; deloads still apply"})

    def late(w: pe.Week) -> Optional[float]:
        return late_long_limit(bp, w.start + dt.timedelta(days=long_ride_weekday(bp.inputs)), bp.ctx.all_weeks)

    ramp = getattr(bp.ctx.layout, "week_ceiling", None)   # 1.2.0 live test B4: a triathlon's ramp

    def place(w: pe.Week) -> Tuple[float, int, float]:
        if not w.history:
            fill_week(bp, w, hard)
            if sw(w).review_cap is not None:   # a rebuilt week keeps plan_review's cap: the weeks after grow from it
                pso.apply_review_cap(w, bp.ctx, bike_ops(bp))
                sw(w).credit = 0.0   # the cap is the week's size, not a shortfall rule 2 forgives
            enforce_acwr(bp, w)
        longs = [s for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
        placed_long = max((pb.ride_seconds(s) for s in longs), default=0.0)
        got = planned_s(w)
        n = sum(1 for s in w.sessions if s.counts and s.sport == pb.SPORT)
        if w.acwr_from[0] > got:
            got, n = w.acwr_from
        if not w.history:   # rule 2: the calendar's share and a leftover under one easy ride are no shortfall
            got += sw(w).credit
        counted = w.kind == "normal" and bool(longs) and \
            (bp.inputs.race_date - longs[0].date).days >= int(br["late_long_days"]) and \
            step_counts(bp, longs[0], bp.ctx.all_weeks)
        if counted:
            bp.peak_long = max(bp.peak_long, placed_long)
        return got, n, placed_long if counted else 0.0

    def limit(w: pe.Week, target: float, last: float) -> float:
        q_s = week_quality_s(bp, w, target)
        out = long_cap(bp, target, last, q_s)
        why = history_floor(bp, target, q_s)[1]
        if why and w.kind == "normal" and not w.history:
            uncut = long_cap(dataclasses.replace(bp, tri_need_s=None, quality_room=False), target, last)
            if pb.floor_s(out) < pb.floor_s(uncut):
                bp.floor_cut.setdefault(w.start, set()).update(why)
        return out

    pe.assign_targets_for(
        plan_sports.spec(pb.SPORT), weeks, bp.ctx.rules, start=bp.v0, ceiling=bp.ceiling, longest=last_long,
        race_date=bp.inputs.race_date, long_day=lambda w: w.start + dt.timedelta(days=long_ride_weekday(bp.inputs)),
        long_limit=limit, window_factor=bp.ctx.window_factor,
        place=place, late_days=int(br["late_long_days"]), late_of_peak=float(br["late_long_of_peak"]),
        new_step=float(br["new_step_s"]) if bp.new else None, rounding=float(br["round_s"]),
        round_target=float, round_long=pb.floor_s, late_cap=late, on_capped=capped,
        floor=base_floor(bp),
        week_ceiling=(lambda w: ramp(pb.SPORT, w, bp.v0, bp.ceiling)) if ramp is not None else None)


def assign_quality(bp: BikePlan, weeks: List[pe.Week]) -> None:
    """plan_engine.assign_quality with the bike's quality mix and bike_quality."""
    assign_bike_kinds(bp.inputs, weeks)


def count_given(bp: BikePlan) -> bool:
    """Whether the athlete gave bike_quality (in a plan of several sports, to the plan, not the coordinator)."""
    return (bp.ctx.layout.inputs if bp.ctx.layout is not None else bp.inputs).bike_quality is not None


def _say_base_mix(bp: BikePlan, weeks: Sequence[pe.Week]) -> None:
    """quality_reduced, once, for the normal base weeks to come whose quality mix holds fewer rides than the
    bike_quality given. Owner's 1.2.3 rerun (C): a gran fondo and a half marathon with rides, each with
    bike_quality 2, rode one quality ride in their first base weeks (the base mix, by design) and nothing said
    so, while the weeks a layout cut were named. Said only when the ride days can hold the long ride and that many
    quality rides: with fewer (one ride day: the long ride alone) the base mix takes nothing away, and the
    variant of one quality ride fewer is the base plan again (what_if_unchanged)."""
    n = bike_quality(bp.inputs)
    if not count_given(bp) or len(ride_days(bp.inputs)) < n + 1:
        return
    def rode(w: pe.Week) -> List[str]:
        return [s.role for s in w.sessions if s.sport == pb.SPORT and s.role in pb.QUALITY_ROLES]

    # owner's 1.2.3 rerun 2: a week whose one ride was dropped too (quality_too_small says why) rides none, so the
    # base mix is not why it rides fewer: only the weeks that do ride a quality ride are named
    fewer = [w for w in weeks if w.kind == "normal" and w.phase == "base" and w.end > bp.today
             and len(w.quality) < n and rode(w)]
    if not fewer:
        return
    held = max(len(rode(w)) for w in fewer)
    kinds = " or ".join(sorted({r for w in fewer for r in rode(w)}))
    nums = [str(w.number) for w in fewer]
    bp.ctx.warnings.append({"id": "quality_reduced", "dates": [w.start.isoformat() for w in fewer], "detail": (
        f"{len(fewer)} week(s) plan fewer bike quality sessions than the {n} asked: the base mix "
        f"plans {held} quality ride{'s' if held != 1 else ''} a week{f' ({kinds})' if kinds else ''} in the first base weeks (week"
        f"{'s ' + ', '.join(nums[:-1]) + ' and ' if len(nums) > 1 else ' '}{nums[-1]})")})


def assign_bike_kinds(inputs: pe.PlanInputs, weeks: List[pe.Week]) -> None:
    """Each week's quality rides (assign_quality's work, from the inputs alone)."""
    mix = pb.RULES["quality_mix"]
    base_n = sum(1 for w in weeks if w.phase == "base")
    seen = {"base": 0, "build": 0, "peak": 0}
    n = bike_quality(inputs)
    for w in weeks:
        q: Tuple[str, ...] = ()
        if w.phase in seen:
            entries = mix[w.phase]
            i = seen[w.phase]
            if w.phase == "base":
                q = tuple(entries[0] if i < (base_n + 1) // 2 or len(entries) < 2 else entries[1])
            else:
                q = tuple(entries[i % len(entries)])
            seen[w.phase] += 1
        elif w.kind in ("taper", "race"):
            q = tuple(mix[w.kind][0])
        if w.kind == "deload":
            q = q[:1]
        w.quality = q[:max(0, n)]


# --- placement and filling -------------------------------------------------------------------------------------

def _adjacent_ok(day: dt.date, hard: Set[dt.date]) -> bool:
    return (day - dt.timedelta(days=1)) not in hard and (day + dt.timedelta(days=1)) not in hard


def long_day_options(bp: BikePlan, w: pe.Week) -> List[dt.date]:
    i = bp.inputs
    pref = w.start + dt.timedelta(days=long_ride_day(i))
    if long_ride_weekday(i) == long_ride_day(i):
        return [pref, pref - dt.timedelta(days=1), pref + dt.timedelta(days=1)]
    days = [w.start + dt.timedelta(days=k) for k in sorted(ride_days(i))]
    return sorted(days, key=lambda d: (abs((d - pref).days), -d.toordinal()))


def place_week(bp: BikePlan, w: pe.Week, hard_before: Set[dt.date], quality: Sequence[str], want_long: bool
               ) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
    """(long-ride day, [(quality kind, day)]): no two hard-or-long days touch (the race, fixed hard land sessions
    and the plan's hard days so far count). Fallbacks, each with a warning: drop Q2, move the long ride one day,
    make Q1 an easy ride, drop the long ride. A multisport plan takes the days of its week layout instead."""
    if bp.ctx.layout is not None:
        laid: Tuple[Optional[dt.date], List[Tuple[str, dt.date]]] = bp.ctx.layout.place_bike(bp, w, quality,
                                                                                               want_long)
        return laid
    days = [d for d in w.days() if bp.rideable(d)]
    if not days:
        if any(bp.open_day(d) for d in w.days()):
            bp.ctx.warnings.append({"id": "no_rides_blocked", "dates": [w.start.isoformat(), w.end.isoformat()],
                                    "detail": "no rides planned this week: every ride day is a blocked date"})
        return None, []
    gap = int(pb.RULES["last_quality_days_before_race"])
    free = [d for d in days if (bp.inputs.race_date - d).days >= gap
            and bp.ctx.window_factor(d) is None]   # v4 (step E): no long or quality ride in a B window
    taken = set(hard_before) | {d for d in w.days() + [w.start - dt.timedelta(days=1), w.end + dt.timedelta(days=1)]
                                if bp.event_hard(d)}
    options = long_day_options(bp, w)
    pref = options[0]
    # D-cal (1.2.0 app test 1.5): never within CALENDAR_LONG_GAP_DAYS of another week's long calendar ride
    near = {d: pe.near_calendar_long(bp.ctx.fixed, pb.SPORT, d, w, float(sw(w).long_target)) for d in options} \
        if want_long else {}
    long_opts: List[Optional[dt.date]] = [d for d in options if d in free and w.start <= d <= w.end
                                          and near.get(d) is None] if want_long else [None]
    if want_long and not long_opts:
        hit = next((f for d in options if d in free and w.start <= d <= w.end
                    for f in [near.get(d)] if f is not None), None)
        if hit is not None:   # every day a long ride had is near a calendar long ride: said, not long_dropped
            bp.ctx.warnings.append(pe.calendar_near_warning(pb.SPORT, hit, w))
            want_long, long_opts = False, [None]
    qs = list(quality)

    def try_place(long_day: Optional[dt.date], kinds: Sequence[str]) -> Optional[List[Tuple[str, dt.date]]]:
        if long_day is not None and not _adjacent_ok(long_day, taken):
            return None
        used = set(taken) | ({long_day} if long_day else set())
        cands = [d for d in free if d != long_day and d not in used]
        for combo in itertools.combinations(cands, len(kinds)):
            busy = set(used)
            ok = True
            for d in combo:
                if not _adjacent_ok(d, busy) or d in busy:
                    ok = False
                    break
                busy.add(d)
            if ok:
                return list(zip(kinds, combo))
        return None

    def moved(day: Optional[dt.date]) -> List[str]:
        return ["long_moved"] if day is not None and day != pref else []

    attempts: List[Tuple[Optional[dt.date], List[str], List[str]]] = []
    if long_opts:
        for alt in long_opts:
            attempts.append((alt, qs, moved(alt)))
            if len(qs) > 1:
                attempts.append((alt, qs[:1], moved(alt) + ["q2_dropped"]))
        for alt in long_opts:
            attempts.append((alt, [], moved(alt) + (["q1_dropped"] if qs else [])))
    # without the long ride (a week without one: long_opts is [None] above): when no long day was open, and
    # (release review RL-5) when every open one failed the spacing too, so a long ride that has no day is always
    # said (before, it fell through to no long or quality ride and no word)
    if want_long:
        attempts.append((None, qs, ["long_dropped"]))
        if len(qs) > 1:
            attempts.append((None, qs[:1], ["long_dropped", "q2_dropped"]))
        if qs:
            attempts.append((None, [], ["long_dropped", "q1_dropped"]))
    for long_day, kinds, why in attempts:
        placed = try_place(long_day, kinds)
        if placed is None:
            continue
        for part in why:
            bp.ctx.warnings.append({"id": part, "dates": [w.start.isoformat(), w.end.isoformat()],
                                    "detail": _long_moved_text(bp, pref, long_day, gap, near.get(pref))
                                    if part == "long_moved"
                                    else _FALLBACK_TEXT[part]})
        return long_day, placed
    return None, []


def _long_moved_text(bp: BikePlan, pref: dt.date, day: Optional[dt.date], gap: int,
                     near: Optional[pe.FixedSession] = None) -> str:
    """long_moved's reason in a bike plan, as the run's (plan_engine._long_moved_text): the long-ride day blocked,
    closed to a ride (not a ride day, a rest day, a calendar ride, a B race day), in a B race's window or too near
    the race for a long ride; else the hard-day spacing. Owner's second live test (final5 open 2): every move said
    "moved one day to keep hard days apart", also off a blocked Saturday, and two days when it went that far."""
    where = f"to {day.isoformat()}" if day is not None else ""
    if near is not None:   # D-cal: near another week's long calendar ride
        why = (f"{pref.isoformat()} is within {pe.CALENDAR_LONG_GAP_DAYS} days of the long ride on the calendar on "
               f"{near.date.isoformat()}")
    elif pref in bp.inputs.blocked_dates:
        why = f"{pref.isoformat()} is blocked"
    elif not bp.rideable(pref):
        why = f"{pref.isoformat()} is not open for a ride"
    elif bp.ctx.window_factor(pref) is not None:
        why = f"{pref.isoformat()} is in a B race's window"
    elif (bp.inputs.race_date - pref).days < gap:
        why = f"{pref.isoformat()} is under {gap} days before the race"
    else:
        return f"the long ride moved off its day ({pref.isoformat()}) {where} to keep hard days apart"
    return f"the long ride moved off its day {where}: {why}"


def _hard_share_ok(sessions: Sequence[pe.Session]) -> bool:
    rides = [s for s in sessions if s.counts and s.sport == pb.SPORT]
    total = sum(pb.ride_seconds(s) for s in rides)
    hard = sum(pb.quality_seconds(s) for s in rides)
    return total <= 0 or hard / total <= 1 - float(pb.RULES["easy_share_min"]) + 1e-6


def fill_week(bp: BikePlan, w: pe.Week, hard_before: Set[dt.date]) -> None:
    """Week w's rides: the long ride, the quality rides, then easy rides on the ride days left (spread away from
    hard days, 45-90 min each); the race on its day. A rebuilt plan's carried rides (up to today) stay; only the
    days after today are planned, for the week's target less what they planned."""
    br = pb.RULES
    v = sw(w)
    carried = [s for s in w.sessions if s.history]
    target = v.target - sum(pb.ride_seconds(s) for s in carried if s.counts)
    quality = list(w.quality)
    for s in carried:   # a quality kind or the long ride already ridden this week is not planned again
        kind = next((q for q in quality if q.split("_short")[0] == s.role), None)
        if kind is not None:
            quality.remove(kind)
    want_long = v.long_target >= float(br["easy_min_s"]) and not any(s.role == "long" for s in carried)
    if w.kind == "deload" and not want_long and v.long_ref >= float(br["easy_min_s"]) - EPS_S \
            and not any(s.role == "long" for s in carried):
        # long_said (5.6's sibling): the deload factor took the long ride under the shortest ride the plan
        # plans; said, not a deload without its long ride and no word
        bp.ctx.warnings.append({"id": "long_ride_dropped", "dates": [w.start.isoformat()], "detail": (
            f"week {w.number}: the deload's long ride ({pb.minutes(v.long_target)} min) is under the "
            f"{pb.minutes(float(br['easy_min_s']))}-minute minimum of a ride: easy rides instead")})
    if want_long and w.kind == "b_race":   # v4 (step E): a B week's long ride only on a day outside the window
        want_long = any(bp.ctx.window_factor(d) is None for d in long_day_options(bp, w)[:3] if w.start <= d <= w.end)
    # D-cal (1.2.0 app test 1.5): the calendar's long ride is the week's long ride (its share of the week stays off
    # the easy rides), each hard calendar ride one of its quality rides
    cal = pe.calendar_stand_ins(bp.ctx.fixed, pb.SPORT, w, float(v.long_target))
    cal_credit = 0.0
    if cal.long is not None and want_long:
        cal_credit = min(float(v.long_target), max(0.0, target))
        target -= cal_credit
        want_long = False
        bp.ctx.warnings.append(pe.calendar_long_warning(pb.SPORT, cal.longs, cal_credit))
    long_credit = cal_credit
    # C1: every calendar ride of the week counts toward its ride time (pe.calendar_credit), not only a long one's
    # share: the plan's own rides take what is left (a day without a duration: its share of the ride days)
    i = bp.inputs
    nominal = [d for d in w.days() if d.weekday() in ride_days(i) and d < i.race_date and bp.ctx.b_race_on(d) is None]
    cal_vol, cal_counted = pe.calendar_credit(bp.ctx.fixed, pb.SPORT, w, bp.ctx.opens_after or bp.today,
                                              i.race_date, float(v.long_target),
                                              float(v.target) / max(1, len(nominal)))
    if cal_vol > cal_credit:
        extra = min(max(0.0, target), cal_vol - cal_credit)
        target -= extra
        cal_credit += extra
    v.cal_credit = cal_credit
    if cal.hard:
        cal_kinds, cal_used = pe.calendar_quality_left(quality, cal.hard, lambda q: True)
        quality = list(cal_kinds)
        if cal_used:
            bp.ctx.warnings.append(pe.calendar_quality_warning(pb.SPORT, cal_used))
    long_day, placed = place_week(bp, w, hard_before, quality, want_long)
    near = pe.near_calendar_long(bp.ctx.fixed, pb.SPORT, long_day, w, float(v.long_target)) \
        if long_day is not None else None
    if near is not None:   # a week layout's long-ride day next to another week's calendar long ride
        bp.ctx.warnings.append(pe.calendar_near_warning(pb.SPORT, near, w))
        long_day = None
    rides: List[pe.Session] = []
    if long_day is not None:
        long_s = v.long_target
        late = late_long_limit(bp, long_day, bp.ctx.all_weeks)
        if late is not None:
            long_s = pb.floor_s(min(long_s, late))
        capped_s = b_long_capped(bp, long_day, long_s)
        if capped_s >= float(br["easy_min_s"]):
            rides.append(pb.make_ride(pe.session_key(long_day, "bike"), long_day, "long", capped_s))
        elif w.kind in ("normal", "deload") and capped_s == long_s:   # long_said: a B race's limit says it itself
            bp.ctx.warnings.append({"id": "long_ride_dropped", "dates": [w.start.isoformat()], "detail": (
                f"week {w.number}: the long ride ({pb.minutes(long_s)} min) is under the "
                f"{pb.minutes(float(br['easy_min_s']))}-minute minimum of a ride"
                + (f": within {br['late_long_days']} days of the race a long ride is at most "
                   f"{float(br['late_long_of_peak']):g} x the peak long ride" if late is not None else "")
                + "; easy rides instead")})
        long_s = capped_s
    shortened: Dict[dt.date, Dict[str, Any]] = {}   # quality_shortened, said for the rides the week keeps
    for kind, day in placed:
        short = kind.endswith("_short")
        role = kind[:-len("_short")] if short else kind
        work = pb.quality_work(role, v.target, short=short)
        if work is None and not short:
            # 1.2.0 app test: a week too small for the full set (a 2 x 15 min threshold ride needs 333 min a week
            # under its 9% cap) gets the role's short set instead of no quality ride at all
            work = pb.quality_work(role, v.target, short=True)
            if work is not None:
                shortened[day] = {"id": "quality_shortened", "dates": [day.isoformat()], "detail": (
                    f"the week is too small for a full {role} ride: its short set ({work[0]} x "
                    f"{int(work[1] // 60)} min) instead")}
        if work is None:
            bp.ctx.warnings.append({"id": "quality_too_small", "dates": [day.isoformat()],
                                    "detail": f"the week is too small for {pe.a_an(role)} ride"})
            continue
        rides.append(pb.make_ride(pe.session_key(day, "bike"), day, role, work=work))
    # the fixed parts past the week's target (a small week): quality rides off from the last, then the long ride
    while sum(pb.ride_seconds(s) for s in rides) > target + EPS_S and any(s.role in pb.QUALITY_ROLES for s in rides):
        drop = [s for s in rides if s.role in pb.QUALITY_ROLES][-1]
        rides.remove(drop)
        shortened.pop(drop.date, None)
        # 1.2.0 app test: said, as rule 2's run cut is (a week of only its long ride had no quality and no word)
        bp.ctx.warnings.append({"id": "quality_too_small", "dates": [drop.date.isoformat()], "detail": (
            f"the week is too small for its long ride and {pe.a_an(drop.role)} ride")})
    bp.ctx.warnings.extend(shortened[d] for d in sorted(shortened))
    for s in [s for s in rides if s.role == "long"]:
        if pb.ride_seconds(s) > target + EPS_S:
            rides.remove(s)
            if pb.floor_s(target) >= float(br["easy_min_s"]):
                rides.append(pb.make_ride(s.key, s.date, "long", pb.floor_s(target)))
    easy = _easy_rides(bp, w, rides, carried, target)
    while not _hard_share_ok(rides + carried + easy) and any(s.role in pb.QUALITY_ROLES for s in rides):
        drop = [s for s in rides if s.role in pb.QUALITY_ROLES][-1]
        rides.remove(drop)
        bp.ctx.warnings.append({"id": "quality_dropped", "dates": [drop.date.isoformat()],
                                "detail": "a quality ride would take the week under 80% of its time easy"})
        easy = _easy_rides(bp, w, rides, carried, target)
    easy = _event_long_yields(bp, w, rides, carried, target, easy)
    rides += easy
    v.credit = week_credit(bp, w, target, rides, carried) + cal_credit   # D-cal: the calendar's long ride counts
    _say_small_leftover(bp, w, target, rides, easy)
    if cal_credit > long_credit + EPS_S:
        gone = want_long and not any(s.role == "long" for s in rides)
        bp.ctx.warnings.append(pe.calendar_volume_warning(
            pb.SPORT, cal_counted, cal_vol, float(v.target), gone))
    for d in w.days():
        b = bp.ctx.b_race_on(d)   # v4 (step E): the B race on its day
        if b is not None and d > bp.today and not any(s.role == "b_race" and s.date == d for s in carried):
            rides.append(pe.Session(pe.session_key(d, "b"), d, "b_race", pe.Meters(0.0), (), b.kind, sport=pb.SPORT))
        if d == bp.inputs.race_date and not any(s.role == "race" for s in carried):
            steps = (pe.Step("interval", "time", float(bp.event_s), None),) if bp.event_s else ()
            rides.append(pe.Session(pe.session_key(d, "race"), d, "race", pe.Meters(0.0), steps, sport=pb.SPORT))
    w.sessions = sorted(carried + rides, key=lambda s: (s.date, s.key))
    for s in w.sessions:
        if s.hard_or_long:
            hard_before.add(s.date)


def _say_small_leftover(bp: BikePlan, w: pe.Week, target: float, rides: Sequence[pe.Session],
                        easy: Sequence[pe.Session]) -> None:
    """volume_capped for a normal week whose long and quality rides leave a leftover under one easy ride
    (easy_min_s) that is over cut_long_yield_share of the week (1.2.0 final review V1): rule 2 counts such a
    leftover as ridden, so the week said nothing, while a triathlon's ramped build weeks rode up to 14% under
    their target week after week (only the quality and long rides fit, the long ride at the preset's longest
    ride). A week a few minutes short says nothing, as before. A deload too (1.2.3 app test: a fitness deload whose
    long ride took the week, no day left for an easy ride, ended under its target with no word). A deload says
    a leftover from DELOAD_LEFTOVER_SAID_S (15 min) even under a tenth of the week, and one whose ride days its
    long and quality rides all take says that (owner's 1.2.3 rerun); a week of a given bike_quality that leaves a
    ride day empty says any leftover past the rides' rounding (round_s)."""
    if w.kind not in ("normal", "deload") or w.history or easy:
        return
    br = pb.RULES
    planned = sum(pb.ride_seconds(s) for s in rides if s.counts)
    left = target - planned - target * calendar_share(bp, w)
    deload = w.kind == "deload"
    # owner's 1.2.3 rerun (C): a week of a given bike_quality with a ride day left empty says it too, a few
    # minutes short or more (a gran fondo's base weeks ended 12 and 27 min short, Thursday empty, with no word)
    given = count_given(bp) and _free_ride_day(bp, w, rides)
    low = float(RIDE_RULES["cut_long_yield_share"]) * target
    if deload:
        low = min(low, DELOAD_LEFTOVER_SAID_S)
    if given:
        low = float(br["round_s"])
    full = deload and left >= float(br["easy_min_s"]) - EPS_S and not _free_ride_day(bp, w, rides)
    if not (low < left < float(br["easy_min_s"]) or full):
        return
    longs = [pb.ride_seconds(s) for s in rides if s.role == "long"]
    quality = [pb.ride_seconds(s) for s in rides if s.role in pb.QUALITY_ROLES]
    kept = ""
    need = tri_leg_need_s(bp)
    if longs and bp.tri_need_s is not None and not quality and max(longs) >= pb.floor_s(bp.longest) - EPS_S \
            and max(longs) - (float(br["easy_min_s"]) - left) < need - EPS_S:
        # owner's second live test (N2): a long ride at the longest recent ride that does not give way to an easy
        # ride, as the race's bike leg needs it (_event_long_yields); one already under that need is held by the
        # longest recent ride (_event_long_yields' floor, min(need, longest)), and says so (re-review of N2: "an
        # easy ride beside it would take it under the 200 min" of a 60-minute ride)
        kept = (f", kept: an easy ride beside it would take it under the {pb.minutes(need)} min the race's bike leg "
                f"needs" if max(longs) >= need - EPS_S else
                f", kept: your longest ride of the last {pb.RULES['history_weeks']} weeks "
                f"({pb.minutes(bp.longest)} min), under the {pb.minutes(need)} min the race's bike leg needs")
    held = (f"the long ride ({pb.minutes(max(longs))} min{kept})" if longs else "no long ride") + (
        f" and {len(quality)} quality ride{'s' if len(quality) > 1 else ''} ({pb.minutes(sum(quality))} min)"
        if quality else "")
    why = ("take every ride day" if full else
           f"leave {pb.minutes(left)} min, under one {pb.minutes(float(br['easy_min_s']))}-minute easy ride")
    bp.ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()], "detail": (
        f"week {w.number}: the rides stop at {pb.minutes(planned)} of {pb.minutes(target)} min: {held} {why}, so "
        f"the {'deload' if deload else 'week'} has no easy ride")})


def _free_ride_day(bp: BikePlan, w: pe.Week, rides: Sequence[pe.Session]) -> bool:
    """Whether week w has a ride day its rides (and the rides carried into it) leave free."""
    used = {s.date for s in rides} | {s.date for s in w.sessions if s.history}
    return any(bp.rideable(d) and d not in used for d in w.days())


def tri_leg_need_s(bp: BikePlan) -> float:
    """What a triathlon's bike leg needs of the long ride: its estimated duration, at most the preset's longest
    ride (bp.cap there; long_short_of_race reads the same); 0 without the leg's duration."""
    return min(float(bp.event_s), float(bp.cap)) if bp.event_s else 0.0


def _event_long_yields(bp: BikePlan, w: pe.Week, rides: List[pe.Session], carried: Sequence[pe.Session],
                       target: float, easy: List[pe.Session]) -> List[pe.Session]:
    """The easy rides of week w once the long ride gives up what keeps one easy ride out (release review F2).
    The event's part of the long ride (long_room: up to long_event_share x the week) can leave a small week a
    leftover under one easy ride (easy_min_s) beside its long and quality rides; with a ride day still free the
    week then held its long ride only, short of its target by up to 44 min that rule 2's credit counted as ridden
    (a 1 h/week rider's normal weeks 30-45% under target, the deloads bigger than the weeks around them). Then the
    long ride is shortened so that one easy ride fits, never under its room without the event's part (long_share
    x the week, the longest recent ride); when that room is under one easy ride (no long ride without the
    event's part) or the week is a reduced one (deload, taper, race week), the long ride goes and easy rides fill
    the week (a reduced week's long ride follows its factor, so the event's part is what kept it). A normal week's
    long ride the event's part did not raise keeps rule 2's credit as before. `rides` changes in place."""
    br = pb.RULES
    easy_min = float(br["easy_min_s"])
    longs = [s for s in rides if s.role == "long"]
    if easy or not longs:
        return easy
    left = target - sum(pb.ride_seconds(s) for s in rides)
    used = {s.date for s in rides} | {s.date for s in carried}
    # owner's 1.2.3 rerun 2: a leftover a second short of one easy ride is no easy ride either (_easy_rides needs
    # easy_min); a build deload of 184.99 min held its 140-min long ride alone and said nothing, the base deload
    # beside it 135 min and an easy ride
    if not (EPS_S < left < easy_min and any(bp.rideable(d) and d not in used for d in w.days())):
        return easy
    long_ride = longs[0]
    # the long ride's room without the event's part: the longest recent ride, unless history_floor already cut
    # it (1.2.0 live test B2: a short triathlon's leg, the week's quality ride), when it yields like the event's
    # part (B4: a ramped week's leftover under one easy ride otherwise held a sprint's week 25% under its target),
    # when that leftover is over cut_long_yield_share of the week (a week a few minutes short keeps its long ride)
    hist, cut_why = history_floor(bp, target)
    # owner's second live test (N2): in a triathlon a long ride held at the floor itself (the longest recent ride,
    # under twice the leg) yields the same way, down to what the race's bike leg needs (tri_leg_need_s): with no
    # quality ride (bike_quality 0) a custom-leg triathlon rode that one long ride every normal week, well under
    # its target, as the B2 shape did before; a long ride the leg still needs is kept (and said: volume_capped).
    # Only in a week with no quality ride: one with a quality ride keeps a long ride that built up to the floor
    # (a 70.3's build weeks otherwise dipped from it in the odd week whose leftover just reached the yield)
    at_floor = (bp.tri_need_s is not None and not cut_why
                and not any(s.role in pb.QUALITY_ROLES for s in rides)
                and pb.ride_seconds(long_ride) >= pb.floor_s(hist) - EPS_S)
    yields = (bool(cut_why) or at_floor) and left > float(RIDE_RULES["cut_long_yield_share"]) * target
    own = max(float(br["long_share"]) * target, 0.0 if yields else hist)
    if at_floor and yields:
        own = max(own, min(tri_leg_need_s(bp), hist))
    raised = pb.ride_seconds(long_ride) > pb.floor_s(own) + EPS_S
    cut = pb.floor_s(pb.ride_seconds(long_ride) - (easy_min - left))
    if not bp.event_s:
        # owner's 1.2.3 rerun (A): with no event duration (rides recorded without a distance give no speed) a
        # deload whose leftover is one easy ride at the whole minute the plan shows (a ride target is not rounded:
        # 44.86 of 184.86 min beside a 140-min long ride) held its long ride alone, under target by what reads as
        # an easy ride, while the base deload beside it rode 135 min and an easy ride; it yields as the deload
        # below does, the long ride shorter by what the easy ride needs while it stays longer than any easy ride
        if w.kind != "deload" or round(left / 60.0) * 60.0 < easy_min or cut < float(br["easy_max_s"]) - EPS_S:
            return easy
        rides[rides.index(long_ride)] = pb.make_ride(long_ride.key, long_ride.date, "long", cut)
        return _easy_rides(bp, w, rides, carried, target)
    if not raised and w.kind == "normal":
        return easy
    if raised and cut >= max(pb.floor_s(own), easy_min):
        rides[rides.index(long_ride)] = pb.make_ride(long_ride.key, long_ride.date, "long", cut)
        if at_floor and yields and w.kind == "normal" and cut < bp.longest - EPS_S:
            bp.floor_cut.setdefault(w.start, set()).add("easy")
    elif w.kind == "deload" and cut >= float(br["easy_max_s"]) - EPS_S:
        # 5.6's sibling (owner's Claude-app test): a deload keeps its long ride, shorter by what one easy ride
        # needs, while it stays longer than any easy ride (90 min); it went with no word before
        rides[rides.index(long_ride)] = pb.make_ride(long_ride.key, long_ride.date, "long", cut)
    elif own < easy_min or w.kind != "normal":
        rides.remove(long_ride)
        if w.kind in ("normal", "deload"):   # long_said: the week says why it has no long ride
            bp.ctx.warnings.append({"id": "long_ride_dropped", "dates": [w.start.isoformat()], "detail": (
                f"week {w.number}: the long ride ({pb.minutes(pb.ride_seconds(long_ride))} min) leaves "
                f"{pb.minutes(max(0.0, left))} min of the week's {pb.minutes(target)} min, under one "
                f"{pb.minutes(easy_min)}-minute easy ride, and "
                + (f"shorter by that it would be no longer than an easy ride ({pb.minutes(float(br['easy_max_s']))} "
                   f"min)" if w.kind == "deload" else
                   f"its share of the week without the race's part ({pb.minutes(own)} min) is under one easy ride"
                   if pe.has_race(bp.ctx.rules) else
                   f"at its own share of the week ({pb.minutes(own)} min) it is under one easy ride")
                + ": easy rides instead")})
    else:
        return easy
    return _easy_rides(bp, w, rides, carried, target)


def calendar_share(bp: BikePlan, w: pe.Week) -> float:
    """The share of week w's ride days the calendar takes (1.2.0 app test, rule 2): a ride day of the plan
    (before the race, not a B race day) that is a blocked date or holds a fixed ride of the calendar. What the
    week loses to them is no shortfall, as a run week's calendar items are not (plan_engine.calendar_week)."""
    i = bp.inputs
    nominal = [d for d in w.days() if d.weekday() in ride_days(i) and d < i.race_date
               and bp.ctx.b_race_on(d) is None]
    # C1: a fixed ride's day no longer: its ride time counts toward the week (pe.calendar_credit, cal_credit)
    lost = [d for d in nominal if d in i.blocked_dates]
    return len(lost) / len(nominal) if nominal else 0.0


def week_credit(bp: BikePlan, w: pe.Week, target: float, rides: Sequence[pe.Session],
                carried: Sequence[pe.Session]) -> float:
    """SportWeek.credit of a bike week: the ride time it counts as placed though it is not (rule 2): the
    calendar's share of its target (calendar_share), and what is left under one easy ride (easy_min_s) when a
    ride day of the week is still free (the leftover is too small for a ride, not short of days). Never more
    than the week is short of its target."""
    gap = target - sum(pb.ride_seconds(s) for s in rides if s.counts)
    if gap <= EPS_S:
        return 0.0
    cal = target * calendar_share(bp, w)
    rest = gap - cal
    used = {s.date for s in rides} | {s.date for s in carried}
    free = any(bp.rideable(d) and d not in used for d in w.days())
    slack = rest if 0 < rest < float(pb.RULES["easy_min_s"]) and free else 0.0
    return float(min(gap, cal + slack))


def _easy_rides(bp: BikePlan, w: pe.Week, rides: Sequence[pe.Session], carried: Sequence[pe.Session],
                target: float) -> List[pe.Session]:
    """The easy rides that fill week w's target beside `rides` and `carried`: on the ride days left, those not
    next to a hard day first, an even split of 45-90 min each (warning volume_capped at 90 min)."""
    br = pb.RULES
    for d in w.days():   # the week's easy rides are planned again: their floors too
        bp.easy_floors.pop(pe.session_key(d, "bike"), None)
    used = {s.date for s in rides} | {s.date for s in carried}
    left = target - sum(pb.ride_seconds(s) for s in rides)
    easy_min, easy_max = float(br["easy_min_s"]), float(br["easy_max_s"])
    easy_days = [d for d in w.days() if bp.rideable(d) and d not in used]
    if (not easy_days and left > float(br["round_s"]) * max(1, len(rides)) and calendar_share(bp, w) == 0
            and w.kind == "normal"):
        # 1.2.0 app test: three ride days that hold a long ride and two quality rides end every week short, and
        # the weeks after grow from what it got: said, not silent
        bp.ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()], "detail": (
            "every ride day holds a long or quality ride, so the week ends below its target (another ride day "
            "or bike_quality 1 leaves room for easy rides)")})
    if not easy_days or left < easy_min:
        return []
    k = min(len(easy_days), int(left // easy_min))
    hard = {s.date for s in list(rides) + list(carried) if s.hard_or_long} | {d for d in w.days() if bp.event_hard(d)}
    lay = bp.ctx.layout
    # in a plan with runs, a day where the ride leaves the runs room first (MultiLayout.takes_run_day)
    ranked = sorted(easy_days, key=lambda d: (lay is not None and lay.takes_run_day(pb.SPORT, d),
                                              not _adjacent_ok(d, hard), d))[:k]
    sizes: Dict[dt.date, float] = {}
    floor_each = easy_min
    if lay is not None:
        # final5 open 1: a week that needs more easy rides than it has days leaving the runs room put the last
        # ones on a run's day (G15: 14 weeks of "easy runs stop at the easy cap"). As few of them as the week's
        # easy minutes allow at up to 90 min a ride (none in a B window, where a ride stops at 60 min) keep the
        # runs their day; the minutes are the same, split in 5-minute steps, and each longer ride keeps the floor
        # of the 45-minute rides it stands for (bp.easy_floors), so the combined load cap cuts them no more than
        # it could cut those (without the floor the cap shortened them to 45 min: fuzzed plans lost up to 7% of
        # their rides)
        taking = [d for d in ranked if lay.takes_run_day(pb.SPORT, d)]
        n = max(len(ranked) - len(taking), math.ceil(pb.floor_s(left) / easy_max - 1e-9))
        if taking and 0 < n < len(ranked):
            chosen = [d for d in ranked if d not in taking] + taking[:n - (len(ranked) - len(taking))]
            if all(bp.ctx.window_factor(d) is None for d in chosen):
                step = float(br["round_s"])
                total = pb.floor_s(left)
                base = pb.floor_s(total / n)
                extra = int(round((total - base * n) / step))
                sizes = {d: base + (step if i < extra else 0.0) for i, d in enumerate(sorted(chosen))}
                floor_each = pb.floor_s(easy_min * len(ranked) / n + step - 1e-6)
                ranked = chosen
    if sizes:
        out = [pb.make_ride(pe.session_key(day, "bike"), day, "easy", sizes[day]) for day in sorted(ranked)]
        for r in out:
            bp.easy_floors[r.key] = min(pb.ride_seconds(r), floor_each)
        return out
    per = pb.floor_s(left / len(ranked))
    if per > easy_max:
        per = easy_max
        bp.ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()],
                                "detail": "easy rides stop at 90 min, so the week ends below its target"})
    if per < easy_min:
        return []
    return [pb.make_ride(pe.session_key(day, "bike"), day, "easy", b_easy_capped(bp, day, per))
            for day in sorted(ranked)]


def week0(bp: BikePlan) -> Optional[pe.Week]:
    """The rest of this week: easy rides of the start's daily share (45-90 min), none under 45 min."""
    today = bp.today
    if today.weekday() == 6 or pe.week1_start(today) == today:
        return None
    w = pe.Week(0, pe.monday(today), "base", "week0")
    days = [d for d in w.days() if bp.rideable(d)]
    per = pb.floor_s(min(bp.v0 / max(1, len(ride_days(bp.inputs))), float(pb.RULES["easy_max_s"])))
    if days and per >= float(pb.RULES["easy_min_s"]):
        w.sessions = [pb.make_ride(pe.session_key(d, "bike"), d, "easy", b_easy_capped(bp, d, per)) for d in days]
    sw(w).target = planned_s(w)
    return w


# --- the planned ACWR (rule 12) ----------------------------------------------------------------------------------

def _cuts(bp: BikePlan, w: pe.Week, day: dt.date) -> List[Tuple[pe.Session, Optional[pe.Session]]]:
    """The cuts of week w that lower the planned ratio on `day`, best first: its rides in the 7 days ending on it
    (after today, not carried), never taking the week under 0.6 x its target. First shorter rides, the largest
    cut for its length first: a quality ride one rep shorter (down to RULES min_reps), the long ride (only while
    the plan is built) 5% of the week's target shorter (not under 0.6 x it as built, nor in a normal week the last
    normal week's long ride), an easy ride 5% shorter (not under 45 min); each only while the week keeps 80% of its
    time easy. Then an easy ride dropped, only while the week keeps another one and never its first ride."""
    r = bp.ctx.rules
    a = r["acwr"]
    br = pb.RULES
    today = bp.today
    lo = day - dt.timedelta(days=int(a["acute_days"]) - 1)
    v = sw(w)
    room = planned_s(w) - float(a["min_keep_of_target"]) * (v.target - v.cal_credit)
    cut = pb.floor_s(min(float(br["acwr_cut_step"]) * v.target, room))
    shorter: List[Tuple[Tuple[float, str], pe.Session, pe.Session]] = []
    drops: List[Tuple[Tuple[float, str], pe.Session]] = []
    rides = [s for s in w.sessions if s.counts and s.sport == pb.SPORT and not s.history]
    first = min((s.date for s in rides), default=None)
    for s in rides:
        if not (today < s.date and lo <= s.date <= day):
            continue
        secs = pb.ride_seconds(s)
        new: Optional[pe.Session] = None
        if s.role in pb.QUALITY_ROLES:
            reps, rep_s, rest_s = pb.reps_of(s)
            if reps - 1 >= int(br["min_reps"][s.role]):
                new = pb.make_ride(s.key, s.date, s.role, work=(reps - 1, rep_s, rest_s))
        elif cut >= float(br["round_s"]) and (s.role == "easy" or (s.role == "long" and not bp.built)):
            if s.role == "long":
                op = w.acwr_ops.get(s.key)
                low = float(a["min_keep_of_target"]) * (float(op[1]) if op is not None else secs)
                if w.kind == "normal":
                    low = max(low, v.long_ref)
            else:
                low = float(br["easy_min_s"])
            new_s = pb.floor_s(max(low, secs - cut))
            if secs - new_s >= float(br["round_s"]):
                new = pb.make_ride(s.key, s.date, s.role, new_s)
        if new is not None and secs - pb.ride_seconds(new) <= room + EPS_S:
            rest = [new if x is s else x for x in w.sessions]
            if _hard_share_ok(rest) or not _hard_share_ok(w.sessions):
                shorter.append(((-(secs - pb.ride_seconds(new)) / secs, s.key), s, new))
        if s.role == "easy" and secs <= room + EPS_S and sum(1 for x in rides if x.role == "easy") >= 2 \
                and first is not None and s.date > first:
            rest = [x for x in w.sessions if x is not s]
            if _hard_share_ok(rest) or not _hard_share_ok(w.sessions):
                drops.append(((secs, s.key), s))
    return ([(s, n) for _k, s, n in sorted(shorter, key=lambda x: x[0])]
            + [(s, None) for _k, s in sorted(drops, key=lambda x: x[0])])


def _owned_days(bp: BikePlan, w: pe.Week) -> List[Tuple[dt.date, float]]:
    days = [w.start + dt.timedelta(days=i) for i in range(13 if bp.built else 7)]
    return [(d, r) for d, r, owner in pe.acwr_cap_days(bp.ctx.all_weeks, bp.ctx, days) if owner is w]


def enforce_acwr(bp: BikePlan, w: pe.Week) -> bool:
    """Rule 12 for week w: while the model is enforced and a day w answers for is above the limit, take the best
    cut for the highest such day that has one; held (warning acwr_floor) when none is left. Never raises a ride."""
    model = bp.ctx.load
    w.acwr_held = False
    if model is None or not model.enforced:
        return False
    limit = float(bp.ctx.rules["acwr"]["max"])
    cut_any = False
    for _ in range(400):
        over = [(d, r) for d, r in _owned_days(bp, w) if r > limit + 1e-9]
        if not over:
            break
        for d, r in sorted(over, key=lambda x: (-x[1], x[0])):
            options = _cuts(bp, w, d)
            if options:
                s, new = options[0]
                if not w.acwr_ops:
                    w.acwr_first = (d, r)
                    before = planned_s(w)
                    if before > w.acwr_from[0]:
                        w.acwr_from = (before, sum(1 for x in w.sessions if x.counts and x.sport == pb.SPORT))
                op = w.acwr_ops.setdefault(s.key, [s.role, pb.ride_seconds(s), pb.ride_seconds(s), s.date])
                if new is None:
                    w.sessions.remove(s)
                    op[2] = 0.0
                else:
                    w.sessions[w.sessions.index(s)] = new
                    op[2] = pb.ride_seconds(new)
                cut_any = True
                break
        else:
            w.acwr_held = True
            break
    return cut_any


def acwr_held(bp: BikePlan, weeks: Sequence[pe.Week]) -> Tuple[List[Tuple[dt.date, float, pe.Week]], List[str]]:
    """plan_engine.acwr_held with the rides' cuts: ([(day, ratio, owner)] above the limit with no cut left,
    [problems]: such days that still have a cut)."""
    return pe.acwr_held(weeks, bp.ctx, cuts_left=lambda d, owner: _cuts(bp, owner, d))


def acwr_answer(bp: BikePlan, weeks: Sequence[pe.Week]) -> Dict[str, Any]:
    """The answer's "acwr" block (plan_engine.acwr_answer's keys) with the bike's cut texts."""
    ctx = bp.ctx
    model = ctx.load
    a = ctx.rules["acwr"]
    rules_echo = {k: a[k] for k in sorted(a)}
    if model is None:   # pragma: no cover - build_multi always builds one
        return {"enforced": False, "rules": rules_echo}
    loads = pe.day_loads(weeks, ctx)
    top: Optional[Tuple[float, dt.date]] = None
    over: List[dt.date] = []
    over_r: List[Tuple[dt.date, float]] = []
    for w in weeks:
        for d in w.days():
            if not bp.today < d < bp.inputs.race_date:
                continue
            ratio = pe.acwr_on(d, loads, ctx.rules)
            if ratio is None:
                continue
            if top is None or ratio > top[0] + 1e-12:
                top = (ratio, d)
            if ratio > float(a["max"]) + 1e-9:
                over.append(d)
                over_r.append((d, ratio))
    cuts = []
    names = {"easy": "easy ride", "long": "long ride", "sweetspot": "sweet spot", "threshold": "threshold",
             "intervals": "intervals"}
    for w in weeks:
        if not w.acwr_ops or w.acwr_first is None:
            continue
        taken = sum(op[1] - op[2] for op in w.acwr_ops.values())
        cuts.append({"week": w.number, "from_min": pb.minutes(w.acwr_from[0]),
                     "to_min": pb.minutes(w.acwr_from[0] - taken), "date": w.acwr_first[0].isoformat(),
                     "ratio": round(w.acwr_first[1], 2)})
        parts = []
        for key in sorted(w.acwr_ops, key=lambda k: (w.acwr_ops[k][3], k)):
            role, was, now, day = w.acwr_ops[key]
            what = f"{names.get(role, role)} {day.isoformat()}"
            parts.append(f"{what} dropped" if now <= 0 else f"{what} {pb.minutes(was)} -> {pb.minutes(now)} min")
        c = cuts[-1]
        ctx.warnings.append({"id": "acwr_cut", "dates": [w.start.isoformat()],
                             "detail": f"ride time cut from {c['from_min']} to {c['to_min']} min ({', '.join(parts)}): "
                                       f"the planned acute:chronic ratio reached {c['ratio']} on {c['date']} "
                                       f"(limit {a['max']})"})
    model.cuts = cuts
    cap_top: Optional[Tuple[float, dt.date]] = None
    held: List[Tuple[dt.date, float, pe.Week]] = []
    if model.enforced:
        cap_days = pe.acwr_cap_days(weeks, ctx)
        for d, ratio, _o in cap_days:
            if cap_top is None or ratio > cap_top[0] + 1e-12:
                cap_top = (ratio, d)
        unplanned = pe.acwr_unplanned_warning(over_r, (d for d, _r, _o in cap_days), a["max"], "ride",
                                              pe.has_race(ctx.rules))
        if unplanned is not None:
            ctx.warnings.append(unplanned)
        edited = pe.acwr_edited_warning(over_r, cap_days, a["max"], ctx, "ride")
        if edited is not None:
            ctx.warnings.append(edited)
        held, _bad = acwr_held(bp, weeks)
        for w in weeks:
            days = [(d, ratio) for d, ratio, owner in held if owner is w]
            if days:
                ctx.warnings.append({"id": "acwr_floor", "dates": [d.isoformat() for d, _r in days],
                                     "detail": f"the planned acute:chronic ratio stays above {a['max']} (up to "
                                               f"{round(max(x for _d, x in days), 2)}) with nothing of week "
                                               f"{w.number} left to cut for it (quality at its fewest reps, easy "
                                               f"rides at 45 min, one easy ride and the week's first ride kept, 80% "
                                               f"of the time easy, the week not under {a['min_keep_of_target']} x "
                                               f"its target)"
                                               + pe.acwr_calendar_clause(
                                                   (f for fs in ctx.fixed.values() for f in fs),
                                                   (d for d, _r in days), int(a["acute_days"]))})
    else:
        ctx.warnings.append({"id": "acwr_not_enforced", "dates": [], "detail": str(model.reason)})
    gap = model.deciding_gap
    if gap is not None and abs(gap - float(a["track_tolerance"])) <= float(a["marginal_band"]) + 1e-9:
        ctx.warnings.append({"id": "acwr_marginal", "dates": [],
                             "detail": f"the cap is {'enforced' if model.enforced else 'not enforced'} by a small "
                                       f"margin: the deciding check's gap between the model's and Garmin's ratio is "
                                       f"{round(gap, 3)} against the {a['track_tolerance']} tolerance"})
    if not model.enforced and over:
        ctx.warnings.append({"id": "acwr_high", "dates": [d.isoformat() for d in over],
                             "detail": f"the planned acute:chronic ratio passes {a['max']} on {len(over)} days (up "
                                       f"to {round(top[0], 2) if top else None}); not enforced"})
    return {"enforced": model.enforced, "reason": model.reason, "rules": rules_echo,
            "load_per_min": {k: round(v, 3) for k, v in model.lpm.items()},
            "checks": model.checks, "b_races": pe.b_race_loads(ctx.windows, model, ctx.rules), "cuts": cuts,
            "planned_max": {"ratio": round(top[0], 2), "date": top[1].isoformat()} if top else None,
            "days_over": len(over),
            "cap_max": {"ratio": round(cap_top[0], 2), "date": cap_top[1].isoformat()} if cap_top else None,
            "held": [{"date": d.isoformat(), "ratio": round(x, 2)} for d, x, _o in held]}


# --- invariants -------------------------------------------------------------------------------------------------

def bike_invariants(bp: BikePlan, weeks: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """Every bike rule checked on the finished plan, recomputed from its rides: [{id, ok, detail, problems}]."""
    r = bp.ctx.rules
    br = pb.RULES
    i = bp.inputs
    out: List[Dict[str, Any]] = []

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    probs: Dict[str, List[str]] = {k: [] for k in ("growth_cap", "deload_depth", "a_taper", "long_cap", "long_step",
                                                    "easy_share", "peak_ceiling")}
    real = [w for w in weeks if w.kind != "week0" and not w.history]
    last_normal = bp.v0
    peak = 0.0
    last_long = max(bp.longest, float(br["long_start_s"])) if bp.longest < float(br["easy_min_s"]) else bp.longest
    peak_long = 0.0
    late_days = int(br["late_long_days"])
    b_last: Dict[int, float] = {}
    for w in [w for w in weeks if w.kind != "week0"]:
        v = sw(w)
        p = planned_s(w)
        longs = [s for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
        lmax = max((pb.ride_seconds(s) for s in longs), default=0.0)
        if w.history:   # a rebuilt plan's ended week: the chain goes on from it as the planner's does (its base,
            # its long ride), not checked again
            if w.kind == "normal" and v.base > 0:
                last_normal = v.base
                peak = max(peak, last_normal)
            if w.kind == "normal" and longs and (i.race_date - longs[0].date).days >= late_days \
                    and step_counts(bp, longs[0], weeks):
                last_long = lmax
                peak_long = max(peak_long, lmax)
            continue
        if max(p, v.target) > bp.ceiling + EPS_S:
            probs["peak_ceiling"].append(f"week {w.number}: "
                                         + pe.over_text(max(p, v.target) / 60.0, bp.ceiling / 60.0, "min"))
        if w.kind == "normal":
            allowed = min(growth_limit(bp, last_normal), bp.ceiling)
            if p > allowed + EPS_S:
                probs["growth_cap"].append(f"week {w.number}: " + pe.over_text(p / 60.0, allowed / 60.0, "min"))
            limit = min(long_room(bp, v.target), last_long + float(br["long_step_s"]),
                        bp.cap) + EPS_S
            if lmax > limit:
                probs["long_cap"].append(f"week {w.number}: long ride " + pe.over_text(lmax / 60.0, limit / 60.0, "min"))
            if lmax > last_long + float(br["long_step_s"]) + EPS_S:
                probs["long_step"].append(f"week {w.number}: long ride {pb.minutes(lmax)} min > "
                                          f"{pb.minutes(last_long)} min + {pb.minutes(float(br['long_step_s']))} min")
            got = w.acwr_from if w.acwr_from[0] > p else (p, sum(1 for s in w.sessions if s.counts
                                                                and s.sport == pb.SPORT))
            # rule 2's credit (the calendar's share, a leftover under one easy ride): the planner's, held to what
            # the rule allows: never above the week's shortfall, nor above the calendar's share of its target and
            # one easy ride (whether a ride day was still free is the planner's to know: in a plan of several
            # sports the runs placed after the rides take those days). got[0] holds a rebuilt week's carried rides
            # already, so the shortfall is the target less got[0]; `left` (the target less the carried rides) is
            # only the calendar share's base (taking the carried rides off twice zeroed a mid-week rebuild's credit)
            carried = [s for s in w.sessions if s.history]
            left = v.target - sum(pb.ride_seconds(s) for s in carried if s.counts)
            # D-cal (1.2.0 app test 1.5): and the week's long-ride share when the calendar's long ride stands in
            cal_long = pe.calendar_stand_ins(bp.ctx.fixed, pb.SPORT, w, float(v.long_target)).long
            stand_in = min(float(v.long_target), max(0.0, left)) if cal_long is not None and not longs else 0.0
            stand_in = max(stand_in, min(float(v.cal_credit), max(0.0, left)))   # C1: every calendar ride counts
            credit = min(v.credit, max(0.0, v.target - got[0]),
                         left * calendar_share(bp, w) + float(br["easy_min_s"]) + stand_in)
            base = max(week_base(v.target, got[0] + credit, got[1]), min(v.target, base_floor(bp)))
            last_normal = min(allowed, base)
            peak = max(peak, last_normal)
            if longs and (i.race_date - longs[0].date).days >= late_days and step_counts(bp, longs[0], weeks):
                last_long = lmax
                peak_long = max(peak_long, lmax)
        else:
            b_last[w.number] = last_normal   # v4 (step E): a B week's ride time is of the last normal week
            if w.kind == "deload" and p > last_normal * float(r["deload_factor"]) + EPS_S:
                probs["deload_depth"].append(f"week {w.number}: "
                                             + pe.over_text(p / 60.0, last_normal * float(r["deload_factor"]) / 60.0,
                                                            "min"))
            if w.kind in ("taper", "race"):
                f = float(r["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if p > (peak or last_normal) * f + EPS_S:
                    probs["a_taper"].append(f"week {w.number}: "
                                            + pe.over_text(p / 60.0, (peak or last_normal) * f / 60.0, "min"))
            ref = peak_long if peak_long > 0 else long_cap(bp, last_normal, last_long)
            if lmax > ref + EPS_S:
                probs["long_step"].append(f"week {w.number}: long ride {pb.minutes(lmax)} min in a reduced week")
        if not _hard_share_ok(w.sessions):
            total = sum(pb.ride_seconds(s) for s in w.sessions if s.counts and s.sport == pb.SPORT)
            hard = sum(pb.quality_seconds(s) for s in w.sessions if s.counts and s.sport == pb.SPORT)
            probs["easy_share"].append(f"week {w.number}: {round(100 * (1 - hard / total))}% easy")
    # a week's rule-2 credit (week_credit: the calendar's share, a leftover under one easy ride beside a free ride
    # day) is no shortfall, as the chain counts it (fuzz cluster B: a sprint's 39 min beside its one long ride)
    probs["growth_cap"] += pe.stalled_weeks(
        [(w, planned_s(w) / 60.0, planned_s(w) + sw(w).credit < sw(w).target - float(br["round_s"]) * max(1, len(
            [s for s in w.sessions if s.sport == pb.SPORT and s.counts]))) for w in real if w.kind == "normal"],
        bp.v0 / 60.0, bp.ceiling / 60.0,
        bp.ctx.warnings, "min", lambda w: calendar_share(bp, w) > 0 or bool(w.acwr_ops) or w.start <= bp.today)
    for k in ("growth_cap",):
        add(k, probs[k])
    cad: List[str] = []
    run = 0
    plain = [w for w in weeks if w.kind != "week0"]
    for n, w in enumerate(plain):
        run = run + 1 if w.kind == "normal" else 0
        nxt = plain[n + 1].kind if n + 1 < len(plain) else None
        allowed_run = int(r["normal_weeks_before_deload"]) + (1 if nxt in pe.NO_DELOAD_BEFORE else 0)
        if run > allowed_run and w.phase not in ("taper", "race"):
            cad.append(f"week {w.number}: {run} normal weeks in a row")
    add("deload_cadence", cad)
    add("deload_depth", probs["deload_depth"])
    add("deload_lower", pe.deload_lower_problems(
        weeks, bp.ctx, pb.SPORT, lambda x: math.fsum(pb.ride_seconds(s) for s in x.sessions if s.counts),
        lambda x: float(sw(x).cal_credit) + float(sw(x).credit)
        + pe.acwr_taken(x),
        lambda x: float(pb.RULES["round_s"]) * max(1, sum(1 for s in x.sessions if s.counts)),
        lambda v: f"{pb.minutes(v)} min"))
    add("long_cap", probs["long_cap"])
    add("long_step", probs["long_step"])
    late: List[str] = []
    for w in real:
        for s in w.sessions:
            if s.role != "long" or s.sport != pb.SPORT:
                continue
            if (i.race_date - s.date).days < late_days:
                ref = peak_long or max([pb.ride_seconds(x) for ww in weeks for x in ww.sessions
                                        if x.role == "long" and x.date < s.date] + [bp.longest])
                if ref > 0 and pb.ride_seconds(s) > ref * float(br["late_long_of_peak"]) + EPS_S:
                    late.append(f"{s.date.isoformat()}: {pb.minutes(pb.ride_seconds(s))} min within {late_days} days "
                                f"of the race")
    add("peak_long_timing", late)
    add("easy_share", probs["easy_share"])
    add("peak_ceiling", probs["peak_ceiling"])
    # the race markers are the athlete's (fuzz cluster E: a B race beside a hard calendar ride is no planned pair),
    # but still hard days a planned hard ride may not touch
    races = ("race", "b_race")
    planned_hard = {s.date for w in weeks for s in w.sessions if s.hard_or_long and s.role not in races}
    hard_days = planned_hard | {d for w in weeks for d in w.days() if bp.event_hard(d)} \
        | {s.date for w in weeks for s in w.sessions if s.role == "b_race"}
    pairs = [(d, d + dt.timedelta(days=1)) for d in sorted(hard_days)
             if d + dt.timedelta(days=1) in hard_days and (d in planned_hard or d + dt.timedelta(days=1) in planned_hard)]
    add("no_adjacent_hard", [f"{x.isoformat()} and {y.isoformat()}" for x, y in pairs])
    bands: List[str] = []
    for w in weeks:
        for s in w.sessions:
            if s.history or s.role == "race":
                continue
            for st in pe._leaves(s.steps):
                if s.role in pb.QUALITY_ROLES and st.kind == "interval" and st.band != s.role:
                    bands.append(f"{s.key}: {st.band} work in {pe.a_an(s.role)} ride")
                if s.role in ("easy", "long") and st.band not in (None, "easy", "long"):
                    bands.append(f"{s.key}: {st.band} step in {pe.a_an(s.role)} ride")
                t = bp.targets.of(st.band)
                if st.band is not None and t is None and "ftp" not in bp.ctx.missing:
                    bands.append(f"{s.key}: a step without a target, not reported")
                if t is not None and t[0] == "power_pct" and list(t[1]) != [int(x) for x in br["power_pct"][st.band]]:
                    bands.append(f"{s.key}: {st.band} target {t[1]} is not the rule's")
    add("bands_match_roles", bands)
    if bp.ctx.windows:   # v4 (step E): only a plan with a B race to plan around has the rule (the others' list stays)
        add("b_windows", pb.b_window_problems(bp.ctx, weeks, bp.longest, b_last, EPS_S))
    add("a_taper", probs["a_taper"])
    lq = [f"{s.date.isoformat()}: quality {(i.race_date - s.date).days} days before the race"
          for w in weeks for s in w.sessions if s.role in pb.QUALITY_ROLES and not s.history
          and 0 <= (i.race_date - s.date).days < int(br["last_quality_days_before_race"])]
    add("last_quality", lq)
    rd = [f"{s.date.isoformat()}: a ride on a rest day or blocked date" for w in weeks for s in w.sessions
          if not s.history and s.role not in races   # a race on its day is the athlete's (fuzz cluster C)
          and (s.date.weekday() in i.rest_days or s.date in i.blocked_dates)]
    add("rest_days", rd)
    per_day: Dict[Tuple[dt.date, str], int] = {}
    count: Dict[dt.date, int] = {}
    keys: Dict[str, int] = {}
    for w in weeks:
        for s in w.sessions:
            keys[s.key] = keys.get(s.key, 0) + 1
            count[s.date] = count.get(s.date, 0) + 1
            if s.role != "race":
                per_day[(s.date, s.sport)] = per_day.get((s.date, s.sport), 0) + 1
    add("one_session_per_sport_per_day",
        [f"{d.isoformat()}: {n} {sport} sessions" for (d, sport), n in sorted(per_day.items()) if n > 1]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys.items()) if n > 1])
    add("max_sessions_per_day", [f"{d.isoformat()}: {n} sessions" for d, n in sorted(count.items()) if n > 2])
    slots = [f"{s.key}: {pe.a_an(s.sport)} session in the {s.key.split('-', 1)[1]} slot" for w in weeks for s in w.sessions
             if plan_sports.sport_of_slot(s.key.split("-", 1)[1]) not in (None, s.sport)]
    add("slot_matches_sport", slots)
    model = bp.ctx.load
    if model is None or not model.enforced:
        out.append({"id": "acwr_cap", "ok": True, "not_enforced": True,
                    "detail": f"not enforced: {model.reason if model is not None else None}"})
    else:
        held, bad = acwr_held(bp, weeks)
        add("acwr_cap", bad)
        if held:
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(x, 2)}" for d, x, _o in held]
    # D-cal (1.2.0 app test 1.5): a long calendar ride is the week's long ride
    add("calendar_counted", pe.calendar_counted_problems(
        [w for w in weeks if w.kind != "week0"], (f for fs in bp.ctx.fixed.values() for f in fs),
        lambda w, _s: float(sw(w).long_target)))
    out.append(pe.long_said([w for w in weeks if w.kind != "week0"], bp.ctx.warnings, pb.SPORT,
                            small=lambda w: pe.long_rule_small(w, pb.SPORT, float(pb.RULES["easy_min_s"])),
                            exempt=lambda w: pe._long_exempt(w, bp.ctx, pb.SPORT)))
    return out


# --- feasibility -------------------------------------------------------------------------------------------------

def feasibility(bp: BikePlan, n_weeks: Optional[int], peak_s: Optional[float], long_s: Optional[float]
                ) -> Dict[str, Any]:
    """Checks that warn or fail, never changing the plan: enough weeks, the start, the longest planned ride and
    the peak week against the event's duration. verdict feasible | ambitious | unrealistic."""
    f = pb.RULES["feasibility"]
    checks: List[Dict[str, Any]] = []
    missing: List[str] = []

    def check(cid: str, level: str, failed: bool, value: Any, limit: Any) -> None:
        checks.append({"id": cid, "level": level, "ok": not failed, "value": value, "limit": limit})

    if n_weeks is not None:
        check("weeks", "fail", n_weeks < int(f["min_weeks"]), n_weeks, int(f["min_weeks"]))
    check("base_min", "warn", bp.v0_recorded < float(f["min_v0_s"]), pb.minutes(bp.v0_recorded),
          pb.minutes(float(f["min_v0_s"])))
    if bp.event_s is None:
        missing += ["long_ride_min", "peak_min"]
    else:
        if long_s is not None:
            need = min(float(f["min_long_of_event"]) * bp.event_s, bp.cap)
            check("long_ride_min", "warn" if long_s > 0 else "fail", long_s < need - EPS_S, pb.minutes(long_s),
                  pb.minutes(need))
        if peak_s is not None:
            need = min(float(f["min_peak_of_event"]) * bp.event_s, bp.ceiling)
            # a peak held at the ceiling: each ride's 5-minute rounding is no shortfall (as week_base counts it);
            # without it a triathlon's peak a few minutes under its ride share warned (1.2.0 live test B5's check)
            slack = (float(pb.RULES["round_s"]) * max(1, len(ride_days(bp.inputs)))
                     if need >= bp.ceiling - EPS_S else EPS_S)
            check("peak_min", "warn", peak_s < need - slack, pb.minutes(peak_s), pb.minutes(need))
    failed = [c for c in checks if not c["ok"]]
    verdict = ("unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible")
    return {"verdict": verdict, "checks": checks, "corrected_goal_s": None, "corrected_goal": None,
            "missing": missing}


# --- the answer -------------------------------------------------------------------------------------------------

def race_block(inputs: pe.PlanInputs, event_s: Optional[float]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"date": inputs.race_date.isoformat(), "sport": inputs.sport,
                           "distance": inputs.race_distance}
    if inputs.distance_m is not None:
        out["distance_km"] = round(float(inputs.distance_m) / 1000.0, 3)
    out["goal_time"] = pe.hms(inputs.goal_time_s) if inputs.goal_time_s else None
    out["event_minutes"] = pb.minutes(event_s) if event_s else None
    return out


def week_json(bp: BikePlan, w: pe.Week) -> Dict[str, Any]:
    if w.raw is not None:
        return copy.deepcopy(dict(w.raw))   # a stored week: the caller may change the copy
    race_km = round(float(bp.inputs.distance_m) / 1000.0, 1) if bp.inputs.distance_m else None
    longs = [pb.ride_seconds(s) for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
    return {"week": w.number, "start": w.start.isoformat(), "end": w.end.isoformat(), "phase": w.phase,
            "kind": w.kind, "target_km": 0.0, "planned_km": 0.0, "long_km": None,
            "sports": {pb.SPORT: {"target_min": pb.minutes(sw(w).target), "planned_min": pb.minutes(planned_s(w)),
                                  "long_min": pb.minutes(max(longs)) if longs else None}},
            "sessions": [pb.session_json(s, bp.targets, race_km) for s in w.sessions]}


def summary(weeks: Sequence[pe.Week]) -> Dict[str, Optional[float]]:
    real = [w for w in weeks if w.kind != "week0"]
    longs = [pb.ride_seconds(s) for w in real for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
    return {"peak_km": None, "peak_long_km": None, "weeks": float(len(real)),
            "peak_min": float(pb.minutes(max((planned_s(w) for w in real), default=0.0))),
            "peak_long_min": float(pb.minutes(max(longs))) if longs else None}


def _history(bp: BikePlan, body: Mapping[str, Any]) -> Tuple[List[pe.Week], List[pe.Session]]:
    """A stored bike plan's weeks that ended by today (kept whole, as stored, with their stored ride target and
    base) and today's week's sessions up to today (kept as stored)."""
    today = bp.today
    past: List[pe.Week] = []
    carried: List[pe.Session] = []
    basis = body.get("basis")
    basis_weeks = basis.get("weeks") if isinstance(basis, Mapping) else None
    for raw in body.get("weeks") or []:
        w = pe.history_week(raw, None)
        if w is None:
            continue
        sports = raw.get("sports") if isinstance(raw, Mapping) else None
        mine = sports.get(pb.SPORT) if isinstance(sports, Mapping) else None
        if isinstance(mine, Mapping):
            sw(w).target = float(pe._number(mine.get("target_min")) or 0.0) * 60.0
        own = basis_weeks.get(w.start.isoformat()) if isinstance(basis_weeks, Mapping) else None
        if isinstance(own, Mapping):
            sw(w).base = float(pe._number(own.get("base_s")) or 0.0)
        if w.end <= today:
            past.append(w)
        else:
            carried += [s for s in w.sessions if s.date <= today]
    return sorted(past, key=lambda w: w.start), sorted(carried, key=lambda s: (s.date, s.key))


def build_multi(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
                what_if_runs: bool = True, born: Optional[dt.date] = None,
                history: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The plan for a bike A race as a JSON-ready dict (plan_engine.build_plan's keys; "_check" holds the objects
    the checks read). born and history: a stored plan rebuilt keeps its week grid, its weeks that ended by today
    and today's rides up to today as stored; the rest is planned from today's numbers around them."""
    check_inputs(inputs)
    if combined(inputs):   # a triathlon or several sports: the coordinator (a rebuild keeps the week grid only)
        plan = build_combined(inputs, snap, rules, born=born, history=history)
        if what_if_runs:   # 1.2: its what-if variants (what_if_combined)
            plan["what_if"] = what_if_combined(inputs, snap, plan, rules, born, history)
        return plan
    if inputs.sport == "swim":   # a swim A race: plan_swim plans it (the same answer shape, "_check" included)
        swim: Dict[str, Any] = plan_swim.build(inputs, snap, rules, what_if_runs=what_if_runs, born=born,
                                               history=history)
        return swim
    del what_if_runs   # a bike plan's what-if variants: plan_engine.what_if_sport (build_plan adds them)
    return build_ride(inputs, snap, rules, born=born, history=history)


def _say_floor_cut(bp: BikePlan) -> None:
    """long_ride_shortened: the normal weeks whose long ride history_floor held under the longest recent ride, and
    why (1.2.0 live test B2: a long ride shortened from the rider's history is said, not silent)."""
    placed = {w.start: w for w in bp.ctx.all_weeks}
    days = sorted(d for d in bp.floor_cut if d in placed and any(
        s.role == "long" and s.sport == pb.SPORT and pb.ride_seconds(s) < bp.longest - EPS_S
        for s in placed[d].sessions))
    if not days:
        return
    why = set().union(*(bp.floor_cut[d] for d in days))
    parts = []
    if "event" in why and bp.event_s and bp.tri_need_s:
        # owner's second live test N9: "the long ride needs at most 2 x that (89 min)" beside long rides of 100 min
        # (G13) read as a cap the plan broke. The bound limits the floor (history_floor), not the long ride, which
        # still grows from its share of the week: said so, with the long rides of those weeks
        longs = [pb.ride_seconds(s) for d in days for s in placed[d].sessions if s.role == "long"
                 and s.sport == pb.SPORT]
        lo, hi = pb.minutes(min(longs)), pb.minutes(max(longs))
        need = pb.minutes(bp.tri_need_s)
        grows = (f"; the long ride then takes its share of the week ({lo} min)" if lo == hi else
                 f"; the long ride then takes its share of the week ({lo}-{hi} min)")
        parts.append(f"the {round(float(bp.inputs.distance_m or 0.0) / 1000.0, 1):g} km bike leg takes about "
                     f"{pb.minutes(float(bp.event_s))} min, so the long ride's floor is at most "
                     f"{float(RIDE_RULES['tri_long_ride_of_leg']):g} x that ({need} min), not your longest ride"
                     + (grows if hi > need else ""))
    if "quality" in why:
        parts.append("the week's quality ride keeps the rest of its ride time")
    if "easy" in why:
        parts.append(f"it gives way so one {pb.minutes(float(pb.RULES['easy_min_s']))}-minute easy ride fits beside it "
                     f"(the week's ride time past the long ride was under one easy ride)")
    bp.ctx.warnings.append({"id": "long_ride_shortened", "dates": [d.isoformat() for d in days], "detail": (
        f"{len(days)} week(s) plan the long ride under your longest ride of the last "
        f"{pb.RULES['history_weeks']} weeks ({pb.minutes(bp.longest)} min): " + "; ".join(parts))})


def bike_weeks(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
               born: Optional[dt.date] = None, history: Optional[Mapping[str, Any]] = None,
               layout: Optional[Any] = None) -> Tuple[BikePlan, List[pe.Week]]:
    """The bike planner (the BikePlan and every week of the plan, placed and capped): a bike plan's weeks, or
    the rides of a multisport plan (layout: plan_multi's week layout; its ceiling cap and the combined load cap
    then apply instead of the bike's own)."""
    anchored_history = history is not None and born is not None and pe.week1_start(min(born, snap.today)) \
        <= pe.monday(snap.today)
    basis = history.get("basis") if anchored_history and isinstance(history, Mapping) else None
    bp = _start(snap, inputs, rules, basis if isinstance(basis, Mapping) else None)
    ctx = bp.ctx
    today = snap.today
    if layout is not None:
        ctx.layout = layout
        cap = layout.ceiling_cap(pb.SPORT)
        if cap is not None:
            if float(cap) < bp.ceiling:
                bp.ceiling_note = layout.ceiling_notes.get(pb.SPORT)
            bp.ceiling = max(bp.v0, min(bp.ceiling, float(cap)))
        long_cap_s = layout.long_cap(pb.SPORT)
        if long_cap_s is not None:
            bp.cap = min(float(long_cap_s), float(inputs.max_long_ride_min) * 60.0) \
                if inputs.max_long_ride_min is not None else float(long_cap_s)
        bp.quality_room = True   # 1.2.0 live test (B2): history_floor leaves the week's quality ride its room
        if getattr(layout, "preset", None) is not None and bp.event_s:
            bp.tri_need_s = float(RIDE_RULES["tri_long_ride_of_leg"]) * float(bp.event_s)
    first = pe.week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= pe.monday(today)
    ctx.born = min(born, today) if born is not None else today
    # a rebuild keeps the stored plan's B races up to today (plan_preview takes only later ones), as a run plan's
    weeks, windows, warns = pe.skeleton(pe.with_history_b_races(inputs, history, today), today, rules,
                                        first=first if anchored else None)
    ctx.windows = windows   # v4 (step E): the B races the rides are planned around
    ctx.warnings.extend(warns)
    assign_quality(bp, weeks)
    past: List[pe.Week] = []
    carried: List[pe.Session] = []
    if history is not None and anchored:
        past, carried = _history(bp, history)
        ctx.rebuilt = True
    if anchored:
        weeks = [w for w in weeks if w.end > today]
        ctx.opens_after = today if history is not None else max(min(born or today, today),
                                                                pe.monday(today) - dt.timedelta(days=1))
    past = [w for w in past if not weeks or w.start < weeks[0].start]
    w0 = None if anchored else week0(bp)
    if carried:
        holder = next((w for w in weeks if w.start <= today <= w.end), None)
        if holder is None:
            if w0 is None or w0.start != pe.monday(today):
                w0 = pe.Week(0, pe.monday(today), "base", "week0")
            w0.sessions = sorted(carried + [s for s in w0.sessions if s.date > today], key=lambda s: (s.date, s.key))
            sw(w0).target = planned_s(w0)
        else:
            holder.sessions = list(carried)
    all_weeks = sorted(past + ([w0] if w0 is not None else []) + weeks, key=lambda w: w.start)
    ctx.all_weeks = all_weeks
    if history is not None and anchored:   # plan_review's accepted ride caps (assign_targets_for cuts to them)
        caps = pso.review_caps(history, pb.SPORT)
        for w in all_weeks:
            if w.start in caps:
                sw(w).review_cap, sw(w).review_from = caps[w.start]
    hard: Set[dt.date] = {s.date for w in past for s in w.sessions if s.hard_or_long}
    hard |= {s.date for s in carried if s.hard_or_long}
    ctx.load = pe.load_model(snap, ctx, pb.SPORT)
    if layout is not None:
        ctx.load.enforced = False
    if ctx.load.lpm and pb.SPORT not in ctx.load.lpm and "all" in ctx.load.lpm:
        ctx.warnings.append({"id": "load_rate_fallback", "dates": [],
                             "detail": "no recorded ride with a Garmin training load: planned rides count at the "
                                       "all-sport load per minute"})
    if w0 is not None:
        enforce_acwr(bp, w0)
    # a rebuild: the stored weeks that ended by today go first in the chain (place() only counts them; a stored
    # base holds), so the weeks after grow from them as stored, not again from the start
    assign_targets_for(bp, [w for w in past if w.kind != "week0"] + weeks, hard)
    _say_base_mix(bp, weeks)
    _say_floor_cut(bp)
    bp.built = True
    for w in all_weeks:
        enforce_acwr(bp, w)
    return bp, all_weeks


def _ride_min(s: pe.Session) -> int:
    return pb.minutes(pb.ride_seconds(s))


def bike_long_held(bp: BikePlan, weeks: Sequence[pe.Week]) -> Optional[Dict[str, Any]]:
    """The rides' long_held (pe.long_held): the ride's cap, twice a triathlon's bike leg, the longest recent
    ride."""
    limits: List[Tuple[Optional[float], str]] = [
        (bp.cap, f"the long ride's cap ({pb.minutes(bp.cap)} min: the event's, or max_long_ride_min)"),
        (bp.tri_need_s, f"twice the bike leg's estimated duration ({pb.minutes(bp.tri_need_s or 0.0)} min)"),
        (bp.longest, f"your longest ride of the last {pb.RULES['history_weeks']} weeks ({pb.minutes(bp.longest)} "
                     f"min): a long ride is never shorter than it while the week allows it")]
    return pe.long_held([w for w in weeks if not w.history], pb.SPORT, "ride time", lambda v: f"{pb.minutes(v)} min",
                        pb.ride_seconds, lambda w: float(sw(w).target), limits, int(pe.RULES["long_held_weeks"]),
                        float(pb.RULES["round_s"]))


def bike_answer(bp: BikePlan, all_weeks: List[pe.Week]) -> Dict[str, Any]:
    """A bike plan's answer (plan_engine.build_plan's keys) from bike_weeks."""
    ctx = bp.ctx
    inputs, snap = bp.inputs, ctx.snapshot
    today = snap.today
    ride_placed = pe.placed_of(pb.SPORT, pb.ride_seconds)
    before = {w.start: ride_placed(w) for w in all_weeks} if inputs.overrides else {}
    long_before = pe.long_of(all_weeks, pb.SPORT, _ride_min) if inputs.overrides else {}
    applied, refused = pso.apply(all_weeks, ctx, bike_ops(bp)) if inputs.overrides else ([], [])   # step E
    pe.volume_after_passes(ctx.warnings, all_weeks, pb.SPORT, ride_placed, before,
                           lambda w: f"{pb.minutes(ride_placed(w))} of {pb.minutes(sw(w).target)} min", 1.0)
    pe.held_after_passes(ctx.warnings, all_weeks, pb.SPORT, _ride_min, long_before)
    held = bike_long_held(bp, all_weeks)
    if held is not None:
        ctx.warnings.append(held)
    ctx.warnings.extend(pe.calendar_warnings(snap.fixed, all_weeks, inputs, ctx.windows, today))
    week_list = [week_json(bp, w) for w in all_weeks]
    pe.race_sessions_json(week_list, all_weeks, inputs, ctx.load, ctx.rules)
    echo = inputs.echo()
    summ = summary([w for w in all_weeks if not w.history])
    real = [w for w in all_weeks if w.kind != "week0" and not w.history]
    peak_s = max((planned_s(w) for w in real), default=0.0)
    long_s = max((pb.ride_seconds(s) for w in real for s in w.sessions if s.role == "long"), default=0.0)
    feas = feasibility(bp, len([w for w in all_weeks if w.kind != "week0"]), peak_s, long_s)
    acwr = acwr_answer(bp, all_weeks)
    if ctx.load is not None and not ctx.load.lpm:
        ctx.missing.append("training_load")
    elif ctx.load is not None and not ctx.load.checks:
        ctx.missing.append("garmin_load")
    basis_weeks: Dict[str, Dict[str, Any]] = {w.start.isoformat(): {"base_s": sw(w).base} for w in all_weeks
                                              if w.kind == "normal" and (not w.history or sw(w).base > 0)}
    for start, caps in pso.basis_caps(all_weeks, pb.SPORT).items():   # plan_review's caps, for the next rebuild
        basis_weeks.setdefault(start, {}).update(caps)
    basis = {"born": (ctx.born or today).isoformat(), "sport": pb.SPORT, "v0_s": bp.v0, "v0_raw_s": bp.v0_recorded,
             "longest_s": bp.longest, "ceiling_s": bp.ceiling, "biggest_s": bp.biggest, "weeks": basis_weeks}
    plan: Dict[str, Any] = {
        "kind": "training_plan", "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs, bp.event_s),
        "b_races": pe.b_races_answer(ctx.windows),
        "start": {"bike_min0": pb.minutes(bp.v0_recorded), "longest_ride_8w_min":
                  pb.minutes(bp.longest) if snap.longest_ride_8w_s else None,
                  "ftp_w": snap.ftp_w, "targets": bp.targets.mode},
        "summary": summ,
        "weeks": week_list,
        "warnings": pe._dedupe(ctx.warnings),
        "feasibility": feas,
        "missing": sorted(set(ctx.missing)),
        "assumptions": bp.assumptions,
        "overrides": {"applied": applied, "refused": refused},
        "acwr": acwr,
        "inputs": echo,
        "content_hash": pe.content_hash(pe.RULES_VERSION, echo, week_list),
        "_check": {"weeks": all_weeks, "ctx": ctx, "bike": bp, "basis": basis},
    }
    inv = bike_invariants_built(bp, all_weeks)
    inv = [{k: v for k, v in x.items() if k != "problems"} for x in inv]
    plan["invariants"] = {"ok": all(x["ok"] for x in inv), "failed": [x for x in inv if not x["ok"]],
                          "checked": [x["id"] for x in inv if not x.get("not_enforced")],
                          "not_enforced": [{"id": x["id"], "detail": x["detail"]} for x in inv
                                           if x.get("not_enforced")],
                          "held": [{"id": x["id"], "days": len(x["held"]),
                                    "detail": "above the limit with nothing left to cut: " + "; ".join(x["held"][:5])}
                                   for x in inv if x.get("held")]}
    plan["what_if"] = []
    return plan


def check_plan(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The invariants of a bike or multisport plan built by build_multi (plan_engine.check_invariants' shape)."""
    if "multi" in plan["_check"]:
        return [{k: v for k, v in x.items() if k != "problems"}
                for x in multi_invariants(plan["_check"]["multi"], plan["_check"]["weeks"])]
    return check_ride_plan(plan)


def assess_multi(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a bike race: the ride history, the start, the targets, the event's duration and
    the feasibility with the peak week and long ride build_multi would plan (per_sport.bike). A swim race: plan_swim's
    own assessment."""
    check_inputs(inputs)
    if combined(inputs):
        return assess_combined(inputs, snap, rules)
    if inputs.sport == "swim":
        swim: Dict[str, Any] = plan_swim.assess(inputs, snap, rules)
        return swim
    return assess_ride(inputs, snap, rules)


# --- B races (v4, step E) ------------------------------------------------------------------------------------------
# plan_bike holds the rules (b_long_limit_s, b_window_problems); these apply them to a BikePlan.

def b_long_capped(bp: BikePlan, day: dt.date, long_s: float) -> float:
    """Rule 7 for the long ride on `day` (warning b_race_capped when it binds): 0 when it is too soon after a
    B race (the day gets an easy ride), else at most the limit around a B race."""
    if not bp.ctx.windows:
        return long_s
    weeks = bp.ctx.all_weeks
    limit, soon = pb.b_long_limit_s(bp.ctx, day, weeks, pb.b_ref_s(weeks, day, bp.inputs.race_date, bp.longest))
    br = bp.ctx.rules["b_race"]
    if soon is not None:
        bp.ctx.warnings.append({"id": "b_race_capped", "dates": [day.isoformat()],
                                "detail": f"no long ride: under {br['long_after_min_days'][soon.kind]} days after the "
                                          f"{pe.B_KIND_TEXT.get(soon.kind, soon.kind)} B race on "
                                          f"{soon.date.isoformat()}"})
        return 0.0
    if limit is not None and long_s > limit + EPS_S:
        why = pb.b_long_reason_s(bp.ctx, day, weeks) or "around a B race"
        if pb.floor_s(limit) < float(pb.RULES["easy_min_s"]) - EPS_S:
            # under one easy ride the day has no long ride (fill_week places none), as rule 7's run text says;
            # "held at 30 min" stood beside the day's 45-minute easy ride (fuzz of the warning-number checker)
            bp.ctx.warnings.append({"id": "b_race_capped", "dates": [day.isoformat()],
                                    "detail": f"no long ride: {why}, it would be under "
                                              f"{pb.minutes(float(pb.RULES['easy_min_s']))} min; the minutes it loses "
                                              f"are not made up"})
            return pb.floor_s(limit)
        bp.ctx.warnings.append({"id": "b_race_capped", "dates": [day.isoformat()],
                                "detail": f"the long ride is held at {pb.minutes(pb.floor_s(limit))} min, {why}; "
                                          f"the minutes taken off are not made up"})
        return pb.floor_s(limit)
    return long_s


def b_easy_capped(bp: BikePlan, day: dt.date, secs: float) -> float:
    """An easy ride inside a B window: at most b_window_easy_max_s (not made up)."""
    cap = float(pb.RULES["b_window_easy_max_s"])
    if bp.ctx.window_factor(day) is None or secs <= cap:
        return secs
    race = next((bw.race for bw in bp.ctx.windows if bw.factor(day, bp.ctx.rules) is not None), None)
    what = (f"the {pe.B_KIND_TEXT.get(race.kind, race.kind)} B race on {race.date.isoformat()}" if race is not None
            else "a B race")
    bp.ctx.warnings.append({"id": "b_race_capped", "dates": [day.isoformat()],
                            "detail": f"easy rides around {what} are at most {pb.minutes(cap)} min"})
    return cap


# --- overrides (v4, step E: plan_sport_overrides) ------------------------------------------------------------------

def bike_invariants_built(bp: BikePlan, weeks: List[pe.Week]) -> List[Dict[str, Any]]:
    """bike_invariants with the rules that compare weeks counted on the plan as built (a reduce-only override's
    rides as they were, plan_sport_overrides.merged)."""
    return pso.merged(weeks, bp.ctx, lambda ws: bike_invariants(bp, ws))


def bike_ops(bp: BikePlan) -> pso.SportOps:
    """What plan_sport_overrides needs to edit a bike plan: sizes in minutes, the rides rebuilt at a length."""
    br = pb.RULES

    def size(s: pe.Session) -> float:
        return pb.ride_seconds(s) / 60.0

    def resize(s: pe.Session, mins: float) -> Optional[pe.Session]:
        secs = pb.floor_s(mins * 60.0 + 1e-6)
        if s.role not in ("easy", "long") or secs < float(br["easy_min_s"]):
            return None
        return pb.make_ride(s.key, s.date, s.role, secs)

    def easy(s: pe.Session) -> Optional[pe.Session]:
        secs = min(pb.floor_s(pb.ride_seconds(s)), float(br["easy_max_s"]))
        return pb.make_ride(s.key, s.date, "easy", secs) if secs >= float(br["easy_min_s"]) else None

    def day_ok(s: pe.Session, day: dt.date, w: pe.Week, ignore: Sequence[pe.Session]) -> Optional[pso.Refusal]:
        if not w.start <= day <= w.end:
            return ("move_within_week", day.isoformat(), f"{w.start.isoformat()}..{w.end.isoformat()}")
        if day <= bp.today:
            return ("past_day", day.isoformat(), bp.today.isoformat())
        i = bp.inputs
        # live test B10: the ride's own day rules only; the other sports' sessions that day (a plan of several
        # sports) are the plan-wide rules', which name them (one_hard_per_day, max_sessions_per_day)
        if (day.weekday() not in ride_days(i) or day in i.blocked_dates or bp.ctx.b_race_on(day) is not None
                or any(f.sport == pb.SPORT and not f.own for f in bp.ctx.fixed.get(day, ()))
                or not (bp.ctx.opens_after or bp.today) < day < i.race_date):
            return ("not_a_ride_day", day.isoformat(),
                    "a ride day that is not a rest day, a blocked date, a race day or a day with a fixed ride")
        if any(x is not s and all(x is not y for y in ignore) and x.date == day and pso.mine(x, ops)
               for x in w.sessions):
            return ("one_session_per_sport_per_day", day.isoformat(),
                    "one ride a day (swap {date, date_b} exchanges two days' rides)")
        return None

    def reenforce(weeks: List[pe.Week]) -> None:
        for w in weeks:
            enforce_acwr(bp, w)

    ops = pso.SportOps(pb.SPORT, "minutes", size, resize, easy, float(br["easy_min_s"]) / 60.0, day_ok,
                       lambda ws: bike_invariants(bp, ws), pb.QUALITY_ROLES, reenforce=reenforce,
                       easy_share_min=float(br["easy_share_min"]))
    return ops


# --- the bike halves of plan_multi's entries -----------------------------------------------------------------------

def build_ride(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
               born: Optional[dt.date] = None, history: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The plan for a bike A race (build_multi's, after check_inputs)."""
    bp, all_weeks = bike_weeks(inputs, snap, rules, born=born, history=history)
    return bike_answer(bp, all_weeks)


def check_ride_plan(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The invariants of a bike plan built by build_ride (check_plan's)."""
    bp: BikePlan = plan["_check"]["bike"]
    return [{k: v for k, v in x.items() if k != "problems"} for x in bike_invariants_built(bp, plan["_check"]["weeks"])]


def assess_ride(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a bike race (assess_multi's, after check_inputs): the ride history, the start, the
    targets, the event's duration and the feasibility with the peak week and long ride build_ride would plan
    (per_sport.bike)."""
    bp = _start(snap, inputs, rules)
    missing = list(bp.ctx.missing)
    peak = long_s = None
    n: Optional[int] = None
    try:
        plan = build_ride(inputs, snap, rules)
        peak, long_s = plan["summary"]["peak_min"], plan["summary"]["peak_long_min"]
        n = int(plan["summary"]["weeks"] or 0)
        missing = list(plan["missing"])
    except pe.PlanError as exc:
        missing.append(f"plan: {exc}")
        first = pe.week1_start(snap.today)
        if inputs.race_date > first:
            n = (pe.monday(inputs.race_date) - first).days // 7 + 1
    feas = feasibility(bp, n, peak * 60.0 if peak is not None else None,
                       (long_s or 0.0) * 60.0 if peak is not None else None)
    rides = list(snap.bike_week_rides) + [0] * max(0, len(snap.bike_week_s) - len(snap.bike_week_rides))
    speed = pb.ride_speed(snap)
    return {
        "kind": "plan_assessment", "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs, bp.event_s),
        "weeks_to_race": n,
        "per_sport": {pb.SPORT: {
            "history": [{"minutes": pb.minutes(s), "rides": k} for s, k in zip(snap.bike_week_s, rides)],
            "avg_min_4w": pb.minutes(bp.v0_recorded) if snap.bike_week_s else None,
            "longest_ride_8w_min": pb.minutes(bp.longest) if snap.longest_ride_8w_s else None,
            "ride_speed_kmh": round(speed * 3.6, 1) if speed else None,
            "ftp_w": snap.ftp_w, "targets": bp.targets.mode,
            "event_minutes": pb.minutes(bp.event_s) if bp.event_s else None,
            "long_ride_cap_min": pb.minutes(bp.cap),
            "projected_peak_min": peak, "projected_long_min": long_s}},
        "assumptions": bp.assumptions,
        "acwr": snap.acwr,
        "feasibility": feas,
        "missing": sorted(set(missing + feas["missing"])),
    }

# =============================================================================================================
# Multisport plans (step D): the coordinator
# =============================================================================================================
#
# A plan whose A race is a triathlon, or that schedules more than one sport (a bike race with runs, a run race
# with rides, a triathlon with two or three sports planned). Each sport keeps its own planner (the run planner of
# plan_engine, bike_weeks above, plan_swim.swim_weeks): its weekly volumes by the one generic chain, its session
# library, its invariants. The coordinator drives them through one interface (SportPlanner):
#
#  1. one week grid (pe.skeleton: every planner's weeks are the same weeks);
#  2. a week layout per week (plan_tri.week_layout_candidates): the long session of each sport, its quality days
#     and the brick, under the rest days, each sport's days, at most 2 sessions a day, at most 1 hard session a
#     day (a brick's ride and run are one), D5 and nothing hard next to a brick (a triathlon's long ride and long
#     run may still be on adjacent days: plan_tri's long_pair); the previous week's hard days
#     count as fixed on its day -1; the defaults' quality steps down (MULTI_RULES ladder) when a week has no
#     layout, else the plan fails plainly (no_week_layout);
#  3. the planners place their sessions on those days in a fixed order: rides, then the brick runs, then swims,
#     then runs (plan_engine's fill_week), each later planner seeing the earlier ones' sessions as its own fixed
#     sessions (pe.FixedSession(own=True)) and the layout's free days for easy sessions;
#  4. the combined load cap (rule 12) over every sport (combined_cap);
#  5. the invariants: each sport's own loop, then the plan-wide ones (multi_invariants).
#
# Sports not in plan_sports stay on the Garmin calendar as fixed sessions (snap.fixed), as before.

MULTI_RULES: Dict[str, Any] = {
    # quality sessions a week per sport when the input is its default (quality_per_week 2, bike_quality None,
    # swim_quality 2). A triathlon: one per sport (all presets), since one hard session a day and D5 never fit
    # 2/2/2 with three long sessions. A brick week keeps one run quality session when a layout fits it (one hard
    # session a day, D5, nothing hard the day before or after the brick); when none fits, its defaulted count steps
    # down as any other (the ladder, in MultiLayout.turn_order's order: a run and a swim that do not both fit take
    # turns week by week) and the brick run stands for it (warning brick_run_quality).
    "tri_quality": {"sprint": {"swim": 1, "bike": 1, "run": 1}, "olympic": {"swim": 1, "bike": 1, "run": 1},
                    "70.3": {"swim": 1, "bike": 1, "run": 1}, "full": {"swim": 1, "bike": 1, "run": 1}},
    "brick_week_run_quality": 1,
    # D-hard (owner's Claude-app test): at most this many days in a row hold a hard or long session of any sport
    # (D5 alone let a land and a water day alternate: a quality ride, a long swim, a quality run on three days);
    # the long pair is two, so the days around it hold none. A layout constraint first; a week no layout fits
    # with it is laid out without it (warning hard_days_relaxed names the days)
    "max_hard_days_in_a_row": 2,
    # another multisport plan: the race's sport keeps its own default (2), each other sport 1
    "race_quality": 2, "support_quality": 1,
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
    "tri_long_ride_of_leg": RIDE_RULES["tri_long_ride_of_leg"],
    # 1.2.0 live test (B4): a triathlon sport whose longest long session is under this share of what its leg
    # needs warns long_short_of_race (plan_multi.long_short_of_race)
    "long_of_race_warn": 0.8,
    # 1.2.0 live test (B4): a cut long ride yields to one easy ride over this share of the week (RIDE_RULES)
    "cut_long_yield_share": RIDE_RULES["cut_long_yield_share"],
    "support_long_ride_s": 10800.0,
    # the race distance a sport's planner follows when it is not the race's sport (its long-session caps):
    # runs as for a 10K, rides as for a 60 km ride, swims as for 1500 m
    "support_run_distance": "10k", "support_bike_m": 60000.0, "support_swim_m": 1500.0,
    # rules v5 (C7): a supporting sport whose biggest planned week is this many times its start or more says so
    # (warning support_ramp): it builds beside the race's own sport, on the ceiling of a race of its own
    "support_ramp_warn": 1.25,
    # a new runner in a multisport plan (no run in the last 4 weeks): starts at 15 km a week (warning sport_new)
    "run_start_m": 15000.0,
    # rule 12, combined: cut steps (easy run 1 km, easy ride 5 min, easy swim 200 m; a long session 5% of its
    # week's target) and floors (easy run: easy_min_km; easy ride 45 min; easy swim SWIM_RULES floor_m; every
    # sport's week not under acwr min_keep_of_target x its target)
    "cut": {"run_easy_m": 1000.0, "bike_easy_s": 300.0, "swim_easy_m": 200.0, "long_share": 0.05},
    "peak_ceiling": 1.3,   # split_peak's ceiling on each sport's own history (the run's of_max_week)
    # feasibility: the fewest weeks per preset (fail below)
    "min_weeks": {"sprint": 6, "olympic": 8, "70.3": 12, "full": 16},
}
SPORT_ORDER: Tuple[str, ...] = ("run", "bike", "swim")   # ties in the load cut; the answer's by_sport order
PLACE_ORDER: Tuple[str, ...] = ("swim", "bike", "run")   # placement: swims (the fewest days), rides, runs
TEXT_TRI_ONLY = "tri_preset, legs and brick_day are for a triathlon (sport tri)"
# the per-sport invariants each planner checks on its own sessions (ids prefixed "<sport>.")
SPORT_INVARIANTS: Tuple[str, ...] = ("growth_cap", "deload_depth", "deload_lower", "long_cap", "long_step", "peak_long_timing",
                                     "easy_share", "peak_ceiling", "bands_match_roles", "a_taper", "last_quality")


def combined(i: pe.PlanInputs) -> bool:
    """A plan the coordinator builds: a triathlon, or more than one sport scheduled."""
    return i.sport == "tri" or len(i.sports) > 1 or i.goal != "race"   # 1.2.2: a fitness plan of any sports


def tri_legs(i: pe.PlanInputs) -> "plan_tri.Legs":
    if i.legs_m is not None:
        return plan_tri.Legs(pe.Meters(float(i.legs_m[0])), pe.Meters(float(i.legs_m[1])),
                             pe.Meters(float(i.legs_m[2])))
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
    return plan_tri.nearest_preset(tri_legs(i), _swim_pace(snap), pe.MetersPerSecond(bike) if bike else None,
                                   pe.MetersPerSecond(run) if run else None)


def _defaulted(i: pe.PlanInputs) -> Dict[str, bool]:
    """Per sport: its quality input is the default (the coordinator's default then applies). A run or swim count
    the athlete gave (quality_given) is never the default, even when it equals the sport-alone default 2 (F5)."""
    return {"run": "run" not in i.quality_given and i.quality_per_week == 2, "bike": i.bike_quality is None,
            "swim": "swim" not in i.quality_given and i.swim_quality == 2}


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
            out[s] = int(MULTI_RULES["support_quality"] if not own else
                         default_bike_quality(i) if s == "bike" else MULTI_RULES["race_quality"])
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
    base = pe.PlanInputs(race_date=i.race_date, run_days=i.run_days, rest_days=i.rest_days,
                         blocked_dates=i.blocked_dates, b_races=sport_b_races(i, sport))
    goal = i.goal_time_s if race else None
    if sport == "run":
        if legs is not None:
            dist: Dict[str, Any] = {"race_distance": "custom",
                                    "distance_m": min(42195.0, max(3000.0, float(legs.run_m)))}
        elif race:
            dist = {"race_distance": i.race_distance, "distance_m": i.distance_m}
        else:
            dist = {"race_distance": str(MULTI_RULES["support_run_distance"])}
        return dataclasses.replace(base, goal_time_s=goal, long_run_day=i.long_run_day,
                                   quality_per_week=int(q.get("run", i.quality_per_week)),
                                   max_long_km=i.max_long_km, long_share=i.long_share, **dist)
    if sport == "bike":
        # a triathlon's bike leg at least the bike planner's shortest event (a 5-19 km custom leg follows a 20 km
        # ride's rules, as the run and swim legs follow their planners' shortest races)
        bike_min_m = float(pb.RULES["event_km"][0]) * 1000.0
        bike_m = max(bike_min_m, float(legs.bike_m)) if legs is not None else (
            i.distance_m if race else float(MULTI_RULES["support_bike_m"]))
        return dataclasses.replace(base, sport="bike", race_distance="custom", distance_m=bike_m, goal_time_s=goal,
                                   plan_sports=("bike",), bike_days=i.bike_days, long_ride_day=i.long_ride_day,
                                   bike_quality=q.get("bike", i.bike_quality), max_long_ride_min=i.max_long_ride_min)
    swim_m = max(400.0, float(legs.swim_m)) if legs is not None else (
        i.distance_m if race else float(MULTI_RULES["support_swim_m"]))
    return dataclasses.replace(base, sport="swim", race_distance="custom", distance_m=swim_m, goal_time_s=goal,
                               plan_sports=("swim",), swim_days=i.swim_days, long_swim_day=i.long_swim_day,
                               long_swim_day_given=i.long_swim_day_given,
                               swim_quality=min(2, int(q.get("swim", i.swim_quality))),
                               max_long_swim_m=i.max_long_swim_m, swim_threshold_s=i.swim_threshold_s,
                               pool_length_m=i.pool_length_m)


def check_combined(i: pe.PlanInputs) -> None:
    """A multisport plan's inputs (PlanError with a fixed text): the shared ones here, each planned sport's own
    through its planner's checks on its sub_inputs (the same input names)."""
    sports = i.sports
    days_ok = all(set(x) <= set(range(7)) for x in (i.run_days, i.rest_days, i.bike_days, i.swim_days))
    if not days_ok:
        raise pe.PlanError("run_days, bike_days, swim_days and rest_days are weekdays")
    for name, d in (("long_run_day", i.long_run_day), ("long_ride_day", i.long_ride_day),
                    ("long_swim_day", i.long_swim_day), ("brick_day", i.brick_day)):
        if d is not None and d not in range(7):
            raise pe.PlanError(f"{name} must be a weekday")
    for b in i.b_races:   # 1.2: every kind; each planner plans around those that shape its sport (D5)
        if b.kind not in pe.B_RACE_KINDS:
            raise pe.PlanError(pe.TEXT_B_RACE_KIND)
    for o in i.overrides:   # 1.2: routed to their sport's planner by the coordinator (apply_overrides)
        if o.kind not in pe.OVERRIDE_KINDS:
            raise pe.PlanError("unknown override kind")
        if o.sport is not None and o.sport not in plan_sports.SPORTS:
            raise pe.PlanError("an override sport must be run, bike or swim")
    if i.course_id is not None or i.easy_band_slowdown:
        raise pe.PlanError("course_id and easy_band_slowdown are for running plans")
    if "bike" not in sports and (i.bike_days or i.long_ride_day is not None or i.bike_quality is not None
                                 or i.max_long_ride_min is not None):
        raise pe.PlanError("bike_days, long_ride_day, bike_quality and max_long_ride_min are for a plan that "
                           "schedules rides (plan_sports bike)")
    given = i.quality_given
    if len(set(given)) != len(given) or not set(given) <= {"run", "bike", "swim"} & set(sports) \
            or ("bike" in given and i.bike_quality is None):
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
    q = {"run": i.quality_per_week, "bike": i.bike_quality if i.bike_quality is not None else 1,
         "swim": i.swim_quality}
    for s in sports:
        sub = sub_inputs(i, s, q)
        if s == "run":
            pe.check_inputs(sub)
        elif s == "bike":
            check_inputs(sub)
        else:
            plan_swim.check_inputs(sub)


MULTI_RULES_TRI_GOAL_S = (1800, 17 * 3600)   # a triathlon's goal_time: 0:30:00 to 17:00:00 (a full's cut-off)


# --- the week layout ---------------------------------------------------------------------------------------------


class FreeWeek(pe.PlanError):
    """A week had no layout at all after weeks before it were laid out under max_hard_days_in_a_row (D-hard):
    those weeks (`weeks`, their Mondays) are laid out again without the limit (lay_out_weeks). A PlanError with
    the week's reason where nothing catches it."""

    def __init__(self, message: str, weeks: Tuple[dt.date, ...]) -> None:
        super().__init__(message)
        self.weeks = weeks


def lay_out_weeks(make: Callable[[Set[dt.date]], "MultiLayout"]) -> "MultiLayout":
    """make(free_weeks), again with weeks freed of max_hard_days_in_a_row (FreeWeek) for each week that had no
    layout: the week before it, then every week before it; so the limit never fails a plan the weeks laid out
    without it fit (PlanError then, as before D-hard). D-hard: a deload laid its long swim on Sunday to keep
    Monday off the weekend's long ride and long run, and the next week, whose only swim day for the long swim
    was Monday, had none: the plan failed no_week_layout."""
    free: Set[dt.date] = set()
    while True:
        try:
            return make(free)
        except FreeWeek as e:
            free.update(e.weeks)

def long_pair_allowed(i: pe.PlanInputs) -> bool:
    """The plans whose long ride and long run may be on adjacent days, the long ride first (plan_tri's long_pair,
    the one exception to the hard-day spacing): a triathlon, and (1.2.2, owner's decision 6) a fitness plan that
    schedules runs and rides, so its default long ride is on Saturday before Sunday's long run and not midweek.
    A race plan with a supporting sport keeps its long sessions a day apart."""
    return i.sport == "tri" or (i.goal != "race" and {"run", "bike"} <= set(i.sports))


def run_first_given(i: pe.PlanInputs, brick: bool) -> bool:
    """A triathlon whose athlete chose a long_run_day the day before the long ride's day they gave (long_ride_day,
    or brick_day in a brick week): the long pair may then be the long run, then the long ride (with its brick),
    as asked (warning long_run_before_ride); the default layout is the long ride, then the long run."""
    ride = i.brick_day if brick and i.brick_day is not None else i.long_ride_day
    return i.sport == "tri" and ride is not None and i.long_run_day + 1 == ride


class MultiLayout:
    """The week layouts of a multisport plan and the day book every planner reads while it places (the
    pe.Context.layout / BikePlan / plan_swim hooks): which day holds each sport's long and quality sessions,
    and which days are still free for an easy session of a sport (at most 2 sessions a day counting the
    calendar, the sessions placed so far and the layout's slots of the sports still to place; one per sport).

    B races (1.2): sport_weeks holds each sport's own week grid (its B weeks are those of the B races that shape
    it, D5) and windows each sport's B windows. A sport's long and quality slots never go on its window days,
    its B weeks plan no quality session, and every B race of the plan is a calendar session on its day (a
    triathlon one as a brick: no hard session of any sport the day before or after)."""

    def __init__(self, inputs: pe.PlanInputs, snap: pe.Snapshot, weeks: Sequence[pe.Week],
                 quality: Mapping[str, int], preset_name: Optional[str], opens_after: dt.date,
                 no_long: Iterable[str] = (), sport_weeks: Optional[Mapping[str, Sequence[pe.Week]]] = None,
                 windows: Optional[Mapping[str, Sequence[pe.BWindow]]] = None,
                 b_races: Sequence[pe.BRace] = (), soft_weeks: Optional[Mapping[str, Iterable[dt.date]]] = None,
                 soft_quality: Optional[Mapping[str, Iterable[dt.date]]] = None, past: Sequence[pe.Week] = (),
                 first_opens: Optional[dt.date] = None,
                 technique_weeks: Optional[Mapping[str, Iterable[dt.date]]] = None,
                 quality_cap: Optional[Mapping[str, Mapping[dt.date, int]]] = None,
                 hard_counts: Optional[Mapping[str, Mapping[dt.date, int]]] = None,
                 free_weeks: Iterable[dt.date] = ()) -> None:
        self.inputs = inputs
        # D-hard: the weeks laid out without max_hard_days_in_a_row from the start (lay_out_weeks: a week whose
        # layout under the limit left the next week none at all, even without the limit)
        self.free_weeks: Set[dt.date] = set(free_weeks)
        # 5.1 (owner's Claude-app test): the hard quality sessions each week's kinds give a sport's planner (the
        # run's assign_quality: a base week of strides and one threshold run holds one): the layout gives the
        # sport no more hard slots than that, so the day it could not fill goes to another sport's session
        self.hard_counts: Dict[str, Dict[dt.date, int]] = {s: dict(d) for s, d in (hard_counts or {}).items()}
        # owner's second live test (N1): the most quality sessions of a sport a week holds, where its planner
        # placed fewer on the slots an earlier layout gave it (a ride too small beside the long ride): the slot
        # it could not fill is no hard day of the layout, so another sport's quality session may take it
        self.quality_cap: Dict[str, Dict[dt.date, int]] = {s: dict(d) for s, d in (quality_cap or {}).items()}
        # an anchored rebuild: the day the plan was first built opened after (first_opens); its weeks over by today
        # (past) and its current week are laid out again as then, only for the turns' state (_turn_state), so the
        # quality run and swim keep their turns where the stored plan had them
        self.first_opens = opens_after if first_opens is None else first_opens
        # the weeks whose quality kinds for a sport hold no hard session but still take its slot (a triathlon's
        # base-week technique swim): such a week never takes a turn from another sport's hard session (turn_order)
        self.soft_quality: Dict[str, Set[dt.date]] = {s: set(ds) for s, ds in (soft_quality or {}).items()}
        # 1.2.0 final review V1-3: the weeks whose quality kinds for a sport are a technique swim only, which the
        # swim planner places on any free swim day with or without the layout's slot: a slot stepped down there
        # takes nothing away, so quality_reduced does not count the week
        self.technique_weeks: Dict[str, Set[dt.date]] = {s: set(ds) for s, ds in (technique_weeks or {}).items()}
        # the weeks whose quality kinds for a sport are no hard session (a run base week's strides): no hard slot
        self.soft_weeks: Dict[str, Set[dt.date]] = {s: set(ds) for s, ds in (soft_weeks or {}).items()}
        self.sport_weeks: Dict[str, Dict[dt.date, pe.Week]] = {
            s: {w.start: w for w in ws} for s, ws in (sport_weeks or {}).items()}
        self.windows: Dict[str, List[pe.BWindow]] = {s: list(ws) for s, ws in (windows or {}).items()}
        self.window_days: Dict[str, Set[dt.date]] = {s: {d for bw in ws for d in bw.days()}
                                                     for s, ws in self.windows.items()}
        self.b_races = tuple(b_races)
        self.no_long = set(no_long)   # sports whose planner never has a long session (a sprint's swim)
        self.snap = snap
        self.preset = preset_name
        self.quality = dict(quality)
        self.opens_after = opens_after
        self.sports = tuple(s for s in plan_tri.TRI_SPORTS if s in inputs.sports)
        self.layouts: Dict[dt.date, plan_tri.WeekLayout] = {}
        # 1.2.3 review (E4): each week with blocked dates laid out as if nothing were blocked (_free_layout), for
        # the run planner's dry week of blocked_run_dropped (without_blocked); never a placed session's layout
        self.free_layouts: Dict[dt.date, Optional[plan_tri.WeekLayout]] = {}
        # each laid-out week's (brick, the hard sessions of the Sunday before) as its search had them
        # (counterfactual_slots)
        self.searched: Dict[dt.date, Tuple[bool, Tuple[plan_tri.FixedSession, ...]]] = {}
        self.brick_min: Dict[dt.date, int] = {}
        self.week_quality: Dict[dt.date, Dict[str, int]] = {}
        # the slots a week's sport had before quality_cap held it (quality_not_kept counts them)
        self.size_capped: Dict[str, Dict[dt.date, int]] = {}
        self.reduced: Dict[str, List[str]] = {}
        # every week a sport's count stepped down in: week -> (the count asked, the sessions fewer), for the
        # numbers quality_reduced says; given_reduced: the weeks a supporting sport's count the athlete gave
        # stepped down so the race's own sport kept one quality session (rules v5, _search)
        self.reduced_by: Dict[str, Dict[str, Tuple[int, int]]] = {}
        self.given_reduced: Dict[str, List[str]] = {}
        # the quality_reduced warnings given_reduced said, per sport: build_combined recounts them from the
        # sessions placed (_recount_given_reduced)
        self.given_said: Dict[str, Dict[str, Any]] = {}
        self.long_dropped: Dict[str, List[str]] = {}
        self.b_long_dropped: Dict[str, List[str]] = {}   # 1.2: the same in a B race's weeks
        self.support_long_dropped: Dict[str, List[str]] = {}   # a supporting sport's long session yielded
        self.partial_reduced: Dict[str, List[str]] = {}   # the same in a rebuild's current week (after today)
        self.partial_long_dropped: Dict[str, List[str]] = {}
        self.tight_long_dropped: Dict[str, List[str]] = {}   # a triathlon week no layout fits with every long
        # release review F1: the same in a week with blocked dates (their days hold no slot: _allowed)
        self.blocked_reduced: Dict[str, List[str]] = {}
        self.blocked_long_dropped: Dict[str, List[str]] = {}
        # fuzz cluster A: the same where every day of the sport in the week is blocked (no slot day at all)
        self.blocked_out_reduced: Dict[str, List[str]] = {}
        self.blocked_out_long: Dict[str, List[str]] = {}
        # verifier of final7 (V2-F1): a rebuild's current week whose days after today hold no day of the sport
        self.partial_out_long: Dict[str, List[str]] = {}
        self.partial_out_reduced: Dict[str, List[str]] = {}   # 1.2.2 review: the same for its quality sessions
        self.run_first: List[str] = []   # weeks whose long run is the day before the long ride (run_ride_pair)
        # D-hard: the days of each run of more than max_hard_days_in_a_row hard days a week's layout makes because
        # no layout fit without one (warning hard_days_relaxed)
        self.hard_relaxed: List[Tuple[dt.date, ...]] = []
        self.moved: Dict[str, List[str]] = {}   # weeks whose long session is not on the day asked (_asked_long_days)
        self.grid: Dict[dt.date, pe.Week] = {w.start: w for w in weeks}
        self.reserved: Dict[dt.date, Set[str]] = {}
        self.taken: Dict[dt.date, Dict[str, int]] = {}
        self.done: Set[str] = set()
        self.cal: Dict[dt.date, int] = {}
        self.ceilings: Dict[str, float] = {}
        self.ramp_at: Dict[dt.date, float] = {}   # a triathlon's ramp (set_ramp, week_ceiling)
        self.long_caps: Dict[str, float] = {}
        self.run_keep: Set[dt.date] = set()   # days the swims and rides leave a slot on for an easy run
        # 1.2.0 app test: the brick weeks no layout fit a run quality session in (the defaulted run count stepped
        # down in _search), told in a warning (brick_run_quality) instead of weeks without a hard run and no word
        self.brick_weeks: List[str] = []
        # 1.2.0 owner decision (brick-week quality): a normal week that holds the quality session of one defaulted
        # sport but not of another gives it to the sport that had none in the previous normal week (turn_order).
        # last_quality: each sport's hard quality sessions in the layout of the last normal week; turns: the weeks
        # a sport stepped down for another's turn, and turn_to the sports that took it (said in quality_reduced
        # and brick_run_quality)
        self.last_quality: Dict[str, int] = {}
        # rules v5 (C6): each sport's (hard quality slots its normal weeks asked of the layout, slots they got)
        # since its last deload; a deload after normal weeks that asked and got none holds none either
        # (deload_hold: the deloads held so, read by _counts; warning quality_reduced names them)
        self.block_quality: Dict[str, Tuple[int, int]] = {}
        self.deload_hold: Dict[str, Set[dt.date]] = {}
        self._asked: Dict[str, int] = {}   # the counts the last search started from (_counts)
        self._brick_stood = False   # the last search's brick run stands for the run's quality session
        self.turns: Dict[str, List[str]] = {}
        self.turn_to: Dict[str, Set[str]] = {}
        # the triathlon preset's peak split per sport (build_combined): what a capped ceiling's warning says
        self.ceiling_notes: Dict[str, str] = {}
        # the sports whose triathlon ceiling is the preset's share of its peak week (split_peak limited_by
        # "share", not the sport's history): their leg's peak check is held to that ceiling (multi_feasibility)
        self.share_held: Set[str] = set()
        self.b_cal: Dict[dt.date, int] = {}   # the B races' share of cal (without_calendar keeps it)
        for b in self.b_races:   # a B race takes a session of its day (the sports it shapes plan none there)
            self.b_cal[b.date] = self.b_cal.get(b.date, 0) + 1
        self.cal = dict(self.b_cal)
        for f in snap.fixed:
            if not f.own:
                self.cal[f.date] = self.cal.get(f.date, 0) + 1
        phase_index: Dict[str, int] = {}
        prev_hard: Tuple[plan_tri.FixedSession, ...] = ()
        past_index: Dict[str, int] = {}
        past_hard: Tuple[plan_tri.FixedSession, ...] = ()
        for w in past:
            if w.kind != "week0":
                past_hard = self._turn_state(w, self._brick_of(w, past_index), past_hard)
        for w in weeks:
            if w.kind == "week0":
                continue
            brick = self._brick_of(w, phase_index)
            self.searched[w.start] = (brick > 0, prev_hard)   # the counterfactual check re-runs the search
            self._hold_deload(w)
            if any(d in self.inputs.blocked_dates for d in w.days()):
                self.free_layouts[w.start] = self._free_layout(w, brick > 0, prev_hard)
            try:
                layout, q = self._search(w, brick > 0, prev_hard)
            except pe.PlanError as e:
                # the week before laid out without the limit first; then every week before (the plan as it was
                # laid out before D-hard, from where this week's days were a fact of the weeks before)
                before = w.start - dt.timedelta(days=7)
                if before in self.layouts and before not in self.free_weeks:
                    raise FreeWeek(str(e), (before,)) from e
                earlier = tuple(d for d in self.layouts if d not in self.free_weeks)
                if earlier:
                    raise FreeWeek(str(e), earlier) from e
                raise
            run_at, ride_at = layout.long_days.get("run"), layout.long_days.get("bike")
            if run_at is not None and ride_at == run_at + 1:
                self.run_first.append(w.start.isoformat())
            for sport, want in self._asked_long_days(brick > 0).items():
                if layout.long_days.get(sport, want) != want:
                    self.moved.setdefault(sport, []).append(w.start.isoformat())
            self.layouts[w.start] = layout
            self.week_quality[w.start] = q
            if w.start > self.opens_after:
                self._note_turn(w, q)
            else:   # a rebuild's current week, open only after today: its turn as the whole week had it, after
                # the last week over by today (its Sunday's hard sessions, past_hard: with no Monday rest the
                # replay got a free hard Monday the stored plan did not have, and the weeks left swapped turns)
                self._turn_state(w, brick, past_hard)
            if brick and layout.brick_day is not None:
                self.brick_min[w.start] = brick
            for d, slot, _kind in layout.sessions():
                day = w.start + dt.timedelta(days=d)
                self.reserved.setdefault(day, set()).add("run" if slot == "brick" else slot)
            prev_hard = self._last_hard(w, layout)

    def _brick_of(self, w: pe.Week, phase_index: Dict[str, int]) -> int:
        """The brick run's minutes in week w (0: no brick), counting the week in phase_index."""
        brick = 0
        land = self.week_of("bike", w)   # the brick's week: the rides' (the runs' too: D5 groups them)
        if self.inputs.sport == "tri" and self.preset is not None and {"bike", "run"} <= set(self.sports) \
                and land.kind == "normal":
            brick = plan_tri.brick_run(land.phase, self.preset, phase_index.get(land.phase, 0),
                                       phase_index.get("build", 0))
        if land.kind == "normal":
            phase_index[land.phase] = phase_index.get(land.phase, 0) + 1
        return brick

    def _note_turn(self, w: pe.Week, q: Mapping[str, int]) -> None:
        """last_quality after normal week w laid out with the quality counts q (turn_order), and each sport's
        block_quality (C6): a normal week of the sport adds what it asked and got, its deload starts a new block."""
        for s in self.sports:
            kind = self.week_of(s, w).kind
            if kind == "deload":
                self.block_quality.pop(s, None)
            elif kind == "normal" and w.start not in self.soft_quality.get(s, ()) \
                    and w.start not in self.soft_weeks.get(s, ()):
                asked, got = self.block_quality.get(s, (0, 0))
                # a brick week's brick run stands for the run quality session it has no room for
                stood = 1 if s == "run" and self._brick_stood else 0
                self.block_quality[s] = (asked + int(self._asked.get(s, 0)), got + int(q.get(s, 0)) + stood)
        if w.kind != "normal":
            return
        for s in self.sports:   # a sport's own B week says nothing about its turn
            if self.week_of(s, w).kind == "normal":
                self.last_quality[s] = 0 if w.start in self.soft_quality.get(s, ()) else int(q.get(s, 0))

    _TURN_BOOKS = ("brick_weeks", "reduced", "long_dropped", "b_long_dropped", "support_long_dropped",
                   "partial_reduced", "partial_long_dropped", "tight_long_dropped", "blocked_reduced",
                   "blocked_long_dropped", "blocked_out_reduced", "blocked_out_long", "partial_out_long", "turns",
                   "turn_to", "partial_out_reduced", "reduced_by", "given_reduced")

    def _turn_state(self, w: pe.Week, brick: int, prev_hard: Tuple[plan_tri.FixedSession, ...]
                    ) -> Tuple[plan_tri.FixedSession, ...]:
        """Week w laid out as the plan first built it (every day open after first_opens), only for last_quality:
        an anchored rebuild's weeks over by today and its current week. Nothing else is kept (no layout, no
        warning); a week that has no layout now leaves the state as it was. Returns w's last-day hard sessions."""
        books = {k: copy.deepcopy(getattr(self, k)) for k in self._TURN_BOOKS}
        opens, self.opens_after = self.opens_after, self.first_opens
        self._hold_deload(w)
        try:
            layout, q = self._search(w, brick > 0, prev_hard)
        except pe.PlanError:
            return ()
        finally:
            self.opens_after = opens
            for k, v in books.items():
                setattr(self, k, v)
        self._note_turn(w, q)
        return self._last_hard(w, layout)

    def _hold_deload(self, w: pe.Week) -> None:
        """Rules v5 (C6): book in deload_hold each sport whose own week w is a deload after normal weeks (since
        its last deload) that asked the layout for a hard quality slot and got none in any of them: the deload
        holds none either. Before, the deload, with one run quality session fewer, had room for the swim's
        threshold set the build weeks never had: a 10K with swims swam its only quality swims in its deloads,
        which then held as many hard and long days as a build week."""
        for s in self.sports:
            asked, got = self.block_quality.get(s, (0, 0))
            if self.week_of(s, w).kind == "deload" and asked > 0 and got == 0:
                self.deload_hold.setdefault(s, set()).add(w.start)

    def _last_hard(self, w: pe.Week, layout: plan_tri.WeekLayout) -> Tuple[plan_tri.FixedSession, ...]:
        """The hard sessions of the layout's Saturday and Sunday, the next week's days -2 and -1 (D5 reads Sunday,
        max_hard_run both)."""
        return tuple(self._hard_on(layout, 5, w.start + dt.timedelta(days=5))
                     + self._hard_on(layout, 6, w.start + dt.timedelta(days=6)))

    def week_of(self, sport: str, w: pe.Week) -> pe.Week:
        """Grid week w as `sport`'s own grid has it (its kind and phase: the B weeks of its own B races)."""
        return self.sport_weeks.get(sport, {}).get(w.start, w)

    def calendar_takes(self, w: pe.Week) -> Tuple[Dict[str, int], Set[str]]:
        """D-cal (1.2.0 app test 1.5): week w's hard calendar sessions per sport (each takes one of the sport's
        quality slots) and the sports whose calendar holds a long session that week (no long slot: it is the
        week's long session). The size rule (plan_engine.calendar_long's 0.8 x the long target) is the sport
        planner's, which knows the target; the layout reads the classification only."""
        hard: Dict[str, int] = {}
        longs: Set[str] = set()
        for f in self.snap.fixed:
            if f.own or not w.start <= f.date <= w.end or f.sport not in self.sports:
                continue
            if f.hard:
                hard[f.sport] = hard.get(f.sport, 0) + 1
            if f.long:
                longs.add(f.sport)
        return hard, longs

    # the search --------------------------------------------------------------------------------------------
    def _counts(self, w: pe.Week, brick: bool) -> Dict[str, int]:
        q: Dict[str, int] = {}
        for s in self.sports:
            n = int(self.quality.get(s, 0))
            kind = self.week_of(s, w).kind
            if kind == "b_race":
                n = 0
            elif w.start in self.soft_weeks.get(s, ()):
                # release review RL-2: a week whose quality is strides only takes no hard layout slot (the run
                # planner lays the strides on any free day); a count the athlete gave kept that slot and dropped
                # every long session of a 70.3's week 1 instead
                n = 0
            elif kind == "race" and self.inputs.sport != "tri" and s != self.inputs.sport:
                # release review RL-1: a supporting sport plans no quality session in the A race week (a half
                # with rides got its first hard ride of the plan, 3 x 3 min at 106-120% FTP, 3 days before the race)
                n = 0
            elif kind != "normal" and not (kind == "taper" and s == self.inputs.sport):
                n = min(1, n)   # the race's own sport (not a triathlon) keeps its count in the taper, as alone
            if brick and s == "run" and _defaulted(self.inputs)["run"]:
                n = min(n, int(MULTI_RULES["brick_week_run_quality"]))
            if w.start in self.quality_cap.get(s, {}):
                n = min(n, self.quality_cap[s][w.start])
            if w.start in self.hard_counts.get(s, {}):
                n = min(n, self.hard_counts[s][w.start])
            if w.start in self.deload_hold.get(s, ()):   # C6: no quality the normal weeks before it had none of
                n = 0
            q[s] = min(n, int(plan_tri.RULES["triathlon"]["layout"]["max_quality_per_sport"]))
        cal_hard = self.calendar_takes(w)[0]   # D-cal: a hard calendar session is one of the sport's quality sessions
        return {s: max(0, n - cal_hard.get(s, 0)) for s, n in q.items()}

    def _allowed(self, sport: str, w: pe.Week) -> Tuple[int, ...]:
        """The weekdays of week w a slot (long or quality session) of `sport` may take: its days, not a day of
        one of its B windows (rule 7: easy sessions only there) nor a blocked date (release review F1: a slot
        laid on a blocked date was dropped by the sport's planner with no word, so a single blocked day took a
        triathlon's quality session and the plan failed quality_said)."""
        bdays = self.window_days.get(sport, set())
        return tuple(d for d in self._allowed_days(sport, w.start)
                     if w.start + dt.timedelta(days=d) not in bdays
                     and w.start + dt.timedelta(days=d) not in self.inputs.blocked_dates)

    def _spec(self, w: pe.Week, q: Mapping[str, int], brick: bool,
              prev_hard: Tuple[plan_tri.FixedSession, ...], pin: Mapping[str, int],
              drop: Tuple[str, ...] = (), guard: bool = False, hard_run: Optional[int] = None
              ) -> plan_tri.WeekSpec:
        i = self.inputs
        race_week = w.start <= i.race_date <= w.end
        tri = i.sport == "tri"
        long_day: Dict[str, int] = {}
        if "bike" in self.sports:
            if brick and i.brick_day is not None:
                long_day["bike"] = i.brick_day
            elif i.long_ride_day is not None:
                long_day["bike"] = i.long_ride_day
        if "run" in self.sports and i.long_run_day != 6:
            long_day["run"] = i.long_run_day
        if "swim" in self.sports and i.long_swim_day != 6:
            long_day["swim"] = i.long_swim_day
        if not tri:   # the race's own sport: its day comes as the pin only, so the last attempt (no pin) searches
            long_day.pop(i.sport, None)   # every day (its long session takes another day before the plan fails)
        elif not pin:   # a triathlon's last attempt: every long day searched, long_ride_day, brick_day,
            long_day.clear()   # long_run_day and long_swim_day included (before a long session drops)
        allowed = {s: self._allowed(s, w) for s in self.sports}
        cal_long = self.calendar_takes(w)[1]   # D-cal: a long calendar session is the sport's long session
        longs = tuple(s for s in self.sports if not race_week and allowed[s] and s not in self.no_long
                      and s not in drop and s not in cal_long)
        for s, d in pin.items():
            if s not in long_day and d in allowed.get(s, ()):
                long_day[s] = d
        long_day = {s: d for s, d in long_day.items() if s in longs}
        fixed: List[plan_tri.FixedSession] = list(prev_hard)
        two = dt.timedelta(days=2)   # the days around the week: D5 reads the next one, max_hard_run both
        for f in self.snap.fixed:
            if not f.own and w.start - two <= f.date <= w.end + two:
                sport = f.sport if f.sport in plan_tri.TRI_SPORTS else "other"
                fixed.append(plan_tri.FixedSession(f.date, sport, f.hard or f.long))
        nxt = self._next_long_guard(w) if guard else None
        if nxt is not None:
            fixed.append(nxt)
        if w.start - two <= i.race_date <= w.end + two:
            race_sport = "bike" if i.sport == "tri" else i.sport
            fixed.append(plan_tri.FixedSession(i.race_date, race_sport, True, brick=i.sport == "tri"))
        for b in self.b_races:   # 1.2: a B race as the A race is (a triathlon one as a brick)
            if w.start - two <= b.date <= w.end + two:
                b_tri = b.kind not in plan_sports.SPORTS
                fixed.append(plan_tri.FixedSession(b.date, "bike" if b_tri else b.kind, True, brick=b_tri))
        return plan_tri.WeekSpec(
            week_start=w.start, sports=self.sports, quality={s: n for s, n in q.items() if n and allowed[s]},
            long_sports=longs, long_day=long_day, brick=brick and "bike" in longs and "run" in longs,
            rest_days=tuple(i.rest_days), allowed_days={s: allowed[s] for s in self.sports}, fixed=tuple(fixed),
            long_pair=long_pair_allowed(i), first=None if tri else i.sport,
            run_ride_pair=tri and run_first_given(i, brick) and long_day.get("run") == i.long_run_day
            and long_day.get("bike") == i.long_run_day + 1,
            max_hard_run=int(MULTI_RULES["max_hard_days_in_a_row"]) if hard_run is None else hard_run)

    def _asked_long_days(self, brick: bool) -> Dict[str, int]:
        """The long days the athlete set that the layout's last attempt may move: in a triathlon long_ride_day (or
        brick_day in a brick week), long_run_day and long_swim_day when given (not Sunday); in another plan of
        several sports the race sport's own day (_preferred_long_day)."""
        i = self.inputs
        if i.sport != "tri":
            return {i.sport: self._preferred_long_day(i.sport)}
        out: Dict[str, int] = {}
        ride = i.brick_day if brick and i.brick_day is not None else i.long_ride_day
        if ride is not None and "bike" in self.sports:
            out["bike"] = ride
        if i.long_run_day != 6 and "run" in self.sports:
            out["run"] = i.long_run_day
        if i.long_swim_day != 6 and "swim" in self.sports:
            out["swim"] = i.long_swim_day
        return out

    def _pin_options(self, pin: Dict[str, int], dropped: Tuple[str, ...]) -> List[Dict[str, int]]:
        """An attempt's long-day pins as _search tries them: `pin`; in a fitness plan of runs and rides whose
        athlete gave no long_ride_day (owner's decision 6), first `pin` with the long ride on its default day,
        Saturday, where it may sit the day before Sunday's long run (long_pair_allowed). The same quality
        counts and long sessions are tried with and without it, so Saturday never costs a session."""
        i = self.inputs
        if i.goal == "race" or not long_pair_allowed(i) or i.long_ride_day is not None or "bike" in pin \
                or "bike" in dropped:
            return [pin]
        return [{**pin, "bike": DEFAULT_LONG_RIDE_DAY}, pin]

    def _next_long_guard(self, w: pe.Week) -> Optional[plan_tri.FixedSession]:
        """Another plan of several sports whose race sport keeps its long session on Monday: next Monday's long
        session as a hard calendar session on day 7, so no hard session of this week (a supporting long ride on
        Sunday, or this week's own long session moved there) takes the day before it and leaves next week's long
        session no day. None in a triathlon, when the race sport's day is not Monday or next week has no long
        session there (no next week, the race week, the sport's B week, Monday not open to it)."""
        i = self.inputs
        if i.sport == "tri" or self._preferred_long_day(i.sport) != 0:
            return None
        nxt = self.grid.get(w.start + dt.timedelta(days=7))
        if nxt is None or nxt.start <= i.race_date <= nxt.end or self.week_of(i.sport, nxt).kind == "b_race" \
                or 0 not in self._allowed(i.sport, nxt):
            return None
        return plan_tri.FixedSession(nxt.start, i.sport, True)

    def _search(self, w: pe.Week, brick: bool, prev_hard: Tuple[plan_tri.FixedSession, ...]
                ) -> Tuple[plan_tri.WeekLayout, Dict[str, int]]:
        """The week's layout. A triathlon: first with the long ride on its preferred day (Saturday, unless
        long_ride_day or brick_day sets one), then with every long day searched. Each tries the quality counts
        from the most sessions down: the defaults' counts step down, the fewest sessions fewer first and, among
        as few, in the MULTI_RULES ladder's order (swim, run, bike); a quality count the athlete gave never
        changes. In a week with calendar sessions, then without one long session (the ladder's order), then
        without any.

        Another plan of several sports (a run race with rides): the race's own sport comes first. Its long
        session on its preferred day (the long run Sunday or long_run_day, the long ride Saturday or
        long_ride_day, the long swim Sunday or long_swim_day) and its quality sessions are kept while the
        supporting sports yield: their defaulted quality sessions step down, then their long sessions drop
        (warning long_dropped); only then the race's own sport steps down (last in the ladder) and its long
        session takes any day. Rules v5 (the owner's decision): before the race's own sport steps down to no
        quality session at all, a supporting sport's count the athlete gave steps down too (as few sessions as
        fit, a supporting long session yielding first), so the race's own sport keeps one quality session a
        week; given_reduced books those weeks. A count given for the race's own sport still never changes;
        1.2.3: when it is given, the supporting sports' given counts yield as well, after every attempt that
        keeps them (the plan failed there: neither count could step down).

        Nothing fits: PlanError no_week_layout and the reason."""
        i = self.inputs
        defaulted = _defaulted(i)
        base = self._counts(w, brick)
        self._asked, self._brick_stood = dict(base), False
        tri = i.sport == "tri"
        plain = [s for s in MULTI_RULES["ladder"] if tri or s != i.sport]
        order = self.turn_order(plain, w) + ([] if tri else [i.sport])
        brick_run = brick and bool(defaulted.get("run"))   # a brick week whose run count is the default
        # an anchored rebuild's current week, open only after today: what is left of it holds what fits (every
        # count may step down there and every long session drop: the week's first days are already past)
        partial = w.start <= self.opens_after
        # a week with blocked dates: their days hold no slot (_allowed), so every count may step down there and
        # every long session drop, as in a rebuild's current week (warnings quality_reduced and long_dropped
        # name the blocked dates)
        blocked = not partial and any(d in i.blocked_dates for d in w.days())
        ladder = [s for s in order if (defaulted.get(s) or partial or blocked) and base.get(s, 0) > 0]
        race_at = ladder.index(i.sport) if not tri and i.sport in ladder else None
        # rules v5 (owner's decision, 1.2.2 review): the race's own sport keeps one quality session a week. A
        # supporting sport's count the athlete gave (bike_quality 2 beside a run race) never stepped down, so
        # the race's own defaulted count went to none in every week the two did not fit. Such a count now
        # yields (`yielding`: the given counts of the supporting sports, last in the ladder) before the race's
        # own sport loses its last quality session; given_reduced books it and quality_reduced says it
        # 1.2.3: a count given for the race's own sport as well (quality_per_week 1 with bike_quality 2: the
        # race's own sport is not in the ladder) left the week nothing to step down, and a week the counts did
        # not fit failed the plan (no_week_layout). The supporting sports' given counts yield there too, after
        # every attempt that keeps them; the race's own given count never changes
        own_given = race_at is None and not tri and i.goal == "race" and not partial and not blocked
        yielding = [s for s in plain if s in self.sports and s not in ladder and base.get(s, 0) > 0] \
            if race_at is not None or own_given else []
        ladder = ladder + yielding
        n_own = len(ladder) - len(yielding)

        def cut_key(c: Tuple[int, ...]) -> Tuple[int, ...]:
            race_cut = c[race_at] if race_at is not None else 0
            given_cut = sum(n for s, n in zip(ladder, c) if not defaulted.get(s))   # a partial or blocked week
            return (given_cut, race_cut, sum(c), *(-x for x in c))

        every_cut = sorted(itertools.product(*[range(base[s] + 1) for s in ladder]), key=cut_key)
        cuts = [c for c in every_cut if not any(c[n_own:])]
        yield_cuts = [c for c in every_cut if any(c[n_own:])]   # a supporting sport's given count steps down
        pins: List[Dict[str, int]] = []
        if tri:
            if "bike" in self.sports:
                pins.append({"bike": DEFAULT_LONG_RIDE_DAY})
        else:
            pins.append({i.sport: self._preferred_long_day(i.sport)})
        reason = ""
        drops: List[Tuple[str, ...]] = [()]
        shaped = {s for s in self.sports if self.week_of(s, w).kind == "b_race"
                  or any(w.start <= d <= w.end for d in self.window_days.get(s, ()))}
        if shaped or partial or blocked:   # 1.2: a B week: without the long sessions of the sports the B race
            # shapes first, then any, two, all (a rebuild's current week, a blocked one: in the ladder's order)
            longs = sorted((s for s in MULTI_RULES["ladder"] if s in self.sports),
                           key=lambda s: (s not in shaped, MULTI_RULES["ladder"].index(s)))
            drops += [(s,) for s in longs] + [c for c in itertools.combinations(longs, 2)
                                              if len(longs) > 2] + [tuple(longs)]
        elif any(not f.own and w.start <= f.date <= w.end for f in self.snap.fixed):
            longs = [s for s in MULTI_RULES["ladder"] if s in self.sports]
            # two of three before all (D-hard: hard calendar days on Monday, Wednesday and Friday leave a 70.3's
            # week one day for a long session, Sunday's long ride, and dropping one at a time went to none)
            drops += [(s,) for s in longs] + [c for c in itertools.combinations(longs, 2)
                                              if len(longs) > 2] + [tuple(longs)]
        tight: Set[Tuple[str, ...]] = set()
        most = int(MULTI_RULES["max_hard_days_in_a_row"])
        limits = (0,) if w.start in self.free_weeks else (most, most + 1, 0)
        if tri and not any(base.get(s, 0) and not defaulted.get(s) for s in self.sports):
            # a triathlon week that fits with no long day (few days, a brick): one long session drops, in the
            # ladder's order (swim, run, bike), then all, before the plan fails (warning long_dropped); never for
            # a quality count the athlete gave (that fails plainly)
            longs = [s for s in MULTI_RULES["ladder"] if s in self.sports]
            tight = {d for d in [(s,) for s in longs] + [tuple(longs)] if d not in drops}
            drops += [d for d in [(s,) for s in longs] + [tuple(longs)] if d in tight]
        support = [s for s in MULTI_RULES["ladder"] if s in self.sports and s != i.sport]
        yields: List[Tuple[str, ...]] = [()] + [(s,) for s in support] + ([tuple(support)] if len(support) > 1
                                                                            else [])
        # (drop, pin, cut, the supporting sports' long sessions the attempt drops beyond `drops`, guard)
        attempts: List[Tuple[Tuple[str, ...], Dict[str, int], Tuple[int, ...], Tuple[str, ...], bool]] = []
        # a race sport's long session on Monday: every attempt first keeps this week's Sunday clear of hard
        # sessions for next Monday's (_next_long_guard), else a supporting long ride there, or this week's long
        # session moved there, would leave next week's no day (and so on, week after week)
        for guard in ([True, False] if self._next_long_guard(w) is not None else [False]):
            for drop in drops:
                if tri:
                    attempts += [(drop, pin, cut, (), guard) for pin in pins + [{}] for cut in cuts]
                    continue
                # the race's own sport: its long session on its day first (as its own planner keeps it), then on
                # any day; at each, its quality sessions as many as fit only after the supporting sports have
                # yielded their quality sessions and then their long sessions
                for pin in pins + [{}]:
                    stages = [cuts] if race_at is None else [[c for c in cuts if c[race_at] == n]
                                                             for n in range(base[i.sport] + 1)]
                    if yield_cuts and race_at is not None:
                        # before the race's own sport has none left: the given counts step down while the race's
                        # own sport keeps one or more, the fewest sessions first (cut_key; each cut a stage of
                        # its own, so a supporting long session yields before the given count loses one more)
                        stages[-1:-1] = [[c] for c in yield_cuts if c[race_at] < base[i.sport]]
                    elif yield_cuts:   # the race's own count given: the given supporting counts step down last
                        stages += [[c] for c in yield_cuts]
                    for among in stages:
                        for gone in yields:
                            both = tuple(s for s in MULTI_RULES["ladder"] if s in drop or s in gone)
                            extra = tuple(s for s in gone if s not in drop)
                            attempts += [(both, option, cut, extra, guard) for cut in among
                                         for option in self._pin_options(pin, both)]
        # D-hard (owner's Claude-app test): every attempt keeps a third hard day in a row out first; only when
        # none fits, the attempts again with one day more in a row, then without the limit (warning
        # hard_days_relaxed names the days), never no_week_layout for it. A free week (lay_out_weeks) is laid out
        # without it, as before D-hard
        seen: Set[Tuple[Tuple[str, ...], Tuple[Tuple[str, int], ...], Tuple[int, ...], bool, int]] = set()
        for hard_run, drop, pin, cut, extra, guard in [(h, *a) for h in limits for a in attempts]:
            mark = (drop, tuple(sorted(pin.items())), cut, guard, hard_run)
            if mark in seen:
                continue
            seen.add(mark)
            q = dict(base)
            for sport, n in zip(ladder, cut):
                q[sport] -= n
            spec = self._spec(w, q, brick, prev_hard, pin, drop, guard, hard_run)
            res = plan_tri.week_layout_candidates(spec)
            if res.layout is None and "swim" in (spec.long_sports or ()) and (spec.quality.get("bike")
                                                                              or spec.quality.get("run")):
                # before a session steps down or drops: the long swim on a land quality session's day
                shared = plan_tri.week_layout_candidates(dataclasses.replace(spec, swim_share=True))
                res = shared if shared.layout is not None else res
            if res.layout is not None:
                if hard_run != most:
                    self._note_hard_runs(w, spec, res.layout)
                kept = {s for s, n in zip(ladder, cut) if not n}
                for sport, n in zip(ladder, cut):
                    if n and base.get(sport, 0) > 0:
                        self.reduced_by.setdefault(sport, {})[w.start.isoformat()] = (int(base[sport]), int(n))
                    if n and sport in yielding:
                        self.given_reduced.setdefault(sport, []).append(w.start.isoformat())
                        continue
                    took = {t for t in kept if sport in plain and t in plain and plain.index(t) < plain.index(sport)
                            and order.index(t) > order.index(sport)} if n else set()
                    if took:   # the ladder would have stepped those down first: they had no quality last week
                        self.turns.setdefault(sport, []).append(w.start.isoformat())
                        self.turn_to.setdefault(sport, set()).update(took)
                    if n and sport == "run" and brick_run and not partial and res.layout.brick_day is not None:
                        self.brick_weeks.append(w.start.isoformat())   # said in the answer (brick_run_quality)
                        self._brick_stood = True
                    elif n and not partial and not blocked and w.start in self.technique_weeks.get(sport, ()):
                        pass   # V1-3: the technique swim needs no slot and is placed anyway: nothing fewer
                    elif n:
                        (self.partial_reduced if partial else self.blocked_reduced if blocked
                         else self.reduced).setdefault(sport, []).append(w.start.isoformat())
                for sport in drop:
                    book = (self.partial_long_dropped if partial else self.support_long_dropped
                            if sport in extra else self.blocked_long_dropped if blocked
                            else self.tight_long_dropped if drop in tight
                            else self.b_long_dropped if shaped else self.long_dropped)
                    book.setdefault(sport, []).append(w.start.isoformat())
                if blocked:   # fuzz cluster A: a sport every day of which is blocked in the week has no slot
                    self._note_blocked_out(w, q, drop)   # in the spec at all, so no cut or drop said it
                if partial:   # V2-F1: the same for a sport with no day left after today in a rebuild's week
                    self._note_partial_out(w, q, drop)
                return res.layout, q
            reason = reason or str(res.reason)
        raise pe.PlanError(f"{reason} (week {w.number}, starting {w.start.isoformat()})")

    def _note_hard_runs(self, w: pe.Week, spec: plan_tri.WeekSpec, layout: plan_tri.WeekLayout) -> None:
        """Book in hard_relaxed the days of each run of more than max_hard_days_in_a_row hard days the week's
        layout (found without that limit) makes, the calendar's and the days around the week counted."""
        limit = int(MULTI_RULES["max_hard_days_in_a_row"])
        mine = {d for d, _slot, _kind in layout.sessions()}
        hard = mine | {(f.date - w.start).days for f in spec.fixed if f.hard or f.brick}
        for first, last in plan_tri.hard_runs(hard, mine, limit):
            self.hard_relaxed.append(tuple(w.start + dt.timedelta(days=d) for d in range(first, last + 1)))

    def _note_blocked_out(self, w: pe.Week, q: Mapping[str, int], drop: Tuple[str, ...]) -> None:
        """Book in blocked_out_reduced and blocked_out_long a sport whose days of week w are all blocked dates (no
        slot day left: _allowed), whose quality count q or long session (not the race week, not dropped by the
        attempt) the spec then left out without a cut or drop. Without this a holiday week planned no session of
        the sport and no warning named it (quality_said failed: no commit token)."""
        race_week = w.start <= self.inputs.race_date <= w.end
        stamp = w.start.isoformat()
        for s in self.sports:
            if self._allowed(s, w):
                continue
            if q.get(s, 0):
                self.blocked_out_reduced.setdefault(s, []).append(stamp)
            if not race_week and s not in self.no_long and s not in drop:
                self.blocked_out_long.setdefault(s, []).append(stamp)

    def _note_partial_out(self, w: pe.Week, q: Mapping[str, int], drop: Tuple[str, ...]) -> None:
        """Book in partial_out_long a sport with no day of its own left after today in a rebuild's current week
        (_allowed is empty: its days are up to today), so the spec had no long slot for it and no drop said so
        (verifier of final7, V2-F1: a rebuild on a Thursday of a plan whose swim days are Wednesday and Thursday
        planned no long swim that week and no warning said why; long_said failed and the preview had no commit
        token). build_combined says it (long_dropped, "this week ...") unless a long session up to today, kept
        from the stored plan, already stands in the week."""
        race_week = w.start <= self.inputs.race_date <= w.end
        for s in self.sports:
            if self._allowed(s, w):
                continue
            # 1.2.2 review: the same for its quality sessions (a rebuild on the Saturday of a week whose run days
            # are Tuesday and Saturday planned no quality run and no warning said why: quality_said failed)
            if q.get(s, 0):
                self.partial_out_reduced.setdefault(s, []).append(w.start.isoformat())
            if not race_week and s not in self.no_long and s not in drop:
                self.partial_out_long.setdefault(s, []).append(w.start.isoformat())

    def turn_order(self, ladder: Sequence[str], w: pe.Week) -> List[str]:
        """The ladder's sports in the order they step down in week w (1.2.0 owner decision, brick-week quality).
        In a normal week a sport that had no hard quality session in the previous normal week (last_quality 0:
        its quality stepped down there, or it was strides or a technique swim only) steps down after the others,
        unless its own quality this week is no hard session either (soft_quality). So when a week holds one
        defaulted sport's quality session but not another's, the two take turns week by week instead of the
        ladder's first sport losing it in every such week: with the default days a triathlon's build weeks hold a
        quality run or a quality swim beside the long sessions, the quality ride and the brick, not both, and the
        quality swim was gone for the whole plan. Only the MULTI_RULES "turns" sports (swim, run) trade places;
        ties keep the ladder's order (swim, run, bike), and so does a deload, taper or race week (its quality swim
        is a short or technique one) on the layout's grid or on the own grid (week_of) of the run or the swim: a
        one-sport B race moves that sport's deload, and a week the layout's grid has as normal but the run's own
        grid as a deload gave the run's quality session to the swim's turn."""
        out = list(ladder)
        if w.kind != "normal" or any(self.week_of(s, w).kind != "normal" for s in MULTI_RULES["turns"]
                                     if s in self.sports):
            return out
        slots = [k for k, s in enumerate(out) if s in MULTI_RULES["turns"]]
        turned = sorted((out[k] for k in slots), key=lambda s: self.last_quality.get(s, 1) == 0
                        and w.start not in self.soft_quality.get(s, ()))
        for k, s in zip(slots, turned):
            out[k] = s
        return out

    def _preferred_long_day(self, sport: str) -> int:
        """The weekday `sport`'s long session tries first: long_run_day (when it is not a run day, the nearest
        run day, as the run planner alone takes it: pe.long_run_weekday), long_ride_day (else Saturday) or
        long_swim_day."""
        i = self.inputs
        if sport == "run":
            return pe.long_run_weekday(i)
        if sport == "bike":
            return i.long_ride_day if i.long_ride_day is not None else DEFAULT_LONG_RIDE_DAY
        return i.long_swim_day

    def _hard_on(self, layout: plan_tri.WeekLayout, weekday: int, day: dt.date) -> List[plan_tri.FixedSession]:
        out: List[plan_tri.FixedSession] = []
        if layout.brick_day == weekday:
            out.append(plan_tri.FixedSession(day, "bike", True, brick=True))
            return out
        for d, slot, _kind in layout.sessions():
            if d == weekday:
                out.append(plan_tri.FixedSession(day, "run" if slot == "brick" else slot, True))
        return out

    # the planners' hooks -----------------------------------------------------------------------------------
    def _used(self, day: dt.date, sport: str) -> int:
        taken = self.taken.get(day, {})
        pending = {s for s in self.reserved.get(day, set()) if s not in self.done and s != sport}
        return self.cal.get(day, 0) + sum(taken.values()) + len(pending)

    @contextlib.contextmanager
    def without_calendar(self) -> Iterator[None]:
        """The day book with no calendar session counted on any day (the B races still are), for the run
        planner's dry runs of a week (plan_engine._capacity, _clean_week: what the week would place without its
        calendar items, rule 2's credit). 1.2.0 live test A3: the dry runs cleared the run planner's own fixed
        sessions but still read this day book, laid out with the calendar, so a calendar week's capacity was what
        it placed, its shortfall was no credit, and the run targets of a 10K with swims grew from it for the
        whole plan, well under the same plan's runs alone."""
        saved = self.cal
        self.cal = dict(self.b_cal)
        try:
            yield
        finally:
            self.cal = saved

    def _free_layout(self, w: pe.Week, brick: bool, prev_hard: Tuple[plan_tri.FixedSession, ...]
                     ) -> Optional[plan_tri.WeekLayout]:
        """Week w's layout with no blocked dates, searched as the week is (the same state: the weeks before it,
        their turns and holds) on a copy whose books the search may write (reduced, given_reduced, ...): this
        layout plans nothing and says nothing. None when no layout fits."""
        clone = copy.copy(self)
        for name, value in vars(self).items():
            if isinstance(value, (dict, list, set)) and name not in ("sport_weeks", "grid", "free_layouts"):
                setattr(clone, name, copy.deepcopy(value))
        clone.inputs = dataclasses.replace(self.inputs, blocked_dates=())
        try:
            return clone._search(w, brick, prev_hard)[0]
        except pe.PlanError:
            return None

    @contextlib.contextmanager
    def without_blocked(self, w: pe.Week) -> Iterator[None]:
        """Week w's layout as if nothing were blocked (free_layouts), for the run planner's dry week of
        blocked_run_dropped (plan_engine.fill_week): 1.2.3 review (E4), the dry week kept the layout laid out
        around the blocked dates, so the warning named the blocked date itself (it held an easy run in that dry
        week) and missed the easy run the moved session took. Its day book (taken) is the free layout's too, see
        _book_free_layout. Outside it, the layout the week is planned on."""
        saved, free = self.layouts.get(w.start), self.free_layouts.get(w.start)
        reserved = {d: self.reserved.pop(d) for d in w.days() if d in self.reserved}
        taken = {d: dict(self.taken[d]) for d in w.days() if d in self.taken}
        if free is not None and saved is not None and free.sessions() != saved.sessions():
            self._book_free_layout(w, saved, free)
        if free is not None:
            self.layouts[w.start] = free
            for wd, slot, _kind in free.sessions():
                self.reserved.setdefault(w.start + dt.timedelta(days=wd), set()).add("run" if slot == "brick" else slot)
        try:
            yield
        finally:
            for d in w.days():
                self.reserved.pop(d, None)
            self.reserved.update(reserved)
            for d in w.days():
                self.taken.pop(d, None)
            self.taken.update(taken)
            if saved is not None:
                self.layouts[w.start] = saved

    def _book_free_layout(self, w: pe.Week, used: plan_tri.WeekLayout, free: plan_tri.WeekLayout) -> None:
        """Week w's day book (taken) moved from the layout the week is planned on (`used`) to the free one, for
        without_blocked, which restores it: one session off each day of a `used` slot of a sport already placed
        (a brick counts as the run, as in reserved) and one on each day of a `free` slot. 1.2.3 review: the book
        kept the swims and rides placed on `used`, so the dry week's runs avoided their days, not the free
        layout's, and the warning named runs the week without blocked dates does not have (an olympic triathlon
        blocked on a Friday named two 10.1 km runs, one on a day with no run). Clearing the week's book instead
        loses the sessions the free layout keeps where they are (a blocked rest day named a run that stays)."""
        for wd, slot, _kind in used.sessions():
            sport = "run" if slot == "brick" else slot
            book = self.taken.get(w.start + dt.timedelta(days=wd), {})
            if sport in self.done and book.get(sport, 0) > 0:
                book[sport] -= 1
        for wd, slot, _kind in free.sessions():
            sport = "run" if slot == "brick" else slot
            if sport in self.done:
                book = self.taken.setdefault(w.start + dt.timedelta(days=wd), {})
                book[sport] = book.get(sport, 0) + 1

    def easy_ok(self, sport: str, day: dt.date) -> bool:
        """A day still free for a session of `sport` (an easy one, or its own layout slot). On a run_keep day an
        easy swim or ride (placed before the runs) takes no more than the one slot the run leaves."""
        if self.taken.get(day, {}).get(sport, 0) or self._used(day, sport) >= 2:
            return False
        if sport == "run" or day not in self.run_keep or sport in self.reserved.get(day, set()):
            return True
        return self._used(day, sport) < 1

    def takes_run_day(self, sport: str, day: dt.date) -> bool:
        """Whether an easy session of `sport` on `day` (placed before the runs) leaves the runs no room there for an
        easy run: a run day of the plan that holds no run session yet (laid out or placed) and would then hold two
        sessions. Re-review of the owner's second live test (N2): the easy ride a triathlon's long ride gave way
        to took a Wednesday that held the quality swim, beside a Sunday that held the long run only, and the run
        lost its Wednesday easy run every normal week (its easy runs stopped at the easy cap)."""
        if sport == "run" or "run" not in self.sports or "run" in self.done:
            return False
        start = pe.monday(day)
        if (day - start).days not in self._allowed_days("run", start):
            return False
        if "run" in self.reserved.get(day, set()) or self.taken.get(day, {}).get("run", 0):
            return False
        return self._used(day, sport) + 1 >= 2

    def _allowed_days(self, sport: str, start: dt.date) -> Tuple[int, ...]:
        i = self.inputs
        days = set(i.run_days if sport == "run" else i.bike_days or i.run_days if sport == "bike" else i.swim_days)
        days -= set(i.rest_days)
        return tuple(sorted(d for d in days if self.opens_after < start + dt.timedelta(days=d) < i.race_date))

    def keep_run_days(self, weeks: Sequence[pe.Week], peak_m: float, easy_cap_m: float,
                      rules: Mapping[str, Any]) -> None:
        """run_keep: in each week, as many run days as the run's easy runs need beside its long run and quality
        sessions (the long share; each easy run at most the run planner's easy cap; the target taken at the run's
        peak ceiling x the week's factor: deload, taper, race week). The days kept are those the other sports
        want least (calendar and layout sessions there, plus the other planned sports allowed there; ties: the
        later day); not a run layout day or the brick day."""
        factor = {"normal": 1.0, "deload": float(rules["deload_factor"]), "taper": float(rules["taper_factor"]),
                  "race": float(rules["race_week_factor"])}
        if easy_cap_m <= 0:
            return
        for w in weeks:
            layout = self.layouts.get(w.start)
            if layout is None or (w.kind not in factor and w.kind != "b_race"):
                continue
            if w.kind == "b_race":   # the runs' B week: its days' window factors, as the run planner's target
                fs = [next((f for bw in self.windows.get("run", ()) for f in [bw.factor(d, rules)] if f is not None),
                           None) for d in w.days()]
                fac = sum(1.0 if f is None else f for f in fs) / 7.0
            else:
                fac = factor[w.kind]
            est = peak_m * fac
            if "run" in layout.long_days:
                est -= est * float(self.inputs.long_share)
            est -= easy_cap_m * len(layout.quality_days.get("run", ()))
            need = max(0, math.ceil(est / easy_cap_m - 1e-9))
            scored = []
            for wd in self._allowed_days("run", w.start):
                day = w.start + dt.timedelta(days=wd)
                here = self.reserved.get(day, set())
                if "run" in here or layout.brick_day == wd or self._used(day, "run") >= 2:
                    continue
                others = sum(1 for s in self.sports if s != "run" and s not in here
                             and wd in self._allowed_days(s, w.start))
                scored.append((self._used(day, "run") + others, -wd, day))
            self.run_keep |= {day for _score, _wd, day in sorted(scored)[:need]}

    def ceiling_cap(self, sport: str) -> Optional[float]:
        return self.ceilings.get(sport)

    def set_ramp(self, weeks: Sequence[pe.Week]) -> None:
        """1.2.0 live test B4: a triathlon's weekly ceilings ramp from each sport's start to its peak (the
        preset's split) over the normal weeks up to the first normal week of the peak phase (else the last
        normal week): the k-th of those K weeks may reach start + (peak - start) x k / K. The whole grid counts,
        a rebuild's past weeks included, so a rebuild ramps as the plan first built did."""
        normal = sorted({w.start: w for w in weeks if w.kind == "normal"}.values(), key=lambda w: w.start)
        if not normal:
            return
        k = next((n + 1 for n, w in enumerate(normal) if w.phase == "peak"), len(normal))
        self.ramp_at = {w.start: min(1.0, (n + 1) / k) for n, w in enumerate(normal)}

    def week_ceiling(self, sport: str, w: pe.Week, start: float, ceiling: float) -> float:
        """Normal week w's own ceiling of `sport` on the ramp (set_ramp); the plan's ceiling without one."""
        del sport   # one ramp for every sport, each from its own start to its own peak
        f = self.ramp_at.get(w.start)
        if f is None or ceiling <= start:
            return ceiling
        return start + (ceiling - start) * f

    def long_cap(self, sport: str) -> Optional[float]:
        return self.long_caps.get(sport)

    def _days(self, w: pe.Week, sport: str) -> Tuple[Optional[dt.date], List[dt.date]]:
        layout = self.layouts.get(w.start)
        if layout is None:
            return None, []
        long_wd = layout.long_days.get(sport)
        long_day = w.start + dt.timedelta(days=long_wd) if long_wd is not None else None
        q = [w.start + dt.timedelta(days=d) for d in layout.quality_days.get(sport, ())]
        return long_day, q

    def place(self, sport: str, w: pe.Week, ctx: pe.Context) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
        """The run planner's place_week in a multisport plan: the layout's long-run day and quality days."""
        long_day, q_days = self._days(w, "run")
        gap = int(ctx.rules["last_quality_days_before_race"])
        if long_day is not None and not (w.long_target > 0 and ctx.runnable(long_day)):
            if w.long_target > 0:
                ctx.warnings.append({"id": "long_dropped", "dates": [w.start.isoformat(), w.end.isoformat()],
                                     "detail": pe._FALLBACK_TEXT["long_dropped"]})
            long_day = None
        hard_q = [x for x in w.quality if pe.hard_quality(x)]
        days = [d for d in q_days if ctx.runnable(d) and (ctx.inputs.race_date - d).days >= gap]
        placed: List[Tuple[str, dt.date]] = list(zip(hard_q, days))
        lost = [d for d in q_days if d not in days][:max(0, len(hard_q) - len(placed))]
        if lost:   # release review F1: a layout day the run cannot take is said, not a week without quality
            ctx.warnings.append(_lost_quality_warning(w, "run", lost, ctx.inputs.race_date, gap))
        used = {d for _q, d in placed} | ({long_day} if long_day else set())
        for x in [x for x in w.quality if x == "strides"][:1]:
            spot = next((d for d in w.days() if ctx.runnable(d) and d not in used
                         and ctx.window_factor(d) is None), None)   # not in a B window (rule 7)
            if spot is not None:
                placed.append((x, spot))
        return long_day, placed

    def place_bike(self, bp: BikePlan, w: pe.Week, quality: Sequence[str], want_long: bool
                   ) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
        long_day, q_days = self._days(w, "bike")
        gap = int(pb.RULES["last_quality_days_before_race"])
        if long_day is not None and not (want_long and bp.rideable(long_day)):
            if want_long:
                bp.ctx.warnings.append({"id": "long_dropped", "dates": [w.start.isoformat(), w.end.isoformat()],
                                        "detail": _FALLBACK_TEXT["long_dropped"]})
            long_day = None
        days = [d for d in q_days if bp.rideable(d) and (bp.inputs.race_date - d).days >= gap]
        lost = [d for d in q_days if d not in days][:max(0, len(quality) - len(days))]
        if lost:   # release review F1: as the run's (place)
            bp.ctx.warnings.append(_lost_quality_warning(w, "bike", lost, bp.inputs.race_date, gap))
        return long_day, list(zip(quality, days))

    def swim_days(self, w: pe.Week) -> Tuple[Optional[dt.date], List[dt.date]]:
        return self._days(w, "swim")

    def record(self, sport: str, sessions: Iterable[pe.Session]) -> None:
        """A planner is done: its sessions take their days."""
        self.done.add(sport)
        for s in sessions:
            if s.role in ("race", "b_race") or s.history:
                continue
            day = self.taken.setdefault(s.date, {})
            day[s.sport] = day.get(s.sport, 0) + 1


def _given_rides_text(layout: MultiLayout, days: Sequence[str]) -> str:
    """The clause quality_reduced and brick_run_quality add when a bike_quality the athlete gave (2, over the
    default) holds two quality rides in some of the weeks of `days`: each takes a hard day of its own, which the
    run's or the swim's quality session could have had. Re-review of the owner's second live test (N1): a 70.3
    with bike_quality 2 and a Wednesday brick had no run quality and no quality swim in its build and peak weeks,
    and nothing tied that to the count given."""
    i = layout.inputs
    n_rides = int(layout.quality.get("bike", 0))
    if "bike" not in i.quality_given or n_rides < 2:
        return ""
    starts = {pe.monday(dt.date.fromisoformat(d)) for d in days}
    n = sum(1 for s in starts if int(layout.week_quality.get(s, {}).get("bike", 0)) >= n_rides)
    if not n:
        return ""
    return (f"; {n} of them hold the {n_rides} quality rides bike_quality gives, each on a hard day of its own (the "
            f"what_if variant bike_quality_{n_rides - 1} plans one)")


def _turns_text(layout: MultiLayout, sport: str, days: Sequence[str]) -> str:
    """The clause quality_reduced and brick_run_quality add for the weeks of `days` in which `sport` stepped
    down for another sport's turn (MultiLayout.turn_order); empty when none did."""
    turns = [d for d in layout.turns.get(sport, ()) if d in set(days)]
    if not turns:
        return ""
    others = " and ".join(sorted(layout.turn_to.get(sport, ())))
    return (f"; in {len(turns)} of them the week held the {sport} or the {others} quality session, not both, and "
            f"gave it to the {others}, which had none the normal week before (they take turns)")


def _lost_quality_warning(w: pe.Week, sport: str, lost: Sequence[dt.date], race_date: dt.date, gap: int
                          ) -> Dict[str, Any]:
    """quality_dropped for the week layout's quality days of `sport` its planner cannot take (release review
    F1): a day under the last-quality gap before the race, or one no longer open to the sport (blocked, a rest
    day, the calendar's). Before, the session was left out with no word and quality_said failed."""
    what = {"run": "run quality session", "bike": "quality ride", "swim": "quality swim"}[sport]
    why = [f"{d.isoformat()} is under {gap} days before the race" if (race_date - d).days < gap
           else f"{d.isoformat()} is not open for it (blocked, a rest day or the calendar's)" for d in lost]
    return {"id": "quality_dropped", "dates": [w.start.isoformat()] + [d.isoformat() for d in lost],
            "detail": f"no {what} on the week layout's day for it: " + "; ".join(why)}


# --- the per-sport planners (one interface) -----------------------------------------------------------------------

class SportPlanner:
    """One sport of a multisport plan, driven through the same calls: plan(layout, fixed) places its weeks
    (targets by the generic chain, sessions for each week by its library and the layout's days), then weeks,
    sessions(), minutes(s) (the load cap's time), measure(s) (its unit: metres or seconds), invariants(),
    session_json(s) and basis()."""

    sport = ""

    def __init__(self, inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any]) -> None:
        self.inputs = inputs
        self.snap = snap
        self.rules = rules
        self.weeks: List[pe.Week] = []
        self.ctx: Optional[pe.Context] = None

    def plan(self, layout: MultiLayout, snap: pe.Snapshot, born: Optional[dt.date]) -> None:
        raise NotImplementedError

    def sessions(self) -> List[pe.Session]:
        return [s for w in self.weeks for s in w.sessions if s.sport == self.sport]

    def measure(self, s: pe.Session) -> float:
        return float(s.distance)

    def minutes(self, s: pe.Session) -> float:
        raise NotImplementedError

    def invariants(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def session_json(self, s: pe.Session) -> Dict[str, Any]:
        raise NotImplementedError

    def basis(self) -> Dict[str, Any]:
        raise NotImplementedError

    def week_block(self, w: pe.Week) -> Dict[str, Any]:
        """The week's "sports" entry: {unit, target, planned, long} in the sport's own unit."""
        raise NotImplementedError

    def easy_floor(self, s: Optional[pe.Session] = None) -> float:
        raise NotImplementedError

    def shorter(self, s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
        raise NotImplementedError

    def fewer_reps(self, s: pe.Session) -> Optional[pe.Session]:
        return None

    def easy_share_ok(self, sessions: Sequence[pe.Session]) -> bool:
        raise NotImplementedError

    def target(self, w: pe.Week) -> float:
        sw = w.volumes.get(self.sport)
        return float(sw.target) if sw is not None else 0.0

    def long_floor(self, w: pe.Week, s: pe.Session, built: float) -> float:
        a = self.rules["acwr"]
        low = float(a["min_keep_of_target"]) * built
        sw = w.volumes.get(self.sport)
        if w.kind == "normal" and sw is not None:
            low = max(low, float(sw.long_ref))
        return low


def _filtered(sport: str, inv: Iterable[Mapping[str, Any]], ctx: Optional[pe.Context] = None
              ) -> List[Dict[str, Any]]:
    """A planner's own invariants named "<sport>.<id>": SPORT_INVARIANTS, and its b_windows when it plans
    around a B race (1.2; a plan without B races keeps its list)."""
    ids = set(SPORT_INVARIANTS) | ({"b_windows"} if ctx is not None and ctx.windows else set())
    return [dict(x, id=f"{sport}.{x['id']}") for x in inv if x["id"] in ids]


class BikePlanner(SportPlanner):
    sport = "bike"
    bp: BikePlan

    def plan(self, layout: MultiLayout, snap: pe.Snapshot, born: Optional[dt.date]) -> None:
        self.bp, self.weeks = bike_weeks(self.inputs, snap, self.rules, born=born, layout=layout)
        self.ctx = self.bp.ctx

    def measure(self, s: pe.Session) -> float:
        return pb.ride_seconds(s)

    def minutes(self, s: pe.Session) -> float:
        return pb.ride_seconds(s) / 60.0

    def invariants(self) -> List[Dict[str, Any]]:
        return _filtered(self.sport, bike_invariants_built(self.bp, self.weeks), self.bp.ctx)

    def session_json(self, s: pe.Session) -> Dict[str, Any]:
        race_km = round(float(self.inputs.distance_m) / 1000.0, 1) if self.inputs.distance_m else None
        return pb.session_json(s, self.bp.targets, race_km)

    def basis(self) -> Dict[str, Any]:
        bp = self.bp
        return {"v0_s": bp.v0, "longest_s": bp.longest, "ceiling_s": bp.ceiling, "biggest_s": bp.biggest,
                "weeks": {w.start.isoformat(): {"base_s": sw(w).base} for w in self.weeks
                          if w.kind == "normal" and not w.history}}

    def week_block(self, w: pe.Week) -> Dict[str, Any]:
        longs = [pb.ride_seconds(s) for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
        return {"unit": "min", "target": pb.minutes(self.target(w)), "planned": pb.minutes(planned_s(w)),
                "long": pb.minutes(max(longs)) if longs else None}

    def easy_floor(self, s: Optional[pe.Session] = None) -> float:
        # an easy ride that stands for two 45-minute rides keeps their floor (BikePlan.easy_floors, final5 open 1)
        base = float(pb.RULES["easy_min_s"])
        return max(base, self.bp.easy_floors.get(s.key, base)) if s is not None else base

    def shorter(self, s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
        secs = pb.ride_seconds(s)
        new_s = pb.floor_s(max(floor, secs - by))
        if secs - new_s < float(pb.RULES["round_s"]):
            return None
        return pb.make_ride(s.key, s.date, s.role, new_s)

    def fewer_reps(self, s: pe.Session) -> Optional[pe.Session]:
        reps, rep_s, rest_s = pb.reps_of(s)
        if reps - 1 < int(pb.RULES["min_reps"][s.role]):
            return None
        return pb.make_ride(s.key, s.date, s.role, work=(reps - 1, rep_s, rest_s))

    def easy_share_ok(self, sessions: Sequence[pe.Session]) -> bool:
        return _hard_share_ok(sessions)


class SwimPlanner(SportPlanner):
    sport = "swim"
    parts: "plan_swim.SwimParts"

    def plan(self, layout: MultiLayout, snap: pe.Snapshot, born: Optional[dt.date]) -> None:
        self.parts = plan_swim.swim_weeks(self.inputs, snap, self.rules, born=born, layout=layout)
        # an anchored rebuild's weeks already over (history weeks, empty here: no history is passed) are not the
        # grid's; the swim invariants still see them (parts.weeks)
        self.weeks = [w for w in self.parts.weeks if not (w.history and w.end <= snap.today)]
        self.ctx = self.parts.ctx

    def minutes(self, s: pe.Session) -> float:
        return plan_swim.swim_seconds(s, self.parts.setup, self.parts.ctx.rules) / 60.0

    def invariants(self) -> List[Dict[str, Any]]:
        parts = self.parts
        plan_like = {"_check": {"weeks": parts.weeks, "ctx": parts.ctx,
                                "basis": lambda: plan_swim.basis_of(parts.ctx, parts.weeks, parts.start)}}
        return _filtered(self.sport, plan_swim.invariants_built(plan_like, self.rules), parts.ctx)

    def session_json(self, s: pe.Session) -> Dict[str, Any]:
        return plan_swim.session_json(s, self.parts.setup, self.parts.ctx.rules)

    def basis(self) -> Dict[str, Any]:
        b = plan_swim.basis_of(self.parts.ctx, self.parts.weeks, self.parts.start)
        b.pop("born", None)
        b.pop("sport", None)
        return b

    def week_block(self, w: pe.Week) -> Dict[str, Any]:
        swims = [s for s in w.sessions if s.sport == self.sport and s.counts]
        longs = [float(s.distance) for s in swims if s.role == "long"]
        return {"unit": "m", "target": int(round(self.target(w))),
                "planned": plan_swim.shown_m(swims),
                "long": int(round(max(longs))) if longs else None}

    def easy_floor(self, s: Optional[pe.Session] = None) -> float:
        return float(plan_swim.swim_rules(self.parts.ctx.rules)["floor_m"])

    def shorter(self, s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
        size = float(s.distance)
        new = plan_swim.build_session(s.date, s.role, max(floor, size - by), self.parts.ctx, key=s.key)
        if new is None or float(new.distance) >= size - 1.0:
            return None
        return new

    def easy_share_ok(self, sessions: Sequence[pe.Session]) -> bool:
        return plan_swim._hard_share_ok(sessions, self.parts.ctx.rules)

    def long_floor(self, w: pe.Week, s: pe.Session, built: float) -> float:
        # the swim planner's own floor (plan_swim._shorter: never under long_min_m, 1500 m) and rule 1 of the swims
        # (owner decision for 1.2.0): never under the week's other swims. Without them the combined cap cut a
        # reduced week's 1500 m long swim to 900 m beside 1200-1500 m easy and technique swims
        low = max(super().long_floor(w, s, built), float(plan_swim.swim_rules(self.rules)["long_min_m"]))
        return max([low] + [float(x.distance) for x in w.sessions if x.sport == self.sport and x.counts
                            and x is not s and x.role != "long"])


def _say_full_run_days(layout: MultiLayout, weeks: Sequence[pe.Week], ctx: pe.Context) -> None:
    """The easy-cap volume_capped of a week whose runs miss run days that already hold two sessions of the other
    sports (at most two a day) names them, in place. Owner's 1.2.3 rerun (B): a fitness plan of three sports ran
    3 times on its 5 run days in weeks 5-11, Thursday and Saturday each holding a ride and a swim, and the warning
    said only "easy runs stop at the easy cap (12.9 km)", as if the cap were the reason."""
    i = ctx.inputs
    by_week = {w.start.isoformat(): w for w in weeks}
    for x in ctx.warnings:
        w = by_week.get(str((x.get("dates") or [""])[0]))
        if x["id"] != "volume_capped" or w is None or not str(x["detail"]).startswith("easy runs stop at the easy cap"):
            continue
        days = [d for d in w.days() if d.weekday() in i.run_days and d.weekday() not in i.rest_days
                and (ctx.opens_after or ctx.snapshot.today) < d < i.race_date and d not in i.blocked_dates]
        ran = {s.date for s in w.sessions if s.sport == "run" and s.counts}
        full = [d for d in days if d not in ran and layout._used(d, "run") >= 2]
        if not full:
            continue
        held = " and ".join(d.isoformat() for d in full)
        x["detail"] = (f"{held} already hold{'s' if len(full) == 1 else ''} two sessions of the other sports (at "
                       f"most two a day), so the runs have {len(ran & set(days))} of the week's {len(days)} run days: "
                       f"{x['detail']}")


class RunPlanner(SportPlanner):
    sport = "run"
    run_ctx: pe.Context

    def plan(self, layout: MultiLayout, snap: pe.Snapshot, born: Optional[dt.date]) -> None:
        rules = _run_rules(self.rules)
        self.weeks, self.run_ctx = pe._build_core(self.inputs, snap, rules, born, None, layout=layout)
        self.ctx = self.run_ctx
        _say_full_run_days(layout, self.weeks, self.run_ctx)
        if layout.inputs.sport != "run":   # a triathlon's run leg, or runs beside another sport's race
            label = pe.leg_pace_label(self.inputs)
            self.run_ctx.paces.mp_label = label
            # 1.2.0 live test: the MP warnings name the sessions by their band, a standalone race's pace, not the
            # pace of the race the plan is for (a full's taper session read as the triathlon's marathon pace)
            for x in self.run_ctx.warnings:
                if x["id"] in ("mp_below_band", "mp_clamped"):
                    x["detail"] = str(x["detail"]).replace(
                        pe.race_pace_sessions(self.inputs), f"{label[0].upper()}{label[1:]} sessions"
                        + (" (not the triathlon's run pace)" if layout.inputs.sport == "tri" else ""))

    def sessions(self) -> List[pe.Session]:
        return [s for w in self.weeks for s in w.sessions if s.sport == "run"]

    def minutes(self, s: pe.Session) -> float:
        secs = pe.session_seconds(s, self.run_ctx.paces)
        if secs is None:
            speed = (self.run_ctx.load.run_mps if self.run_ctx.load is not None else None) or pe.FALLBACK_JOG_MPS
            return float(s.distance) / float(speed) / 60.0
        return float(secs) / 60.0

    def invariants(self) -> List[Dict[str, Any]]:
        plan_like = {"_check": {"weeks": self.weeks, "ctx": self.run_ctx}}
        return _filtered(self.sport, pe._invariant_problems(plan_like, self.run_ctx.rules), self.run_ctx)

    def session_json(self, s: pe.Session) -> Dict[str, Any]:
        return pe.session_json(s, self.run_ctx.paces)

    def basis(self) -> Dict[str, Any]:
        ceiling, biggest = pe.plan_ceiling(self.run_ctx)
        return {"km0_m": float(self.run_ctx.km0), "longest_m": float(self.run_ctx.longest),
                "ceiling_m": float(ceiling), "biggest_m": float(biggest),
                "weeks": {w.start.isoformat(): {"base_m": float(w.base)} for w in self.weeks if w.kind == "normal"}}

    def target(self, w: pe.Week) -> float:
        return float(w.target)

    def week_block(self, w: pe.Week) -> Dict[str, Any]:
        runs = [s for s in w.sessions if s.counts and s.sport == "run"]
        longs = [float(s.distance) for s in runs if s.role == "long"]
        return {"unit": "km", "target": pe.km(w.target), "planned": pe.shown_km(runs),
                "long": pe.km(max(longs)) if longs else None}

    def easy_floor(self, s: Optional[pe.Session] = None) -> float:
        return float(self.run_ctx.rules["easy_min_km"]) * 1000.0

    def shorter(self, s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
        size = float(s.distance)
        new_m = pe._floor_m(max(floor, size - by))
        if size - new_m < 100.0:
            return None
        return pe.make_session(s.key, s.date, s.role, new_m, self.run_ctx.paces, self.run_ctx.rules)

    def fewer_reps(self, s: pe.Session) -> Optional[pe.Session]:
        return pe._fewer_reps(s, self.run_ctx)

    def easy_share_ok(self, sessions: Sequence[pe.Session]) -> bool:
        return pe._easy_share_ok(sessions, self.run_ctx)

    def long_floor(self, w: pe.Week, s: pe.Session, built: float) -> float:
        # the run planner's own floor (pe._week_cuts): never under the distance's smallest long run
        # (acwr_long_floor_m: 8 km for a 5K, 12 km for a 10K, else 15 km), as the docs' "its sport's floors" say;
        # without it the combined cap cut a 10K's 6 km long run in a B race week to 3.6 km (run.long_cap)
        a = self.run_ctx.rules["acwr"]
        low = max(pe.acwr_long_floor_m(self.run_ctx), float(a["min_keep_of_target"]) * built)
        if w.kind == "normal":
            low = max(low, float(w.long_ref))
        return low


_SKELETON_KEYS = frozenset({"taper_weeks", "peak_weeks", "base_share_of_rest", "normal_weeks_before_deload",
                            "b_mini_taper_days", "b_recovery_days", "b_mini_factor", "b_recovery_factor"})


def _run_rules(rules: Mapping[str, Any]) -> Mapping[str, Any]:
    """The run planner's rules in a multisport plan: its distance's own numbers (long-run caps, quality mix, dose
    caps, peak ceiling) but the shared week grid (no distance's own taper or phase lengths), so every sport's
    planner has the same weeks."""
    by = rules.get("by_distance") or {}
    out = dict(rules)
    out["by_distance"] = {d: {k: v for k, v in own.items() if k not in _SKELETON_KEYS} for d, own in by.items()}
    out["rotate_one_quality"] = True   # 1.2.0 live test B4: one quality run a week rotates its kinds
    return out


def _brick_session(day: dt.date, minutes: int) -> pe.Session:
    """The run off the bike (session-key slot "brick"): an easy-to-steady run of `minutes` (its km follow the
    run planner's easy pace once known)."""
    return pe.Session(pe.session_key(day, "brick"), day, "easy", pe.Meters(0.0),
                      (pe.Step("interval", "time", float(minutes * 60), "easy"),), sport="run")


def _own_fixed(sessions: Iterable[pe.Session], minutes: Callable[[pe.Session], float]) -> List[pe.FixedSession]:
    return [pe.FixedSession(s.date, s.sport, s.hard_or_long, False, minutes(s), own=True) for s in sessions
            if s.role not in ("race", "b_race") and not s.history]


# --- the combined load cap (rule 12) ---------------------------------------------------------------------------

@dataclasses.dataclass
class _Cut:
    sport: str
    week: pe.Week
    session: pe.Session
    new: pe.Session


class MultiPlan:
    """A multisport plan as built: the planners, the shared week grid, the bricks and the combined load model."""

    def __init__(self, inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any],
                 planners: Dict[str, SportPlanner], layout: MultiLayout, preset_name: Optional[str]) -> None:
        self.inputs, self.snap, self.rules = inputs, snap, rules
        self.planners = planners
        self.layout = layout
        self.preset = preset_name
        self.bricks: List[pe.Session] = []
        self.warnings: List[Dict[str, Any]] = []
        self.missing: List[str] = []
        self.assumptions: List[Dict[str, Any]] = []
        self.model: Optional[pe.LoadModel] = None
        self.held: List[Tuple[dt.date, float]] = []
        self.cuts: List[Dict[str, Any]] = []
        self.race: Optional[pe.Session] = None
        # 1.2: the plan's B windows (every B race some planned sport plans around) and their sessions, one each
        self.windows: List[pe.BWindow] = []
        self.b_sessions: List[pe.Session] = []
        # 1.2 overrides (apply_overrides): applied and refused, and the brick runs a rest removed (the load cap
        # still counts them as built, as each planner's cap_ghosts)
        self.applied: List[Dict[str, Any]] = []
        self.refused: List[Dict[str, Any]] = []
        self.applied_overrides: List[pe.Override] = []
        self.brick_ghosts: List[pe.Session] = []
        # each sport's placed volume per week before the edits (apply_overrides; pe.volume_after_passes)
        self.before_edits: Dict[str, Dict[dt.date, float]] = {}
        # each day's long (or easy) run or ride before the edits, by (day, role)
        self.before_long: Dict[str, Dict[Tuple[dt.date, str], Any]] = {}
        self.grid: List[pe.Week] = []

    # loads -------------------------------------------------------------------------------------------------
    def planner_of(self, s: pe.Session) -> SportPlanner:
        return self.planners[s.sport]

    def minutes(self, s: pe.Session) -> float:
        if s.key.endswith("-brick"):
            return float(pb.ride_seconds(s)) / 60.0   # a timed step: its seconds, as a ride's
        return self.planner_of(s).minutes(s)

    def load(self, s: pe.Session) -> float:
        model = self.model
        if model is None or not s.counts or s.history:
            return 0.0
        rate = model.lpm.get(s.sport, model.lpm.get("all"))
        return self.minutes(s) * rate if rate is not None else 0.0

    def all_sessions(self) -> List[Tuple[str, pe.Week, pe.Session]]:
        out: List[Tuple[str, pe.Week, pe.Session]] = []
        for sport, p in self.planners.items():
            for w in p.weeks:
                for s in w.sessions:
                    if s.sport == sport and s.role not in ("race", "b_race"):
                        out.append((sport, w, s))
        return out

    def day_loads(self) -> Dict[dt.date, float]:
        model = self.model
        if model is None:
            return {}
        loads: Dict[dt.date, float] = dict(model.actual)
        for d, v in model.fixed.items():
            loads[d] = loads.get(d, 0.0) + v
        today = self.snap.today
        counted: List[pe.Session] = []
        for sport, _w, s in self.all_sessions():
            # a session a reduce-only override changed counts as it was built (the planner's cap_as), so such an
            # override never makes the cap cut another session
            ctx = self.planners[sport].ctx
            built = ctx.cap_as.get(s.key) if ctx is not None else None
            counted.append(dataclasses.replace(built, date=s.date) if built is not None else s)
        for p in self.planners.values():   # and one it removed too (the planner's cap_ghosts)
            if p.ctx is not None:
                counted += [g for _gw, g in p.ctx.cap_ghosts.values() if g.sport == p.sport]
        for s in counted + self.bricks + self.brick_ghosts:
            if s.date > today:
                loads[s.date] = loads.get(s.date, 0.0) + self.load(s)
        rate = model.lpm.get("all")
        for bw in self.windows:   # 1.2: a B race's estimated minutes x the all-sport rate (plan_engine's rule)
            if bw.race.date > today and rate is not None:
                loads[bw.race.date] = loads.get(bw.race.date, 0.0) + pe.b_race_minutes(bw.race, model,
                                                                                       self.rules) * rate
        return loads

    def planned_near(self, day: dt.date) -> bool:
        """True when a planned session after today (any sport, a brick run, or one an edit removed, which the cap
        still counts as built) is in the acute window ending on `day`: a day the cap can act on. A day over the
        limit with none is the recorded load's, the calendar's or a B race's (acwr_unplanned), not a floor."""
        lo = day - dt.timedelta(days=int(self.rules["acwr"]["acute_days"]) - 1)
        today = self.snap.today
        dates = [s.date for _sp, _w, s in self.all_sessions() if s.counts and not s.history]
        dates += [s.date for s in self.bricks + self.brick_ghosts]
        dates += [g.date for p in self.planners.values() if p.ctx is not None
                  for _gw, g in p.ctx.cap_ghosts.values() if g.sport == p.sport]
        return any(today < d and lo <= d <= day for d in dates)

    # cuts --------------------------------------------------------------------------------------------------
    def _week_of(self, sport: str, start: dt.date) -> Optional[pe.Week]:
        return next((w for w in self.planners[sport].weeks if w.start == start), None)

    def _room_ok(self, p: SportPlanner, w: pe.Week, s: pe.Session, new: pe.Session) -> bool:
        a = self.rules["acwr"]
        planned = sum(p.measure(x) for x in w.sessions if x.counts and x.sport == p.sport)
        after = planned - p.measure(s) + p.measure(new)
        if after < float(a["min_keep_of_target"]) * (p.target(w) - pe.calendar_credit_of(w, p.sport)) - 1e-6:
            return False
        rest = [new if x is s else x for x in w.sessions]
        return p.easy_share_ok(rest) or not p.easy_share_ok(w.sessions)

    def best_cut(self, start: dt.date, day: dt.date) -> Optional[_Cut]:
        """The cut for `day` (in its week, rule 12's order): an easy session shorter (a strides run's easy body
        too, as a plan of runs only cuts it: owner's Claude-app test, 4), the largest load first (ties: run, bike,
        swim); then a quality session one rep shorter (runs and rides); then a reduced week's long session 5% of
        its week's target shorter. Each keeps its sport's floors, its week at least min_keep_of_target x its
        target and its easy share. A strides run is shortened, never dropped (down to the easy minimum), so a run
        week's q1_to_strides warning still names a strides run the plan has (pe.q1_strides_after_cuts is not
        needed here)."""
        a = self.rules["acwr"]
        cut_rules = MULTI_RULES["cut"]
        lo = day - dt.timedelta(days=int(a["acute_days"]) - 1)
        today = self.snap.today
        cands: List[Tuple[pe.Week, SportPlanner, pe.Session]] = []
        for sport in SPORT_ORDER:
            if sport not in self.planners:
                continue
            w = self._week_of(sport, start)
            if w is None:
                continue
            for s in w.sessions:
                if s.sport == sport and s.counts and not s.history and today < s.date and lo <= s.date <= day:
                    cands.append((w, self.planners[sport], s))

        def rank(item: Tuple[pe.Week, SportPlanner, pe.Session]) -> Tuple[float, int, str]:
            return (-self.load(item[2]), SPORT_ORDER.index(item[1].sport), item[2].key)

        steps = {"run": float(cut_rules["run_easy_m"]), "bike": float(cut_rules["bike_easy_s"]),
                 "swim": float(cut_rules["swim_easy_m"])}
        for w, p, s in sorted(cands, key=rank):
            if s.role in ("easy", "technique") or (s.role == "strides" and p.sport == "run"):
                new = p.shorter(s, steps[p.sport], p.easy_floor(s))
                if new is not None and self._room_ok(p, w, s, new):
                    return _Cut(p.sport, w, s, new)
        for w, p, s in sorted(cands, key=rank):
            if s.role in pe.QUALITY_ROLES + pb.QUALITY_ROLES and p.sport != "swim":
                new = p.fewer_reps(s)
                if new is not None and self._room_ok(p, w, s, new):
                    return _Cut(p.sport, w, s, new)
        for w, p, s in sorted(cands, key=rank):
            # a reduced week's long session only: a normal week's is what the next weeks' long-session step counts
            # from, and those weeks are already placed
            if s.role == "long" and w.kind != "normal":
                if p.ctx is not None and any(bw.race.date > s.date for bw in p.ctx.windows):
                    continue   # 1.2: a later long session's B-race limit (rule 7) counts from it as placed
                op = w.acwr_ops.get(s.key)
                built = float(op[1]) if op is not None else p.measure(s)
                new = p.shorter(s, float(cut_rules["long_share"]) * p.target(w), p.long_floor(w, s, built))
                if new is not None and self._room_ok(p, w, s, new):
                    return _Cut(p.sport, w, s, new)
        return None

    def apply(self, cut: _Cut, day: dt.date, ratio: float) -> None:
        p = self.planners[cut.sport]
        w = cut.week
        if not w.acwr_ops:
            w.acwr_first = (day, ratio)
            before = sum(p.measure(x) for x in w.sessions if x.counts and x.sport == p.sport)
            if before > w.acwr_from[0]:
                w.acwr_from = (before, sum(1 for x in w.sessions if x.counts and x.sport == p.sport))
        op = w.acwr_ops.setdefault(cut.session.key, [cut.session.role, p.measure(cut.session),
                                                       p.measure(cut.session), cut.session.date])
        w.sessions[w.sessions.index(cut.session)] = cut.new
        op[2] = p.measure(cut.new)

    def combined_cap(self, grid: Sequence[pe.Week]) -> None:
        """Rule 12 over every sport: while the model is enforced and a day of a week (after today, before the
        race) is above the limit, the best cut for the highest such day; held when none is left. The days before
        the grid's first week (week 0: the rest of this week) too, cutting the planners' week-0 sessions (fuzz
        cluster D: ratios() and the acwr_cap check count them, so a runner's first easy rides of a triathlon, or a
        long calendar session of a low-volume athlete there, failed the check with no cut and no acwr_floor)."""
        model = self.model
        if model is None or not model.enforced:
            return
        limit = float(self.rules["acwr"]["max"])
        today, race = self.snap.today, self.inputs.race_date
        spans: List[Tuple[dt.date, List[dt.date]]] = []
        if grid and grid[0].start > today:
            start0 = pe.monday(today)
            spans.append((start0, [d for d in pe.Week(0, start0, "base", "week0").days()
                                   if today < d < min(race, grid[0].start)]))
        spans += [(g.start, [d for d in g.days() if today < d < race]) for g in grid]
        for start, days in spans:
            for _ in range(600):
                loads = self.day_loads()
                over = [(d, r) for d in days for r in [pe.acwr_on(d, loads, self.rules)]
                        if r is not None and r > limit + 1e-9]
                if not over:
                    break
                for d, r in sorted(over, key=lambda x: (-x[1], x[0])):
                    cut = self.best_cut(start, d)
                    if cut is not None:
                        self.apply(cut, d, r)
                        break
                else:
                    # owner's second live test F8: a day with no planned session in its window was held as a
                    # floor ("nothing left to cut"); it is acwr_unplanned now (multi_acwr), as in a plan of one sport
                    self.held += [x for x in over if self.planned_near(x[0])]
                    break

    def ratios(self) -> List[Tuple[dt.date, float]]:
        loads = self.day_loads()
        out = []
        d = self.snap.today + dt.timedelta(days=1)
        end = self.inputs.race_date
        if self.inputs.goal != "race":   # 1.2.2: a fitness plan's days end with its block, not at its horizon
            import plan_fitness
            end = plan_fitness.block_end(self.inputs) + dt.timedelta(days=1)
        while d < end:
            r = pe.acwr_on(d, loads, self.rules)
            if r is not None:
                out.append((d, r))
            d += dt.timedelta(days=1)
        return out


# --- building ----------------------------------------------------------------------------------------------------

def _history_hours(snap: pe.Snapshot, rules: Mapping[str, Any]) -> Dict[str, float]:
    """The biggest full week of the last 8 per sport in hours (split_peak's history)."""
    n = int(rules["history_weeks"])
    run_speed = _run_speed(snap) or float(plan_tri.RULES["triathlon"]["fallback"]["run_mps"])
    swim_m, _longest, _k = plan_swim.swim_history(snap, rules)
    swim_speed = plan_swim.mean_speed(snap) or 100.0 / float(plan_tri.RULES["triathlon"]["fallback"]
                                                               ["swim_pace_s_per_100m"])
    return {"run": max(list(snap.week_m)[-n:], default=0.0) / run_speed / 3600.0,
            "bike": max(list(snap.bike_week_s)[-n:], default=0.0) / 3600.0,
            "swim": max(swim_m[-n:], default=0.0) / swim_speed / 3600.0}


def _recent_hours(snap: pe.Snapshot, rules: Mapping[str, Any], sports: Sequence[str]) -> float:
    """The planned sports' recent weekly hours (each the mean of its last km0_weeks weeks, the window the starts
    read), at the speeds _history_hours uses: what peak_capped compares with a triathlon preset's peak week."""
    n = int(rules["km0_weeks"])
    run_speed = _run_speed(snap) or float(plan_tri.RULES["triathlon"]["fallback"]["run_mps"])
    swim_m, _longest, _k = plan_swim.swim_history(snap, rules)
    swim_speed = plan_swim.mean_speed(snap) or 100.0 / float(plan_tri.RULES["triathlon"]["fallback"]
                                                               ["swim_pace_s_per_100m"])

    def mean(xs: Sequence[float]) -> float:
        tail = list(xs)[-n:]
        return math.fsum(float(x) for x in tail) / len(tail) if tail else 0.0

    by = {"run": mean(snap.week_m) / run_speed, "bike": mean(snap.bike_week_s), "swim": mean(swim_m) / swim_speed}
    return math.fsum(by[s] for s in sports if s in by) / 3600.0


def _run_snapshot(snap: pe.Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]]) -> pe.Snapshot:
    """A new runner in a multisport plan starts at MULTI_RULES run_start_m a week (warning sport_new): no run in
    the last km0_weeks weeks, or (V2-F4, 1.2.2) under the shortest run the plan plans a week on average (3 km a
    week: every run week planned 0 km and run.growth_cap failed, where no run at all planned a normal block)."""
    recent = list(snap.week_m)[-int(rules["km0_weeks"]):]
    mean = sum(recent) / len(recent) if recent else 0.0
    if mean >= float(rules["easy_min_km"]) * 1000.0:
        return snap
    start = float(MULTI_RULES["run_start_m"])
    warnings.append({"id": "sport_new", "dates": [], "detail": (
        (f"no runs recorded in the last {rules['km0_weeks']} weeks" if mean <= 0 else
         f"under {rules['easy_min_km']:g} km of running a week in the last {rules['km0_weeks']} weeks "
         f"({pe.km(mean)} km)") + f": the runs start at {pe.km(start)} km a week")})
    n = int(rules["history_weeks"])
    return dataclasses.replace(snap, week_m=tuple([pe.Meters(start)] * n))


def _run_hard_counts(inputs: pe.PlanInputs, snap: pe.Snapshot, quality: Mapping[str, int],
                     rules: Mapping[str, Any], first: Optional[dt.date]) -> Dict[dt.date, int]:
    """Each week's hard quality runs (pe.assign_quality on the run planner's own grid, as _build_core does): 0 for
    a week of strides only, or none (the soft weeks); 1 for a base week of the quality mix's strides and one
    threshold run, though the run count is 2 (owner's Claude-app test, 5.1: the layout kept two hard run days
    there, gave the long ride and the quality ride none, and the run planner placed one quality run)."""
    run_inputs = sub_inputs(inputs, "run", quality)
    run_rules = _run_rules(rules)
    ctx = pe.context(run_inputs, _run_snapshot(snap, run_rules, []), run_rules)
    weeks, _windows, _warnings = pe.skeleton(run_inputs, snap.today, run_rules, first=first)
    pe.assign_quality(weeks, ctx)
    return {w.start: sum(1 for q in w.quality if pe.hard_quality(q)) for w in weeks}


def _ride_hard_counts(inputs: pe.PlanInputs, snap: pe.Snapshot, quality: Mapping[str, int],
                      rules: Mapping[str, Any], first: Optional[dt.date]) -> Dict[dt.date, int]:
    """Each week's quality rides (assign_quality's kinds on the bike planner's own grid; every one is hard): a
    bike race's first base weeks hold one sweet-spot ride, though its count is 2."""
    bike_inputs = sub_inputs(inputs, "bike", quality)
    weeks, _windows, _warnings = pe.skeleton(bike_inputs, snap.today, rules, first=first)
    assign_bike_kinds(bike_inputs, weeks)
    return {w.start: len(w.quality) for w in weeks}


def _swim_hard_counts(inputs: pe.PlanInputs, snap: pe.Snapshot, quality: Mapping[str, int],
                      rules: Mapping[str, Any], first: Optional[dt.date]) -> Dict[dt.date, int]:
    """Each week's hard quality swims (plan_swim.kinds_by_week on the swim planner's own grid: a threshold or
    interval set; a technique swim takes no layout slot, fill_week swims it off the quality days): a swim race's
    base weeks hold one threshold swim beside the technique swim, though its count is 2."""
    swim_inputs = sub_inputs(inputs, "swim", quality)
    weeks, _windows, _warnings = pe.skeleton(swim_inputs, snap.today, rules, first=first)
    kinds = plan_swim.kinds_by_week(weeks, rules, swim_inputs.swim_quality)
    return {w.start: sum(1 for k in q if pe.quality_base(k) in plan_swim.QUALITY_SWIMS) for w, q in zip(weeks, kinds)}


def _soft_swim_weeks(inputs: pe.PlanInputs, snap: pe.Snapshot, quality: Mapping[str, int],
                     rules: Mapping[str, Any], first: Optional[dt.date], preset_name: Optional[str],
                     sports: Sequence[str]) -> Set[dt.date]:
    """The weeks whose swim quality kinds (plan_swim.kinds_by_week on the swim planner's own grid, as
    plan_swim.swim_weeks builds it) hold no hard swim: a technique swim only, or none, or only sets too big for
    the swim's biggest week. The swim planner swims a threshold or interval set only when its work is within the
    set's dose cap of the week's metres (threshold at least 6 x 100 at 18%: a week of 3400 m at least; 1.2.0 live
    test: 8 x 100, 4450 m), else a technique swim (swim_quality_downgraded); the biggest week is the swim's peak
    ceiling (a triathlon's: at most the preset's swim share, never under the start, in whole 100 m as the swim
    planner's targets). Sets are taken in metres (a yard pool's are a little
    shorter). A first estimate: build_combined adds the weeks whose placed swims then hold no hard swim
    (_flat_swim_weeks)."""
    swim_inputs = sub_inputs(inputs, "swim", quality)
    weeks, _windows, _warnings = pe.skeleton(swim_inputs, snap.today, rules, first=first)
    kinds = plan_swim.kinds_by_week(weeks, rules, swim_inputs.swim_quality)
    sr = plan_swim.swim_rules(rules)
    start = plan_swim._start(swim_inputs, snap, rules, None)
    peak = float(start.ceiling)
    if preset_name is not None:
        run_v = _run_speed(snap)
        split = plan_tri.split_peak(preset_name, _history_hours(snap, rules), float(MULTI_RULES["peak_ceiling"]),
                                    sports, _swim_pace(snap), pe.MetersPerSecond(run_v) if run_v else None)
        if split.swim_m is not None and split.swim_m > 0:
            peak = float(pe._floor_m(max(float(start.v0), min(peak, float(split.swim_m)))))

    def hard(kind: str) -> bool:
        role = pe.quality_base(kind)
        if role not in plan_swim.QUALITY_SWIMS:
            return False
        q = sr[role]
        reps = int(q.get("min_reps", q["reps"][0]))
        rep_u = min(float(x) for x in (q["rep_u"] if isinstance(q["rep_u"], list) else [q["rep_u"]]))
        # owner's second live test N6: an interval set too big for the dose cap is swum as the threshold set
        # (plan_swim.fill_week; a build or peak week's, not the race week's short set), so a week whose one quality
        # swim takes the interval turn is hard as one of threshold
        return peak * float(sr["dose_caps"][role]) + 1e-6 >= reps * rep_u or (
            kind == "intervals" and hard("threshold"))

    return {w.start for w, q in zip(weeks, kinds) if not any(hard(k) for k in q)}


def _technique_swim_weeks(inputs: pe.PlanInputs, snap: pe.Snapshot, quality: Mapping[str, int],
                          rules: Mapping[str, Any], first: Optional[dt.date]) -> Set[dt.date]:
    """The weeks whose swim quality kinds (on the swim planner's own grid) are technique swims only: a base week's
    (MultiLayout.technique_weeks)."""
    swim_inputs = sub_inputs(inputs, "swim", quality)
    weeks, _windows, _warnings = pe.skeleton(swim_inputs, snap.today, rules, first=first)
    kinds = plan_swim.kinds_by_week(weeks, rules, swim_inputs.swim_quality)
    return {w.start for w, q in zip(weeks, kinds)
            if q and all(pe.quality_base(k) == "technique" for k in q)}


def _flat_swim_weeks(layout: MultiLayout, swims: "SportPlanner") -> Set[dt.date]:
    """The normal weeks (the swim's own grid too) whose layout gave the swim a quality slot but whose placed swims
    hold no hard swim (a threshold or interval set the swim planner made a technique swim, or dropped): such a
    week's quality swim is no hard session (soft_quality). Not a rebuild's current week (its turn is the stored
    plan's: _stored_soft_swims)."""
    out: Set[dt.date] = set()
    for w in swims.weeks:
        if w.start <= layout.opens_after or w.start not in layout.grid or w.kind != "normal" \
                or layout.grid[w.start].kind != "normal" or not layout.week_quality.get(w.start, {}).get("swim"):
            continue
        if not any(s.sport == "swim" and s.role in plan_swim.QUALITY_SWIMS for s in w.sessions):
            out.add(w.start)
    return out


def _small_ride_weeks(layout: MultiLayout, rides: "SportPlanner") -> Dict[dt.date, int]:
    """The normal weeks (the rides' own grid too) whose layout gave the rides more quality slots than the bike
    planner placed quality rides, a ride of the week being too small (quality_too_small: its long ride and the
    quality ride past the week's time, or the week under the ride's set): {week start: the quality rides it
    placed}. Owner's second live test (N1): a 70.3 with bike_quality 2 kept a Thursday hard slot the rides made
    an easy 45-minute ride, and the run lost its quality session to that slot. Not a rebuild's current week."""
    out: Dict[dt.date, int] = {}
    said = rides.ctx.warnings if rides.ctx is not None else []
    small = {d for x in said if x.get("id") == "quality_too_small" for d in x.get("dates") or []}
    for w in rides.weeks:
        if w.start <= layout.opens_after or w.start not in layout.grid or w.kind != "normal" \
                or layout.grid[w.start].kind != "normal":
            continue
        slots = int(layout.week_quality.get(w.start, {}).get("bike", 0))
        got = sum(1 for s in w.sessions if s.sport == "bike" and s.role in pb.QUALITY_ROLES)
        if got < slots and any(d.isoformat() in small for d in w.days()):
            out[w.start] = got
    return out


def _planned_totals(answer: Mapping[str, Any]) -> Dict[str, float]:
    """Each sport's planned volume over the answer's weeks (run km, ride minutes, swim metres)."""
    out: Dict[str, float] = {}
    for w in answer.get("weeks") or []:
        if w.get("planned_km") is not None:
            out["run"] = out.get("run", 0.0) + float(w["planned_km"])
        for sport, block in (w.get("sports") or {}).items():
            if sport != "run" and block.get("planned") is not None:
                out[sport] = out.get(sport, 0.0) + float(block["planned"])
    return out


def _caps_cost_volume(capped: Mapping[str, Any], plain: Mapping[str, Any]) -> bool:
    """Whether the plan with quality-ride caps costs volume against the plan without them (build_combined's N1
    loop): a sport plans more than CAP_COST_MAX less in all, or one plans more than CAP_COST_SHARE less while the
    sports' changes (each relative to its own total without the caps) add up to a loss. A cap that gives the swim
    a quality day can add a fifth to its metres for a few per cent of the runs, and stays."""
    mine, theirs = _planned_totals(capped), _planned_totals(plain)
    change = {sport: (mine.get(sport, 0.0) - total) / total for sport, total in theirs.items() if total > 0}
    worst = -min(change.values(), default=0.0)
    return worst > CAP_COST_MAX or (worst > CAP_COST_SHARE and sum(change.values()) < 0)


CAP_COST_SHARE = 0.01
CAP_COST_MAX = 0.10


def _ride_short(rides: "SportPlanner") -> Dict[dt.date, float]:
    """Each week of the rides: the seconds its planned rides fall short of its ride target (build_combined's N1
    cap keeps a cap only when that does not grow)."""
    return {w.start: rides.target(w) - planned_s(w) for w in rides.weeks}


def _stored_soft_swims(history: Mapping[str, Any], today: dt.date) -> Set[dt.date]:
    """A rebuild's stored weeks up to today (over, or today's) whose swims hold no threshold or interval set: the
    turns' replay (MultiLayout._turn_state) takes their quality swim as no hard session, as the plan did once
    _flat_swim_weeks found it (the weeks over by today are not placed again, so their swims are the stored ones)."""
    out: Set[dt.date] = set()
    for raw in history.get("weeks") or []:
        if not isinstance(raw, Mapping):
            continue
        try:
            start = dt.date.fromisoformat(str(raw.get("start")))
        except ValueError:
            continue
        if start > today:
            continue
        sessions = [x for x in raw.get("sessions") or [] if isinstance(x, Mapping)]
        if not any(x.get("sport") == "swim" and x.get("role") in plan_swim.QUALITY_SWIMS for x in sessions):
            out.add(start)
    return out


def _run_room(layout: MultiLayout, grid: Sequence[pe.Week], run_inputs: pe.PlanInputs, snap: pe.Snapshot,
              rules: Mapping[str, Any]) -> None:
    """The run days the rides and swims leave for easy runs (MultiLayout.run_need), from the run planner's own
    context: its peak ceiling (at most the layout's run ceiling) and its easy cap."""
    run_rules = _run_rules(rules)
    ctx = pe.context(run_inputs, _run_snapshot(snap, run_rules, []), run_rules)
    ceiling, _biggest = pe.plan_ceiling(ctx)
    cap = layout.ceiling_cap("run")
    peak = max(float(ctx.km0), min(float(ceiling), float(cap))) if cap is not None else float(ceiling)
    layout.keep_run_days([layout.week_of("run", w) for w in grid], peak, float(pe.easy_cap(ctx.paces, ctx.rules)),
                         ctx.rules)


def _fewer_text(layout: "MultiLayout", sport: str, days: Sequence[str],
                placed: Optional[Mapping[str, int]] = None) -> str:
    """ "7 week(s) plan one run quality session fewer" for the weeks `days` of quality_reduced, with the numbers
    the layout booked (MultiLayout.reduced_by), or with `placed` (week start -> the sport's quality sessions
    placed) those the planner placed. 1.2.2 review: it said "one ... fewer" of weeks that plan none of the two
    asked; those are counted apart ("7 week(s) plan fewer run quality sessions (2 of them one fewer, 5 none of
    the 2 asked)")."""
    cuts = [layout.reduced_by.get(sport, {}).get(d, (1, 1)) for d in days]
    if placed is not None:   # 1.2.3 app test: a quality ride too small for the week is an easy ride
        cuts = [(a, a - min(a, int(placed.get(d, a - n)))) for (a, n), d in zip(cuts, days)]
    if all(n == 1 for _a, n in cuts):
        return f"{len(days)} week(s) plan one {sport} quality session fewer"
    one = sum(1 for _a, n in cuts if n == 1)
    asked = max(a for a, n in cuts if n > 1)
    return (f"{len(days)} week(s) plan fewer {sport} quality sessions ("
            + (f"{one} of them one fewer, " if one else "")
            + f"{len(days) - one} none of the {asked} asked)")


def _own_kept_text(layout: "MultiLayout", own: str, days: Sequence[str], asked: str) -> str:
    """quality_reduced's reason when both counts are given (1.2.3): the race's own quality sessions each week of
    `days` holds (the layout's count, not the plan's: 1.2.3 review, a base week of quality_per_week 2 holds 1),
    beside which no layout fit `asked` ("2 quality rides"). One number when every week holds the same, else a
    split by count."""
    held = [len(layout.layouts[d].quality_days.get(own, ())) for d in map(dt.date.fromisoformat, days)
            if d in layout.layouts]
    counts = sorted(set(held), reverse=True)
    if not held or counts == [0]:
        return f"no week layout fit {asked}"
    if len(counts) == 1:
        kept = counts[0]
        return (f"the race's own sport keeps the {kept} {own} quality session{'s' if kept > 1 else ''} a week "
                f"{QUALITY_FIELDS[own]} gives, and no week layout fit {asked} beside {'them' if kept > 1 else 'it'}")
    split = ", ".join(f"{k} a week in {held.count(k)} of these weeks" if i == 0 else f"{k} in {held.count(k)}"
                      for i, k in enumerate(counts))
    return f"the race's own sport keeps its {own} quality sessions ({split}), and no week layout fit {asked} beside them"


def _given_reduced_warning(layout: "MultiLayout", sport: str, days: Sequence[str],
                           placed: Optional[Mapping[str, int]] = None) -> Dict[str, Any]:
    """quality_reduced for the weeks `days` whose given `sport` count stepped down (MultiLayout.given_reduced),
    counted from the layout or, with `placed`, from the sessions the planner placed (_fewer_text)."""
    own = layout.inputs.sport
    asked = max(a for a, _n in (layout.reduced_by[sport][d] for d in days))
    if _defaulted(layout.inputs).get(own):
        # rules v5 (owner's decision): the race's own sport keeps one quality session a week
        why = (f"the race's own sport keeps one quality session a week, and no week layout fit {asked} "
               f"{QUALITY_NOUN[sport]} beside it")
    else:   # 1.2.3: the race's own count is given too and kept, so the supporting sport's count yields
        why = _own_kept_text(layout, own, days, f"{asked} {QUALITY_NOUN[sport]}")
    return {"id": "quality_reduced", "dates": list(days), "detail": (
        f"{_fewer_text(layout, sport, days, placed)} than the {asked} {QUALITY_FIELDS[sport]} gives: {why} "
        f"(one hard session a day and the hard-day spacing)")}


def _recount_given_reduced(layout: "MultiLayout", planners: Mapping[str, "SportPlanner"]) -> None:
    """The given_reduced quality_reduced warnings (MultiLayout.given_said) recounted from the sessions placed, in
    place. 1.2.3 app test: with a small ride volume the bike planner makes a quality ride too small for the week
    an easy ride (quality_too_small), and the warning said "one fewer" of weeks holding no quality ride."""
    for sport, said in layout.given_said.items():
        p = planners.get(sport)
        if p is None:
            continue
        placed = {w.start.isoformat(): sum(1 for s in w.sessions if s.sport == sport and s.role in QUALITY_OF[sport])
                  for w in p.weeks}
        said.update(_given_reduced_warning(layout, sport, said["dates"], placed))


def _quality_reduced_warnings(layout: "MultiLayout") -> List[Dict[str, Any]]:
    """build_combined's quality_reduced warnings, read from the week layout: per sport the weeks that plan one
    quality session fewer than the default, then (rules v5, C6) its deloads that plan none because the normal
    weeks before them had room for none (MultiLayout.deload_hold), those of them the layout laid out."""
    out: List[Dict[str, Any]] = []
    for sport, days in sorted(layout.given_reduced.items()):
        layout.given_said[sport] = _given_reduced_warning(layout, sport, days)
        out.append(layout.given_said[sport])
    for sport, days in sorted(layout.reduced.items()):
        small = [d for d in days if dt.date.fromisoformat(d) in layout.soft_quality.get(sport, ())]
        out.append({"id": "quality_reduced", "dates": days, "detail": (
            f"{_fewer_text(layout, sport, days)} than the default: no week layout fit "
            f"with one hard session a day and the hard-day spacing" + _turns_text(layout, sport, days)
            + (_given_rides_text(layout, days) if sport != "bike" else "")
            + (f"; in {len(small)} of them the week's swims are too small for a threshold or interval set (it would "
               f"be a technique swim), so the swim yields first" if small else ""))})
    for sport, held_at in sorted(layout.deload_hold.items()):
        # 1.2.2 review: the deloads are the sport's own (week_of); the answer shows a week by the race's own
        # sport, so a week this warning called a deload could read b_race or normal there (a run B race's week
        # is a deload for the swims, which it does not shape). Those weeks are said apart, as what they are
        held = sorted(d for d in held_at if d in layout.layouts)
        shown = [d.isoformat() for d in held if layout.grid[d].kind == "deload"]
        other = [d.isoformat() for d in held if layout.grid[d].kind != "deload"]
        why = ("no week layout fit one in the normal weeks before them (one hard session a day and the hard-day "
               "spacing), and a deload holds no quality session those weeks had none of")
        if shown:
            out.append({"id": "quality_reduced", "dates": shown, "detail": (
                f"{len(shown)} deload week(s) plan no {sport} quality session: {why}")})
        if other:
            noun = pe.CALENDAR_NOUN[sport]
            kinds = " or ".join(sorted({"a B race week" if layout.grid[dt.date.fromisoformat(d)].kind == "b_race"
                                        else f"{pe.a_an(layout.grid[dt.date.fromisoformat(d)].kind)} week" for d in other}))
            out.append({"id": "quality_reduced", "dates": other, "detail": (
                f"{len(other)} week(s) plan no {sport} quality session: each is a deload week of the {noun}s "
                f"(the plan shows it as {kinds}, which the {noun}s do not follow), {why}")})
    return out


def _layout_warnings(layout: "MultiLayout", inputs: pe.PlanInputs) -> List[Dict[str, Any]]:
    """The last of build_combined's warnings read from the week layout alone, in the order the answer lists them:
    hard_days_relaxed, long_run_before_ride, quality_reduced (_quality_reduced_warnings) and brick_run_quality."""
    out: List[Dict[str, Any]] = []
    if layout.hard_relaxed:
        limit = int(MULTI_RULES["max_hard_days_in_a_row"])
        runs = sorted(set(layout.hard_relaxed))
        out.append({"id": "hard_days_relaxed", "dates": sorted({d.isoformat() for r in runs for d in r}),
                         "detail": (
            f"{len(runs)} time(s) more than {limit} days in a row hold a hard or long session ("
            + "; ".join(f"{r[0].isoformat()} to {r[-1].isoformat()}" for r in runs[:5])
            + (f" and {len(runs) - 5} more" if len(runs) > 5 else "")
            + f"): on the plan's days no week layout held its sessions with one hard session a day, the hard-day "
            f"spacing and at most {limit} hard days in a row")})
    if layout.run_first:
        out.append({"id": "long_run_before_ride", "dates": layout.run_first, "detail": (
            f"{len(layout.run_first)} week(s) have the long run the day before the long ride, as the days you chose "
            f"put them (long_run_day {pe.WEEKDAYS[inputs.long_run_day]}): two days of running load in a row with "
            f"the brick run; the usual order is the long ride, then the long run the day after")})
    out.extend(_quality_reduced_warnings(layout))
    bricks = [d for d in layout.brick_weeks if d in {s.isoformat() for s in layout.brick_min}]
    if bricks:
        out.append({"id": "brick_run_quality", "dates": bricks, "detail": (
            f"{len(bricks)} brick week(s) plan no run quality session: no week layout fit one beside the brick and "
            f"the week's other quality sessions (one hard session a day, nothing hard the day before or after the "
            f"brick, the hard-day spacing), so the brick run off the long ride stands for it"
            + _turns_text(layout, "run", bricks) + _given_rides_text(layout, bricks))})
    return out


TRI_EASY_PASSES = 3   # build_combined: rebuilds that give weeks their shorter easy runs back, then all of them


def _fewer_weeks_the_cap_cut(plan: Mapping[str, Any]) -> Set[dt.date]:
    """The run weeks of fewer, longer easy runs (Week.easy_runs_fewer) that are the week, or the week before the
    week, in which the load cap (rule 12) cut a session of any sport or was held with nothing left to cut: their
    longer runs put more load in one 7-day window than the shorter runs did."""
    mp: MultiPlan = plan["_check"]["multi"]
    run_p = mp.planners.get("run")
    if run_p is None:
        return set()
    cut = {w.start for p in mp.planners.values() for w in p.weeks if (w.acwr_ops or w.acwr_held) and not w.history}
    near = cut | {d - dt.timedelta(days=7) for d in cut}
    return {w.start for w in run_p.weeks if w.easy_runs_fewer and not w.history and w.start in near}


def build_combined(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
                   born: Optional[dt.date] = None, history: Optional[Mapping[str, Any]] = None,
                   ride_caps: bool = True) -> Dict[str, Any]:
    """A multisport plan (combined(inputs)) as a JSON-ready dict, plan_engine.build_plan's keys; "_check" holds
    the MultiPlan the checks read (_build_combined builds it). Rules v5 (owner's decision 4): a triathlon whose
    weeks of fewer, longer easy runs (plan_engine._easy_run_count) the load cap cuts, or the week after them, is
    built again with those weeks' shorter runs (rules "tri_easy_keep": their week starts), so the longer runs
    never cost a week km the shorter ones kept; after TRI_EASY_PASSES such passes, with every week's."""
    plan = _build_combined(inputs, snap, rules, born=born, history=history, ride_caps=ride_caps)
    kept: Set[Any] = set(rules.get("tri_easy_keep") or ())
    for n in range(TRI_EASY_PASSES + 1):
        again = _fewer_weeks_the_cap_cut(plan) if inputs.sport == "tri" else set()
        if not again:
            break
        kept = kept | again if n < TRI_EASY_PASSES else {"all"}
        plan = _build_combined(inputs, snap, {**rules, "tri_easy_keep": frozenset(kept)}, born=born,
                               history=history, ride_caps=ride_caps)
    return plan


def _partial_out(layout: Any, planners: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """long_dropped and quality_reduced for a rebuild's current week in which a sport has no day left after today
    (MultiLayout.partial_out_long, partial_out_reduced), unless a long or quality session up to today, kept from
    the stored plan, already stands in the week; for build_combined."""
    out: List[Dict[str, Any]] = []
    for book, wid, roles, text in (
            (layout.partial_out_long, "long_dropped", None, "this week has no long {s} session"),
            (layout.partial_out_reduced, "quality_reduced", QUALITY_OF, "this week plans no {s} quality session")):
        for sport, days in sorted(book.items()):
            p = planners.get(sport)
            kinds = roles[sport] if roles is not None else ("long",)
            has = {w.start.isoformat() for w in (p.weeks if p is not None else ())
                   if any(s.role in kinds and s.sport == sport for s in w.sessions)}
            left = [d for d in days if d not in has]
            if left:
                out.append({"id": wid, "dates": left, "detail": (
                    text.format(s=sport) + f": no {sport} day of the week is left after today")})
    return out


def _support_long_dropped(layout: Any) -> List[Dict[str, Any]]:
    """long_dropped for the weeks a sport's long session yielded to the sport laid out first (the race's own; a
    fitness plan's first of run, bike, swim), for build_combined."""
    out: List[Dict[str, Any]] = []
    for sport, days in sorted(layout.support_long_dropped.items()):
        lead = pe.CALENDAR_NOUN.get(layout.inputs.sport, layout.inputs.sport)
        out.append({"id": "long_dropped", "dates": days, "detail": (
            f"{len(days)} week(s) without a long {sport} session: a supporting sport's long session yields first, "
            f"so the race's own sport keeps its long session and as many quality sessions as fit (one hard session "
            f"a day and the hard-day spacing)" if layout.inputs.goal == "race" else
            # 1.2.2 review: a fitness plan has no race and no supporting sport, only an order (run, bike, swim)
            f"{len(days)} week(s) without a long {sport} session: the {lead}s are laid out first (the plan's order: "
            f"run, bike, swim) and keep their long session and as many quality sessions as fit, so the long "
            f"{sport} session yields (one hard session a day and the hard-day spacing)")})
    return out


def _build_combined(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
                    born: Optional[dt.date] = None, history: Optional[Mapping[str, Any]] = None,
                    ride_caps: bool = True) -> Dict[str, Any]:
    """build_combined's one build. history (a rebuild's stored version): only which of its weeks up to today
    swam no hard swim (_stored_soft_swims), for the turns' replay; the plan keeps its week grid only.
    ride_caps False: no quality-ride slot is capped (the N1 loop below); the plan with caps is checked against
    that one and gives way to it when the caps cost a sport its planned volume (_caps_cost_volume)."""
    today = snap.today
    preset_name = tri_preset_of(inputs, snap) if inputs.sport == "tri" else None
    quality = resolved_quality(inputs, preset_name)
    first = pe.week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= pe.monday(today)
    grid, windows, sk_warn = pe.skeleton(inputs, today, rules, first=first if anchored else None)
    past_grid: List[pe.Week] = []
    if anchored:
        past_grid = [w for w in grid if w.end <= today]
        grid = [w for w in grid if w.end > today]
    # 1.2: each sport's own week grid and B windows (only the B races that shape it, D5): its planner builds the
    # same skeleton from its sub_inputs; without B races every sport's grid is this grid
    sport_weeks: Dict[str, List[pe.Week]] = {}
    for sp in inputs.sports:
        own_grid = grid
        if inputs.b_races:
            own_grid, _w, _x = pe.skeleton(sub_inputs(inputs, sp, quality), today, rules,
                                           first=first if anchored else None)
            own_grid = [w for w in own_grid if not anchored or w.end > today]
        sport_weeks[sp] = own_grid
    opens_after = today if anchored else max(today, pe.week1_start(today) - dt.timedelta(days=1))
    no_long: List[str] = []
    if "swim" in inputs.sports:
        sub = sub_inputs(inputs, "swim", quality)
        sr = plan_swim.swim_rules(rules)
        # L2: a supporting swim's cap is never under long_min_m (support_long_cap_m); a leg or swim race's is
        if (inputs.sport in ("swim", "tri")
                and min(float(sub.race_m) * float(sr["long_of_race"]), float(sr["long_max_m"]),
                        float(sub.max_long_swim_m)) < float(sr["long_min_m"])):
            no_long.append("swim")
    hard_counts: Dict[str, Dict[dt.date, int]] = {}
    several = len(inputs.sports) > 1 or inputs.goal != "race"   # 1.2.2: a fitness plan of one sport too
    if several or inputs.sport == "tri":   # 5.1: the slots each sport's own kinds fill
        for sp, count in (("run", _run_hard_counts), ("bike", _ride_hard_counts), ("swim", _swim_hard_counts)):
            if sp in inputs.sports:
                hard_counts[sp] = count(inputs, snap, quality, rules, first if anchored else None)
    run_hard = hard_counts.get("run") if several else None
    soft = {"run": {d for d, n in run_hard.items() if n == 0}} if run_hard is not None else {}
    soft_q = ({"swim": _soft_swim_weeks(inputs, snap, quality, rules, first if anchored else None, preset_name,
                                        tuple(s for s in plan_tri.TRI_SPORTS if s in inputs.sports))}
              if "swim" in inputs.sports and len(inputs.sports) > 1 else {})
    technique = ({"swim": _technique_swim_weeks(inputs, snap, quality, rules, first if anchored else None)}
                 if "swim" in soft_q else {})
    if "swim" in soft_q and anchored and history is not None:
        soft_q["swim"] |= _stored_soft_swims(history, today)
    warnings: List[Dict[str, Any]] = list(sk_warn)
    assumptions: List[Dict[str, Any]] = []
    split: Optional[plan_tri.PeakSplit] = None
    if preset_name is not None:
        legs = tri_legs(inputs)
        bike_v = pb.ride_speed(snap)
        run_v = _run_speed(snap)
        est = plan_tri.race_estimate(legs, _swim_pace(snap), pe.MetersPerSecond(bike_v) if bike_v else None,
                                     pe.MetersPerSecond(run_v) if run_v else None)
        assumptions.append({"id": "race_estimate", "minutes": int(round(float(est.total_s) / 60.0)),
                            "detail": plan_tri.estimate_text(legs, est)})
        if inputs.legs_m is not None:
            assumptions.append({"id": "tri_preset", "detail": f"custom legs follow the {preset_name} preset's rules "
                                                              f"(the nearest by estimated race time)"})
        split = plan_tri.split_peak(preset_name, _history_hours(snap, rules), float(MULTI_RULES["peak_ceiling"]),
                                    tuple(s for s in plan_tri.TRI_SPORTS if s in inputs.sports), _swim_pace(snap),
                                    pe.MetersPerSecond(run_v) if run_v else None)

    def lay_out() -> MultiLayout:
        """The week layouts with the soft swim weeks known so far (soft_q), the preset's caps set."""
        out = lay_out_weeks(lambda free: MultiLayout(
            inputs, snap, grid, quality, preset_name, opens_after, no_long, sport_weeks=sport_weeks,
            windows={s: pe.windows_for(windows, s) for s in inputs.sports},
            b_races=[bw.race for bw in windows], soft_weeks=soft, soft_quality=soft_q,
            technique_weeks=technique, quality_cap={"bike": ride_cap} if ride_cap else None,
            hard_counts=hard_counts, free_weeks=free,
            past=past_grid, first_opens=max(min(born, today), first - dt.timedelta(days=1))
            if born is not None and first is not None and anchored else None))
        if split is not None and preset_name is not None:
            # 1.2.0 live test B4: a plan truly capped by the preset says so (the athlete's recent weeks already
            # at the preset's peak week or over it, so each sport's share holds about its start)
            recent = _recent_hours(snap, rules, tuple(split.hours))
            over = (f", a peak week no bigger than your recent weeks, about {round(recent, 1)} h of the planned "
                    f"sports" if recent >= split.total_hours - 0.05 else "")
            out.share_held = {sport for sport in split.hours if split.limited_by.get(sport) == "share"}
            for sport, hours in split.hours.items():
                out.ceiling_notes[sport] = (
                    f"the {preset_name} preset's {sport} share of its peak week ({round(hours, 1)} h of "
                    f"{round(split.total_hours, 1)} h{over})" if split.limited_by.get(sport) == "share" else
                    f"{MULTI_RULES['peak_ceiling']} x the biggest {sport} week of the last {rules['history_weeks']} "
                    f"({round(hours, 1)} h)")
            if split.bike_s is not None and split.bike_s > 0:
                out.ceilings["bike"] = float(split.bike_s)
            if split.swim_m is not None and split.swim_m > 0:
                out.ceilings["swim"] = float(split.swim_m)
            if split.run_m is not None and split.run_m > 0:
                out.ceilings["run"] = float(split.run_m)
            out.long_caps["bike"] = float(MULTI_RULES["tri_long_ride_s"][preset_name])
            out.set_ramp(list(past_grid) + list(grid))
        elif "bike" in inputs.sports and inputs.sport != "bike":
            out.long_caps["bike"] = float(MULTI_RULES["support_long_ride_s"])
        if rules.get("fitness") is not None:   # 1.2.2: a fitness plan's ceilings, each sport's share of the target
            import plan_fitness
            plan_fitness.set_ceilings(out, rules, list(past_grid) + list(grid))
        return out

    classes = {"run": RunPlanner, "bike": BikePlanner, "swim": SwimPlanner}

    def new_planners() -> Dict[str, SportPlanner]:
        return {s: classes[s](sub_inputs(inputs, s, quality), snap, rules) for s in PLACE_ORDER if s in inputs.sports}

    # V2-1 (1.2.0 final review): whether a quality swim is hard is first judged on the swim's peak (soft_q), but
    # the swim planner sizes its sets on the metres it places, which a few swim days can hold well under that
    # peak: a swim that won a turn then swam a technique swim, and the run lost its threshold session for
    # nothing. The swims go first (PLACE_ORDER), so they are placed on the layout right away; a normal week whose
    # swim slot placed no hard swim is soft from then on and the weeks are laid out again (each round only adds
    # weeks, so it ends)
    # owner's second live test (N1): the same for a quality ride the bike planner finds too small for its slot
    # (an easy ride on a hard day of the layout): once the swims hold, the rides are placed on the layout as the
    # loop below places them, and a normal week whose rides placed fewer quality rides than its slots has the
    # slots it filled from then on (ride_cap), so the day it could not fill goes back to the run's or the
    # swim's quality session. A week where no other sport's quality session takes that day keeps its slot (the
    # day stays the rides', for an easy ride, as before). Each week is capped at most once per placed count and
    # given back at most once, so it ends. A cap or a slot given back moves the week's hard days, and so the
    # hard-day spacing the next week's layout starts from: where that leaves a later week no layout, the caps go
    # back to those of the last layout that held (good) and stay so (frozen), instead of failing a plan the
    # first layout fit (fuzz, after N1: a triathlon week given back its second quality ride after the week
    # before moved its long swim onto Sunday)
    planners = new_planners()
    swims_placed = False
    ride_cap: Dict[dt.date, int] = {}
    ride_slots: Dict[dt.date, int] = {}   # the slots the first layout gave the weeks ride_cap holds
    ride_kept: Set[dt.date] = set()        # weeks whose cap gave no other sport a quality session
    pending: Dict[dt.date, int] = {}       # weeks capped last round: the other sports' quality slots before
    short_before: Dict[dt.date, float] = {}  # capped weeks: their ride time short of target before the cap
    good: Optional[Tuple[Dict[dt.date, int], Dict[dt.date, int], Set[dt.date]]] = None
    frozen = False

    def others(lay: MultiLayout, start: dt.date) -> int:
        return sum(int(n) for sp, n in lay.week_quality.get(start, {}).items() if sp != "bike")

    while True:
        try:
            layout = lay_out()
        except pe.PlanError:
            if good is None:   # no cap changed since a layout held: the plan fails as it did before N1
                raise
            cap, slots, kept = good
            good = None
            ride_cap.clear()
            ride_cap.update(cap)
            ride_slots.clear()
            ride_slots.update(slots)
            ride_kept.clear()
            ride_kept.update(kept)
            frozen = True
            pending = {}
            short_before = {}
            planners = new_planners()
            swims_placed = False
            continue
        if "run" in planners and len(planners) > 1:
            _run_room(layout, grid, planners["run"].inputs, snap, rules)
        useless = [d for d, before in pending.items() if others(layout, d) <= before]
        pending = {}
        if useless:
            good = (dict(ride_cap), dict(ride_slots), set(ride_kept))
            for d in useless:
                ride_cap.pop(d, None)
                ride_slots.pop(d, None)
                ride_kept.add(d)
            planners = new_planners()
            swims_placed = False
            continue
        swim_p = planners.get("swim")
        if swim_p is not None and "swim" in soft_q:
            swim_p.plan(layout, snap, born)
            swims_placed = True
            flat = _flat_swim_weeks(layout, swim_p) - soft_q["swim"]
            if flat:
                soft_q["swim"] |= flat
                planners = new_planners()
                swims_placed = False
                continue
        bike_p = planners.get("bike")
        if bike_p is None or len(planners) < 2 or frozen or not ride_caps \
                or not any(q.get("bike") for q in layout.week_quality.values()):
            break
        taken, done = copy.deepcopy(layout.taken), set(layout.done)
        probe: List[pe.FixedSession] = []
        if swims_placed and swim_p is not None:
            mine_swims = [s for s in swim_p.sessions() if s.role not in ("race", "b_race")]
            layout.record("swim", mine_swims)
            probe = _own_fixed(mine_swims, swim_p.minutes)
        bike_p.plan(layout, dataclasses.replace(snap, fixed=tuple(snap.fixed) + tuple(probe)), born)
        layout.taken, layout.done = taken, done
        # re-review of N1: a cap that leaves the week's rides short of what they rode with the slot (the freed
        # day was the rides' only room for their easy ride) is given back too: each week grows from what was
        # planned, so the lost easy ride stalled the whole bike build
        short_now = _ride_short(bike_p)
        costly = [d for d, before in short_before.items()
                  if d in ride_cap and short_now.get(d, before) > before + 0.5 * float(pb.RULES["easy_min_s"])]
        if costly:
            good = (dict(ride_cap), dict(ride_slots), set(ride_kept))
            for d in costly:
                ride_cap.pop(d, None)
                ride_slots.pop(d, None)
                short_before.pop(d, None)
                ride_kept.add(d)
            planners = new_planners()
            swims_placed = False
            continue
        too_small = {d: n for d, n in _small_ride_weeks(layout, bike_p).items()
                     if d not in ride_kept and n < ride_cap.get(d, 99)}
        if not too_small:
            break
        good = (dict(ride_cap), dict(ride_slots), set(ride_kept))
        for d, n in too_small.items():
            pending[d] = others(layout, d)
            short_before.setdefault(d, short_now.get(d, 0.0))
            ride_slots.setdefault(d, int(layout.week_quality[d]["bike"]))
            ride_cap[d] = n
        planners = new_planners()
        swims_placed = False
    layout.size_capped["bike"] = dict(ride_slots)
    if ride_slots:
        warnings.append({"id": "quality_too_small", "dates": sorted(d.isoformat() for d in ride_slots), "detail": (
            f"{len(ride_slots)} week(s) plan fewer quality rides than their week layout first gave them: the "
            f"week's ride time is too small for its long ride and another quality ride (it would be an easy ride), "
            f"so that day is no hard day and the other sports' quality sessions may take it")})
    for sport, days in sorted(layout.long_dropped.items()):
        warnings.append({"id": "long_dropped", "dates": days, "detail": (
            f"{len(days)} week(s) without a long {sport} session: with the calendar's sessions no week layout fit "
            f"one")})
    for sport, days in sorted(layout.b_long_dropped.items()):
        warnings.append({"id": "long_dropped", "dates": days, "detail": (
            f"{len(days)} B race week(s) without a long {sport} session: no day outside the B race's days fit one "
            f"with one hard session a day and the hard-day spacing")})
    for sport, days in sorted(layout.partial_long_dropped.items()):
        warnings.append({"id": "long_dropped", "dates": days, "detail": (
            f"this week has no long {sport} session: the days left after today hold no day for it with one hard "
            f"session a day and the hard-day spacing")})
    warnings.extend(_partial_out(layout, planners))
    for sport, days in sorted(layout.partial_reduced.items()):
        warnings.append({"id": "quality_reduced", "dates": days, "detail": (
            f"this week plans fewer {sport} quality sessions: the days left after today hold no day for them "
            f"with one hard session a day and the hard-day spacing")})
    for sport, days in sorted(layout.blocked_long_dropped.items()):
        warnings.append({"id": "long_dropped", "dates": days, "detail": (
            f"{len(days)} week(s) with blocked dates without a long {sport} session: the days left hold no day for "
            f"it with one hard session a day and the hard-day spacing")})
    for sport, days in sorted(layout.blocked_reduced.items()):
        warnings.append({"id": "quality_reduced", "dates": days, "detail": (
            f"{len(days)} week(s) with blocked dates plan fewer {sport} quality sessions: the days left hold no "
            f"day for them with one hard session a day and the hard-day spacing")})
    for sport, days in sorted(layout.blocked_out_long.items()):
        warnings.append({"id": "long_dropped", "dates": days, "detail": (
            f"{len(days)} week(s) without a long {sport} session: every {sport} day of the week is a blocked date")})
    for sport, days in sorted(layout.blocked_out_reduced.items()):
        warnings.append({"id": "quality_reduced", "dates": days, "detail": (
            f"{len(days)} week(s) without {pe.a_an(sport)} quality session: every {sport} day of the week is a blocked "
            f"date")})
    warnings.extend(_support_long_dropped(layout))
    for sport, days in sorted(layout.tight_long_dropped.items()):
        warnings.append({"id": "long_dropped", "dates": days, "detail": (
            f"{len(days)} week(s) without a long {sport} session: on the plan's days no week layout fit every long "
            f"session with one hard session a day and the hard-day spacing")})
    for sport, days in sorted(layout.moved.items()):
        warnings.append({"id": "long_day_moved", "dates": days, "detail": (
            f"{len(days)} week(s) have the long {sport} session on another day than the one asked: no week layout "
            f"fit it there with one hard session a day and the hard-day spacing")})
    warnings.extend(_layout_warnings(layout, inputs))
    mp = MultiPlan(inputs, snap, rules, planners, layout, preset_name)
    mp.warnings, mp.assumptions = warnings, assumptions
    mp.windows, mp.grid = list(windows), list(grid)
    own: List[pe.FixedSession] = []
    for sport, p in planners.items():
        cur = dataclasses.replace(snap, fixed=tuple(snap.fixed) + tuple(own))
        if sport == "run":
            cur = _run_snapshot(cur, _run_rules(rules), warnings)
        if not (sport == "swim" and swims_placed):   # the swims, first, are placed on this layout already
            p.plan(layout, cur, born)
        mine = [s for s in p.sessions() if s.role not in ("race", "b_race")]
        layout.record(sport, mine)
        own += _own_fixed(mine, p.minutes)
        if sport == "bike" and layout.brick_min:
            for start, minutes in sorted(layout.brick_min.items()):
                lay = layout.layouts[start]
                day = start + dt.timedelta(days=int(lay.brick_day or 0))
                # the run off the week's long ride only: a ride rule 7 made easy (after a B race) takes none, as
                # its day's pair with the long run (long_pair) holds only for the long ride
                if any(s.date == day and s.sport == "bike" and s.role == "long" for s in mine):
                    mp.bricks.append(_brick_session(day, minutes))
            layout.record("brick", [])
            for b in mp.bricks:
                layout.taken.setdefault(b.date, {})["run"] = 1
            own += _own_fixed(mp.bricks, lambda s: float(pb.ride_seconds(s)) / 60.0)
        _check_grid(grid, p.weeks)
    _recount_given_reduced(layout, planners)
    _take_race(mp)
    # 1.2: one session per B race (each planner it shapes placed its own; the merged weeks show this one)
    week_days = {d for p in planners.values() for w in p.weeks if not w.history for d in w.days()}
    mp.b_sessions = [pe.Session(pe.session_key(bw.race.date, "b"), bw.race.date, "b_race", pe.Meters(0.0), (),
                                bw.race.kind) for bw in windows if bw.race.date in week_days]
    # the brick runs' km at the run planner's easy pace
    run_p = planners.get("run")
    for b in mp.bricks:
        speed = run_p.run_ctx.paces.mid("easy") if isinstance(run_p, RunPlanner) else None
        b.distance = pe.Meters(round(float(speed or pe.FALLBACK_JOG_MPS) * pb.ride_seconds(b), 0))
    if mp.bricks and not (isinstance(run_p, RunPlanner) and run_p.run_ctx.paces.mid("easy")):
        assumptions.append(brick_pace_assumption())   # 1.2.0 app test: a fallback speed is named
    # rule 12 over every sport
    first_p = next(iter(planners.values()))
    assert first_p.ctx is not None
    mp.model = pe.load_model(snap, first_p.ctx, "multi")
    for sport in planners:
        if mp.model.lpm and sport not in mp.model.lpm and "all" in mp.model.lpm:
            warnings.append({"id": "load_rate_fallback", "dates": [], "detail": (
                f"no recorded {sport} with a Garmin training load: planned {sport} sessions count at the all-sport "
                f"load per minute")})
    mp.combined_cap(grid)
    if inputs.overrides:
        apply_overrides(mp)
    run_p = planners.get("run")
    if isinstance(run_p, RunPlanner) and run_p.run_ctx.windows:
        pe.b_notes(run_p.weeks, run_p.run_ctx)   # rule 7's notes after a half-distance triathlon B race
    answer = multi_answer(mp, grid, anchored, born)
    if ride_slots:
        # re-review of N1: a cap moves the week's hard days, and the other sports' planners can lose volume to
        # the new layout (a run whose long run moved left the week's easy run under its minimum, and each week
        # grows from what was planned: a bike race's runs fell from 310 to 115 km). The caps stay only when they
        # cost no sport its volume (_caps_cost_volume)
        plain = _build_combined(inputs, snap, rules, born=born, history=history, ride_caps=False)
        if _caps_cost_volume(answer, plain):
            return plain
    return answer


def _take_race(mp: "MultiPlan") -> None:
    """The race (mp.race): the race sport's own session; a triathlon's one session of every leg. The other
    planners' race sessions leave their weeks."""
    inputs = mp.inputs
    for sport, p in mp.planners.items():
        for w in p.weeks:
            races = [s for s in w.sessions if s.role == "race"]
            for s in races:
                if inputs.sport == "tri" or sport != inputs.sport:
                    w.sessions.remove(s)
                else:
                    mp.race = s
    if inputs.sport == "tri":
        legs = tri_legs(inputs)
        d = inputs.race_date
        steps = (pe.Step("interval", "distance", float(legs.swim_m), "race"),
                 pe.Step("interval", "distance", float(legs.bike_m), "race"),
                 pe.Step("interval", "distance", float(legs.run_m), "race"))
        mp.race = pe.Session(pe.session_key(d, "race"), d, "race",
                             pe.Meters(float(legs.swim_m) + float(legs.bike_m) + float(legs.run_m)), steps,
                             sport="tri")


def brick_pace_assumption() -> Dict[str, Any]:
    """The assumption a plan whose brick runs' km come from the fallback jog pace (no easy band: no lactate
    threshold speed) carries, naming that pace."""
    return {"id": "brick_pace_assumed", "detail": f"brick runs' km at {pe.pace_text(float(pe.FALLBACK_JOG_MPS))}/km, "
                                                  f"an assumed pace (no lactate threshold speed for a run pace band)"}


def _check_grid(grid: Sequence[pe.Week], weeks: Sequence[pe.Week]) -> None:
    starts = [w.start for w in weeks if w.kind != "week0"]
    want = [w.start for w in grid if w.kind != "week0"]
    if starts != want:   # pragma: no cover - every planner builds the same skeleton
        raise pe.PlanError("multisport: the sports' week grids differ")


# --- the answer ----------------------------------------------------------------------------------------------------

def merged_weeks(mp: MultiPlan, grid: Sequence[pe.Week]) -> List[pe.Week]:
    """Every week of the plan with every sport's sessions (and the bricks and the race), one pe.Week per grid week
    (week 0 too when any planner has one): the run planner's km fields, the other sports' SportWeeks."""
    starts = sorted({w.start for p in mp.planners.values() for w in p.weeks})
    out: List[pe.Week] = []
    for start in starts:
        src = {sport: p for sport, p in mp.planners.items()}
        weeks = {sport: next((w for w in p.weeks if w.start == start), None) for sport, p in src.items()}
        # the week's phase and kind: the runs' (else the rides', else the swims'); a sport whose own grid differs
        # (its own B races, D5) says so in its "sports" entry (_week_json)
        ref = next(w for sport in SPORT_ORDER for w in [weeks.get(sport)] if w is not None)
        mw = pe.Week(ref.number, start, ref.phase, ref.kind)
        run_w = weeks.get("run")
        if run_w is not None:
            mw.target, mw.long_target, mw.base = run_w.target, run_w.long_target, run_w.base
        sessions: List[pe.Session] = []
        for sport, w in weeks.items():
            if w is None:
                continue
            sessions += [s for s in w.sessions if s.sport == sport and s.role not in ("race", "b_race")]
            if sport != "run" and sport in w.volumes:
                mw.volumes[sport] = w.volumes[sport]
        sessions += [b for b in mp.bricks + mp.b_sessions if start <= b.date <= start + dt.timedelta(days=6)]
        if mp.race is not None and start <= mp.race.date <= start + dt.timedelta(days=6):
            sessions.append(mp.race)
        order = {slot: i for i, slot in enumerate(plan_sports.SESSION_SLOTS)}
        mw.sessions = sorted(sessions, key=lambda s: (s.date, order.get(s.key.split("-", 1)[1], 9), s.key))
        out.append(mw)
    return out


def _session_json(mp: MultiPlan, s: pe.Session) -> Dict[str, Any]:
    if s.role == "race" and s.sport == "tri":
        legs = tri_legs(mp.inputs)
        return {"key": s.key, "date": s.date.isoformat(), "weekday": pe.WEEKDAYS[s.date.weekday()], "role": "race",
                "km": pe.km(s.distance), "minutes": None, "pace": None, "hard_or_long": True,
                "structure": f"triathlon: {plan_tri.legs_text(legs)}", "steps": [], "sport": "tri"}
    if s.key.endswith("-brick"):
        out = mp.planners["run"].session_json(s) if "run" in mp.planners else {}
        out["brick"] = True
        return out
    if s.role == "b_race":   # 1.2: as every single-sport plan shows a B race (its kind as the structure)
        return {"key": s.key, "date": s.date.isoformat(), "weekday": pe.WEEKDAYS[s.date.weekday()], "role": s.role,
                "km": 0.0, "minutes": None, "pace": None, "hard_or_long": True, "structure": s.note, "steps": []}
    return mp.planner_of(s).session_json(s)


def _week_json(mp: MultiPlan, w: pe.Week) -> Dict[str, Any]:
    run = mp.planners.get("run")
    runs = [s for s in w.sessions if s.counts and s.sport == "run" and not s.key.endswith("-brick")]
    longs = [float(s.distance) for s in runs if s.role == "long"]
    sports: Dict[str, Any] = {}
    for sport in ("bike", "swim"):
        p = mp.planners.get(sport)
        if p is None:
            continue
        pw = next((x for x in p.weeks if x.start == w.start), None)
        if pw is not None:
            sports[sport] = p.week_block(pw)
            if pw.kind != w.kind:   # 1.2: its own grid (a B race that shapes this sport only, D5)
                sports[sport]["kind"] = pw.kind
    out: Dict[str, Any] = {"week": w.number, "start": w.start.isoformat(), "end": w.end.isoformat(),
                           "phase": w.phase, "kind": w.kind,
                           "target_km": pe.km(w.target) if run is not None else 0.0,
                           "planned_km": pe.shown_km(runs) if run is not None else 0.0,
                           "long_km": pe.km(max(longs)) if longs else None}
    bricks = [s for s in w.sessions if s.key.endswith("-brick")]
    if bricks:
        # app test 8e: the brick runs' km as shown, beside planned_km, which leaves them out (a brick run counts
        # toward load, not toward the runs' weekly km); only in a week with a brick, so other weeks keep their bytes
        out["brick_km"] = pe.shown_km(bricks)
    if sports:
        out["sports"] = sports
    out["sessions"] = [_session_json(mp, s) for s in w.sessions]
    return out


def multi_summary(mp: MultiPlan, merged: Sequence[pe.Week]) -> Dict[str, Any]:
    real = [w for w in merged if w.kind != "week0"]
    by_sport: Dict[str, Any] = {}
    for sport in SPORT_ORDER:
        p = mp.planners.get(sport)
        if p is None:
            continue
        mine = [s for w in real for s in w.sessions if s.sport == sport and s.counts and s not in mp.bricks]
        hard = [s for s in mine if s.hard_or_long]
        blocks = [p.week_block(w) for w in p.weeks if w.kind != "week0"]
        planned = [b["planned"] for b in blocks if b["planned"] is not None]
        longs = [b["long"] for b in blocks if b["long"] is not None]
        by_sport[sport] = {"unit": blocks[0]["unit"] if blocks else None, "sessions": len(mine),
                           "hard_or_long": len(hard), "peak": max(planned, default=None),
                           "peak_long": max(longs, default=None)}
    if mp.bricks:
        by_sport["brick"] = {"sessions": len([b for b in mp.bricks if any(b in w.sessions for w in real)])}
    run = by_sport.get("run")
    return {"peak_km": run["peak"] if run else None, "peak_long_km": run["peak_long"] if run else None,
            "weeks": float(len(real)), "by_sport": by_sport}


def _recorded_km0(snap: pe.Snapshot, rules: Mapping[str, Any]) -> float:
    """The recorded runs' km a week (the mean of the last km0_weeks), 0 without runs: a multisport plan's run
    planner starts a new runner at MULTI_RULES run_start_m (_run_snapshot), which feasibility does not count."""
    recent = list(snap.week_m)[-int(rules["km0_weeks"]):]
    return float(pe.km(sum(recent) / len(recent))) if recent else 0.0


def sport_feasibility(mp: MultiPlan, sport: str, n_weeks: int, by_sport: Mapping[str, Any]) -> Dict[str, Any]:
    """One planned sport's own planner feasibility on its share of the multisport plan (1.2.0 live test A1, B5):
    the run planner's (plan_engine.feasibility: weeks, start, peak, long run, the goal against the threshold and
    Garmin's prediction, the corrected goal), the bike planner's (feasibility above) or the swim planner's
    (plan_swim.feasibility), on its race (the A race, or a triathlon's leg) and the peak week and longest session
    the plan places."""
    p = mp.planners[sport]
    mine = by_sport.get(sport) or {}
    peak, long_ = mine.get("peak"), mine.get("peak_long")
    if isinstance(p, RunPlanner):
        ctx = p.run_ctx
        return pe.feasibility(p.inputs, ctx.snapshot, n_weeks, peak, float(long_ or 0.0),
                              _recorded_km0(mp.snap, ctx.rules), ctx.rules)
    if isinstance(p, BikePlanner):
        return feasibility(p.bp, n_weeks, float(peak or 0.0) * 60.0, float(long_ or 0.0) * 60.0)
    assert isinstance(p, SwimPlanner)
    return plan_swim.feasibility(p.inputs, n_weeks, p.parts.start.v0_raw, peak, float(long_ or 0.0), p.parts.setup,
                                 p.parts.ctx.rules)


LONG_CHECKS = ("long_run_km", "long_ride_min", "long_swim_m")


def held_peak_check(mp: MultiPlan, sport: str, c: Dict[str, Any]) -> Dict[str, Any]:
    """1.2.0 final review V1: a triathlon leg's swim or run peak check whose limit (2.5 x the swim leg, the run
    planner's peak for the run's distance) is above the ceiling the preset's own share of its peak week holds
    the sport at: the limit is that ceiling, a peak at it less each session's 100 m rounding counting as
    reached, as the ride's peak check is held to its ceiling (feasibility above). Before, a 70.3 whose swim the
    preset held at 4000 m failed a 4750 m check it could never pass, and was "ambitious" for its own cap. The
    check's detail says what holds it. A ceiling the sport's history holds (1.3 x its biggest week) keeps the
    leg's limit: that is the athlete's volume, not the preset's design."""
    if c["id"] not in ("peak_m", "peak_km") or sport not in mp.layout.share_held or c.get("value") is None:
        return c
    p = mp.planners[sport]
    if isinstance(p, SwimPlanner):
        ceiling, n_days = float(p.parts.start.ceiling), len(set(p.inputs.swim_days) - set(p.inputs.rest_days))
        limit: float = int(round(ceiling))
        unit = "m"
    elif isinstance(p, RunPlanner):
        ceiling, n_days = float(pe.plan_ceiling(p.run_ctx)[0]), len(set(p.inputs.run_days) - set(p.inputs.rest_days))
        limit = pe.km(ceiling)
        unit = "km"
    else:   # pragma: no cover - the ride's peak check holds itself to its ceiling
        return c
    if limit >= float(c["limit"]):
        return c
    slack = 100.0 * max(1, n_days)
    reached = float(c["value"]) * (1.0 if unit == "m" else 1000.0) >= ceiling - slack - 1e-6
    note = mp.layout.ceiling_notes.get(sport, f"the {mp.preset} preset's {sport} share of its peak week")
    return {**c, "ok": reached, "limit": limit,
            "detail": f"the planned peak is held at {limit} {unit} by {note}, under the leg's {c['limit']} {unit}"}


def tri_long_ride_need_s(mp: MultiPlan) -> Optional[float]:
    """What a triathlon's bike leg needs of the long ride (long_short_of_race and the feasibility's
    long_ride_min read the same): the leg's estimated duration, at most the preset's longest ride. None
    without a preset, a bike planner or the leg's duration."""
    bike_p = mp.planners.get("bike")
    if mp.preset is None or not isinstance(bike_p, BikePlanner) or not bike_p.bp.event_s:
        return None
    return min(float(bike_p.bp.event_s), float(MULTI_RULES["tri_long_ride_s"][mp.preset]))


LONG_CHECK_OF = {"bike": "long_ride_min", "swim": "long_swim_m", "run": "long_run_km"}


def tri_long_limit(mp: MultiPlan, sport: str) -> Optional[Tuple[float, str]]:
    """(limit, its text) a triathlon leg's longest long session needs, in seconds for the ride and metres for the
    swim and run: the higher of long_of_race_warn x what the leg needs (the ride: the leg's estimated duration,
    at most the preset's longest ride; the swim: the leg, at most the swim planner's longest swim; the run: the
    leg, at most the run planner's longest run) and the sport's own feasibility limit for the leg (the ride:
    0.6 x the leg's estimated duration; the swim: 0.8 x the leg; the run: the smallest long run of the leg's
    distance, min_long_km). long_short_of_race and the feasibility's long check (tri_long_check) both read it.
    Before the owner's second live test the ride had two bases; before the Claude-app test (5d) the run did: a
    fictional full's 27.5 km longest run failed long_run_km (the marathon's 28 km) while long_short_of_race (0.8 x 32 km =
    25.6 km) said nothing. None without a preset, the sport's planner or the leg's size."""
    p = mp.planners.get(sport)
    if mp.preset is None or p is None:
        return None
    share = float(MULTI_RULES["long_of_race_warn"])
    legs = tri_legs(mp.inputs)
    if isinstance(p, BikePlanner):
        need = tri_long_ride_need_s(mp)
        event_s = p.bp.event_s
        if need is None or not event_s:
            return None
        own = float(pb.RULES["feasibility"]["min_long_of_event"]) * float(event_s)
        if share * need >= own - EPS_S:
            return share * need, (f"{share:g} x what the race's bike leg needs ({pb.minutes(need)} min: the leg's "
                                  f"estimated duration, at most the {mp.preset} preset's longest ride)")
        return own, (f"{pb.minutes(own)} min, {float(pb.RULES['feasibility']['min_long_of_event']):g} x the bike "
                     f"leg's estimated duration ({pb.minutes(float(event_s))} min)")
    if isinstance(p, SwimPlanner):
        sr = plan_swim.swim_rules(mp.rules)
        need = min(float(legs.swim_m), float(sr["long_max_m"]))
        own = float(legs.swim_m) * float(sr["feasibility"]["min_long_of_race"])
        if share * need >= own - 1.0:
            return share * need, f"{share:g} x what the race's swim leg needs ({int(need)} m)"
        return own, f"{int(own)} m, {float(sr['feasibility']['min_long_of_race']):g} x the swim leg"
    if isinstance(p, RunPlanner):
        ctx = p.run_ctx
        need = min(float(legs.run_m), float(pe.max_long_m(ctx)))
        dist = ctx.inputs.rules_distance
        own = float(ctx.rules["feasibility"][dist]["min_long_km"]) * 1000.0
        if share * need >= own - 1.0:
            return share * need, f"{share:g} x what the race's run leg needs ({pe.km(need)} km)"
        name = {"5k": "a 5K", "10k": "a 10K", "half": "a half marathon", "marathon": "a marathon"}.get(dist, dist)
        return own, (f"{pe.km(own)} km, the smallest long run of {name} (the run leg, {pe.km(float(legs.run_m))} "
                     f"km)")
    return None


def tri_long_check(mp: MultiPlan, sport: str, c: Dict[str, Any]) -> Dict[str, Any]:
    """A triathlon leg's feasibility long check (long_ride_min, long_swim_m, long_run_km) on tri_long_limit, the
    basis long_short_of_race reads, so the two always agree (a failed check has the warning naming the sport, and
    the reverse); the detail names the limit when it is not the sport's own."""
    lim = tri_long_limit(mp, sport)
    if c["id"] != LONG_CHECK_OF.get(sport) or lim is None or c.get("value") is None:
        return c
    limit, text = lim
    if sport == "bike":
        shown: float = pb.minutes(limit)
        value = float(c["value"]) * 60.0
        ok = value >= limit - EPS_S
    elif sport == "swim":
        shown = int(round(limit))
        ok = float(c["value"]) >= limit - 1.0
    else:
        shown = pe.km(limit)
        ok = float(c["value"]) * 1000.0 >= limit - 1.0
    if shown == c["limit"] and ok == c["ok"]:
        return c
    return {**c, "ok": ok, "limit": shown, "detail": f"{text}, as long_short_of_race reads it"}


def multi_feasibility(mp: MultiPlan, n_weeks: int, by_sport: Mapping[str, Any]) -> Dict[str, Any]:
    """A multisport plan's feasibility. A race of one sport with other sports planned (1.2.0 live test A1): that
    sport's own planner feasibility, its checks (each with "sport"), verdict and corrected goal, as a plan of that
    sport alone (before, the plan said "feasible" with no checks, whatever the goal). A triathlon (B5): the
    preset's minimum weeks (fail), then each leg's start, peak week and longest session against the leg as its
    sport's planner checks them, all at warn level (the plan shares one week between three sports; before, the
    weeks were all it checked: a full on a few hours of riding a week and a longest swim about half the leg was
    "feasible"). A new sport is a warning (base_min)."""
    checks: List[Dict[str, Any]] = []
    missing: List[str] = []
    corrected: Optional[int] = None
    if mp.preset is not None:
        need = int(MULTI_RULES["min_weeks"][mp.preset])
        checks.append({"id": "weeks", "level": "fail", "ok": n_weeks >= need, "value": n_weeks, "limit": need})
        for sport in plan_tri.TRI_SPORTS:
            if sport not in mp.planners:
                continue
            own = sport_feasibility(mp, sport, n_weeks, by_sport)
            # a leg whose planner never plans a long session (a sprint's swim: no_long) has no long check
            skip = {"weeks"} | (set(LONG_CHECKS) if sport in mp.layout.no_long else set())
            checks += [{**tri_long_check(mp, sport, held_peak_check(mp, sport, c)), "level": "warn", "sport": sport}
                       for c in own["checks"] if c["id"] not in skip]
            missing += list(own["missing"])
    elif mp.inputs.sport in mp.planners:
        sport = mp.inputs.sport
        own = sport_feasibility(mp, sport, n_weeks, by_sport)
        checks += [{**c, "sport": sport} for c in own["checks"]]
        missing += list(own["missing"])
        corrected = own["corrected_goal_s"]
    for w in mp.warnings:
        if w["id"] == "sport_new":
            checks.append({"id": "base_min", "level": "warn", "ok": False, "value": None, "limit": None})
            break
    failed = [c for c in checks if not c["ok"]]
    verdict = "unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible"
    return {"verdict": verdict, "checks": checks, "corrected_goal_s": corrected,
            "corrected_goal": pe.hms(corrected) if corrected else None, "missing": missing}


def multi_race_block(mp: MultiPlan) -> Dict[str, Any]:
    i = mp.inputs
    out: Dict[str, Any] = {"date": i.race_date.isoformat(), "sport": i.sport, "distance": i.race_distance}
    if i.sport == "tri":
        legs = tri_legs(i)
        out.update(preset=mp.preset, legs=plan_tri.legs_json(legs))
        est = next((a for a in mp.assumptions if a["id"] == "race_estimate"), None)
        out["event_minutes"] = est["minutes"] if est else None
    elif i.distance_m is not None:
        out["distance_km"] = round(float(i.distance_m) / 1000.0, 3)
    out["goal_time"] = pe.hms(i.goal_time_s) if i.goal_time_s else None
    out["plan_sports"] = [s for s in SPORT_ORDER if s in i.sports]
    return out


def multi_acwr(mp: MultiPlan, merged: Sequence[pe.Week]) -> Dict[str, Any]:
    model = mp.model
    a = mp.rules["acwr"]
    rules_echo = {k: a[k] for k in sorted(a)}
    if model is None:   # pragma: no cover - build_combined always builds one
        return {"enforced": False, "rules": rules_echo}
    ratios = mp.ratios()
    top = max(ratios, key=lambda x: (x[1], -x[0].toordinal()), default=None)
    over = [d for d, r in ratios if r > float(a["max"]) + 1e-9]
    cuts: List[Dict[str, Any]] = []
    for sport, p in mp.planners.items():
        for w in p.weeks:
            if not w.acwr_ops or w.acwr_first is None:
                continue
            parts = []
            for key in sorted(w.acwr_ops, key=lambda k: (w.acwr_ops[k][3], k)):
                role, was, now, day = w.acwr_ops[key]
                # coach review C12: a run's km as the sessions and a runs-only plan give them (it printed metres)
                unit = "min" if sport == "bike" else "km" if sport == "run" else "m"
                shown = [pb.minutes(x) if sport == "bike" else pe.km(x) if sport == "run" else int(round(x))
                         for x in (was, now)]
                parts.append(f"{sport} {role} {day.isoformat()} {shown[0]} -> {shown[1]} {unit}")
            cuts.append({"week": w.number, "sport": sport, "date": w.acwr_first[0].isoformat(),
                         "ratio": round(w.acwr_first[1], 2), "detail": ", ".join(parts)})
            mp.warnings.append({"id": "acwr_cut", "dates": [w.start.isoformat()], "detail": (
                f"week {w.number}: {', '.join(parts)}: the planned acute:chronic ratio reached "
                f"{round(w.acwr_first[1], 2)} on {w.acwr_first[0].isoformat()} (limit {a['max']})")})
    model.cuts = cuts
    if model.enforced:
        unplanned = pe.acwr_unplanned_warning([(d, r) for d, r in ratios if r > float(a["max"]) + 1e-9],
                                              [d for d in over if mp.planned_near(d)], a["max"], "session",
                                              pe.has_race(mp.rules))
        if unplanned is not None:
            mp.warnings.append(unplanned)
    if model.enforced and mp.held:
        # F8: the text names what the combined cap never cuts (a quality swim, a normal week's long session), so
        # "nothing left to cut" beside an uncut session is not read as a cut forgotten (a strides run is cut since
        # the owner's Claude-app test, 4, as in a plan of runs only)
        mp.warnings.append({"id": "acwr_floor", "dates": [d.isoformat() for d, _r in mp.held], "detail": (
            f"the planned acute:chronic ratio stays above {a['max']} (up to {round(max(r for _d, r in mp.held), 2)}) "
            f"with nothing left to cut (easy sessions at their floors, run and ride quality at its fewest reps, a "
            f"reduced week's long sessions at their floors, every sport's week not under "
            f"{a['min_keep_of_target']} x its target; the cap of a plan of several sports never cuts a quality "
            f"swim or a normal week's long session)"
            + pe.acwr_calendar_clause(mp.snap.fixed, (d for d, _r in mp.held), int(a["acute_days"])))})
    elif not model.enforced:
        mp.warnings.append({"id": "acwr_not_enforced", "dates": [], "detail": str(model.reason)})
        if over:
            mp.warnings.append({"id": "acwr_high", "dates": [d.isoformat() for d in over], "detail": (
                f"the planned acute:chronic ratio passes {a['max']} on {len(over)} days (up to "
                f"{round(top[1], 2) if top else None}); not enforced")})
    return {"enforced": model.enforced, "reason": model.reason, "rules": rules_echo,
            "load_per_min": {k: round(v, 3) for k, v in model.lpm.items()}, "checks": model.checks,
            "b_races": pe.b_race_loads(mp.windows, model, mp.rules), "cuts": cuts,
            "planned_max": {"ratio": round(top[1], 2), "date": top[0].isoformat()} if top else None,
            "days_over": len(over), "held": [{"date": d.isoformat(), "ratio": round(r, 2)} for d, r in mp.held]}


def _long_pairs(i: pe.PlanInputs, planned: Sequence[pe.Session], cal: Mapping[dt.date, Sequence[pe.FixedSession]]
                ) -> Set[Tuple[dt.date, dt.date]]:
    """A triathlon's (day, next day) pairs that hold the long ride (its brick run with it) and the long run, each
    day's only hard sessions, with no hard calendar session or race there: plan_tri's long_pair, the one
    exception to D5 and the brick rule."""
    if not long_pair_allowed(i):
        return set()
    hard: Dict[dt.date, List[pe.Session]] = {}
    for s in planned:
        if s.hard_or_long:
            hard.setdefault(s.date, []).append(s)

    def only(day: dt.date, sport: str) -> bool:
        xs = hard.get(day, [])
        longs = [s for s in xs if s.role == "long" and s.sport == sport and not s.key.endswith("-brick")]
        bricks = [s for s in xs if s.key.endswith("-brick")]
        return (len(longs) == 1 and len(xs) == 1 + (len(bricks) if sport == "bike" else 0)
                and day != i.race_date and not any(f.hard or f.long for f in cal.get(day, ())))

    one = dt.timedelta(days=1)
    out: Set[Tuple[dt.date, dt.date]] = set()
    # the long run the day before the long ride only when the athlete chose those days (run_first_given: a
    # triathlon's; never a fitness plan's)
    run_first = ({x for x in (i.long_ride_day, i.brick_day) if x is not None} & {i.long_run_day + 1}
                 if i.sport == "tri" else set())
    for d in sorted(hard):   # the long ride, then the long run the day after: never the other way round
        if only(d, "bike") and only(d + one, "run"):
            out.add((d, d + one))
        elif run_first and d.weekday() == i.long_run_day and only(d, "run") and only(d + one, "bike"):
            out.add((d, d + one))
    return out


def _swim_shared(planned: Sequence[pe.Session], day: dt.date, bricks: Set[dt.date]) -> bool:
    """A day whose two hard sessions are a long swim and one bike or run quality session (plan_tri's
    swim_share: the other D5 group, the day's two sessions), with no brick that day."""
    hard = [s for s in planned if s.date == day and s.hard_or_long]
    return day not in bricks and plan_tri._swim_share_pair(
        [(s.sport, "long" if s.role == "long" else "quality") for s in hard])


# the quality roles of each sport (quality_said), and the warnings that say why a week has none of them
QUALITY_OF = {"run": frozenset(pe.QUALITY_ROLES), "bike": frozenset(pb.QUALITY_ROLES),
              "swim": frozenset(plan_swim.QUALITY_SWIMS)}
QUALITY_GONE_WARNINGS = {
    "run": frozenset({"quality_too_small", "brick_run_quality", "q1_dropped", "q2_dropped", "q1_to_strides",
                      "quality_dropped", "quality_dropped_easy_share"}),
    "bike": frozenset({"quality_too_small", "quality_dropped"}),
    "swim": frozenset({"swim_quality_dropped", "swim_quality_downgraded", "volume_capped"})}


def _says_quality_gone(x: Mapping[str, Any], sport: str) -> bool:
    """Warning x says why a week has no `sport` quality session (quality_said): the sport's own ids (the run's and
    the rides' quality_too_small and quality_dropped told apart by their text), quality_reduced naming the sport, the load cap."""
    wid, detail = str(x.get("id")), str(x.get("detail"))
    if wid in ("acwr_cut", "acwr_floor") or (wid == "quality_reduced" and f" {sport} " in detail):
        return True
    if wid == "calendar_volume":   # C1: the calendar's sessions of the sport leave the week too small for it
        return detail.startswith(f"the {pe.CALENDAR_NOUN[sport]}") and (
            "places no" in detail or "too small" in detail or "they leave" in detail)
    if wid not in QUALITY_GONE_WARNINGS[sport]:
        return False
    if wid in ("quality_too_small", "quality_dropped"):
        return ("ride" in detail) == (sport == "bike")
    if wid == "volume_capped":   # a week without swims (plan_swim.fill_week), not swims held at a cap
        return "no swim this week" in detail
    return True


def _edited_days(mp: MultiPlan, sport: str) -> Set[dt.date]:
    """The days an applied rest or easy override (the athlete's own edit, in overrides.applied) took `sport`'s
    session of: the override's sport, or every sport when it names none; and the days of a week an applied
    cap_week_km of `sport` capped."""
    out: Set[dt.date] = set()
    for o in mp.applied_overrides:
        if o.kind == "cap_week_km" and o.week_start is not None:
            # a week the athlete capped (km for the runs, minutes for the rides, m for the swims) may hold no
            # quality session of that sport: the edit says why (a sprint's run week capped at 3.4 km had none)
            if sport in override_sports(mp, o)[0]:
                out |= {o.week_start + dt.timedelta(days=k) for k in range(7)}
            continue
        if o.kind not in ("rest", "easy") or o.sport not in (None, sport):
            continue
        day = o.date
        if day is None and len(o.key) >= 8 and o.key[:8].isdigit():
            day = dt.date(int(o.key[:4]), int(o.key[4:6]), int(o.key[6:8]))
        if day is not None:
            out.add(day)
    return out


def quality_said(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]
                 ) -> Dict[str, Any]:
    """The plan-wide rule quality_said (1.2.0 app test): a normal build or peak week without a quality session of
    a sport the plan gives quality sessions to is said: a warning dated in the week (QUALITY_GONE_WARNINGS), the
    layout's brick week or reduced week, a hard calendar session of that sport or a B race in the week. A
    triathlon's brick weeks lost their run quality with no word before. A week where an applied rest or easy
    override took a session of the sport is said by that override (overrides.applied)."""
    layout = mp.layout
    problems: List[str] = []
    for sport in SPORT_ORDER:
        if sport not in mp.planners:
            continue
        roles = QUALITY_OF[sport]
        edited = _edited_days(mp, sport)
        said = {str(d) for x in warnings if _says_quality_gone(x, sport) for d in x.get("dates") or []}
        if not any(s.sport == sport and s.role in roles for w in merged for s in w.sessions):
            continue   # no quality asked of the sport (bike_quality 0, a sport left easy)
        for w in merged:
            own = layout.week_of(sport, w)   # the sport's own grid week (its B weeks)
            if w.history or own.kind != "normal" or own.phase not in ("build", "peak"):
                continue
            if any(s.sport == sport and s.role in roles for s in w.sessions):
                continue
            days = [d.isoformat() for d in w.days()]
            if (any(d in said for d in days)
                    or (sport == "run" and w.start.isoformat() in layout.brick_weeks)
                    or any(d in layout.reduced.get(sport, ()) for d in days)
                    or any(d in layout.blocked_reduced.get(sport, ()) for d in days)
                    or any(d in layout.blocked_out_reduced.get(sport, ()) for d in days)
                    or any(d in edited for d in w.days())
                    or any(f.sport == sport and f.hard and not f.own for d in w.days()
                           for f in mp.snap.fixed if f.date == d)
                    or any(b.date in w.days() for b in mp.inputs.b_races)):
                continue
            problems.append(f"week {w.number}: no {sport} quality session and no warning says why")
    return {"id": "quality_said", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def _long_min(sport: str, rules: Mapping[str, Any]) -> float:
    """The shortest long session a sport's planner places (its long target under it plans none, rule 3)."""
    if sport == "run":
        return float(rules["easy_min_km"]) * 1000.0
    if sport == "bike":
        return float(pb.RULES["easy_min_s"])
    return float(plan_swim.swim_rules(rules)["long_min_m"])


def _own_week(mp: MultiPlan, sport: str, start: dt.date) -> Optional[pe.Week]:
    return next((w for w in mp.planners[sport].weeks if w.start == start), None)


def _long_small(mp: MultiPlan, sport: str, w: pe.Week) -> bool:
    """A week of `sport` with no long session by its own rule 3 (pe.long_rule_small on the sport's own week)."""
    own = _own_week(mp, sport, w.start)
    return own is None or pe.long_rule_small(own, sport, _long_min(sport, mp.rules))


def _week_exempt(mp: MultiPlan, sport: str, w: pe.Week, edited: Set[dt.date]) -> bool:
    """A week whose missing long or quality session of `sport` its own facts say why: an edit of the athlete's
    (applied or given), a blocked date, a B race, a long or hard calendar session of the sport."""
    days = w.days()
    return (any(d in edited for d in days) or pe.edited_week(w, mp.inputs.overrides, sport)
            or any(d in mp.inputs.blocked_dates for d in days) or any(b.date in days for b in mp.inputs.b_races)
            or any(f.sport == sport and (f.long or f.hard) and not f.own for f in mp.snap.fixed
                   if w.start <= f.date <= w.end))


def multi_long_said(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]
                    ) -> Dict[str, Any]:
    """long_said (pe.long_said) over every sport of a multisport plan: a normal or deload week (on the sport's own
    grid) of a sport with long sessions holds one, or a warning dated in the week says why. A sport the layout
    plans no long session for (a sprint's swim) has none to say; a week the layout dropped the long session of
    says so in its long_dropped warning; a B race, a blocked date, a long or hard calendar session of the sport
    and the athlete's edits of the week say why too."""
    problems: List[str] = []
    for sport in SPORT_ORDER:
        if sport not in mp.planners or sport in mp.layout.no_long:
            continue
        edited = _edited_days(mp, sport)

        def kind_of(w: pe.Week, sport: str = sport) -> str:
            return mp.layout.week_of(sport, w).kind

        def small(w: pe.Week, sport: str = sport) -> bool:
            return _long_small(mp, sport, w)

        def exempt(w: pe.Week, sport: str = sport, edited: Set[dt.date] = edited) -> bool:
            return _week_exempt(mp, sport, w, edited)

        res = pe.long_said([w for w in merged if w.kind != "week0"], warnings, sport, kind_of=kind_of, small=small,
                           exempt=exempt)
        problems += [f"{sport}: {x}" for x in res["problems"]]
    return {"id": "long_said", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def _hard_quality_of(s: pe.Session) -> bool:
    """A session that fills a quality slot of the layout: a hard quality run (not strides), a quality ride, a
    threshold or interval swim (not a technique swim)."""
    if s.sport == "run":
        return s.role in QUALITY_OF["run"] and pe.hard_quality(s.role) and not s.key.endswith("-brick")
    return s.role in QUALITY_OF.get(s.sport, frozenset())


def slot_unused(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]
                ) -> Dict[str, Any]:
    """slot_unused (owner's Claude-app test, 5.1): every long or quality slot the week layout gives a sport in a
    normal or deload week (the sport's own grid) is filled by that sport's planner, or a warning dated in the week
    says why (pe.says_long_gone, _says_quality_gone). A half with rides kept two hard run days in a base week of
    one threshold run, so its long ride and quality ride had no day, and the run planner left the second day to
    an easy run: every check passed, as nothing placed broke a rule. A week too small for a long session by the
    sport's rule 3, a week whose quality swim is a technique swim (no slot needed) or no hard swim (soft_quality),
    and the facts _week_exempt names need no word. A rebuild's current week (open after today) is not checked."""
    lay = mp.layout
    problems: List[str] = []
    for sport in SPORT_ORDER:
        if sport not in mp.planners:
            continue
        edited = _edited_days(mp, sport)
        said_long = {d for x in warnings if pe.says_long_gone(x, sport) for d in x.get("dates") or []}
        said_q = {d for x in warnings if _says_quality_gone(x, sport) for d in x.get("dates") or []}
        for w in merged:
            layout = lay.layouts.get(w.start)
            if layout is None or w.history or w.start <= lay.opens_after \
                    or lay.week_of(sport, w).kind not in ("normal", "deload"):
                continue
            days = {d.isoformat() for d in w.days()}
            mine = [s for s in w.sessions if s.sport == sport and s.role not in ("race", "b_race")]
            exempt = _week_exempt(mp, sport, w, edited)
            if sport in layout.long_days and sport not in lay.no_long \
                    and not any(s.role == "long" and not s.key.endswith("-brick") for s in mine) \
                    and not days & said_long and not exempt and not _long_small(mp, sport, w):
                problems.append(f"week {w.number}: the layout's long {sport} slot holds no long {sport} session and "
                                f"no warning says why")
            slots = len(layout.quality_days.get(sport, ()))
            got = sum(1 for s in mine if _hard_quality_of(s))
            if got < slots and not days & said_q and not exempt \
                    and w.start not in lay.technique_weeks.get(sport, ()) \
                    and w.start not in lay.soft_quality.get(sport, ()):
                problems.append(f"week {w.number}: {slots - got} of the layout's {slots} {sport} quality slot(s) "
                                f"hold no quality session and no warning says why")
    return {"id": "slot_unused", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def long_short_of_race(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """long_short_of_race (1.2.0 live test B4): in a triathlon, a sport whose longest long session of the normal
    weeks is under long_of_race_warn x what its leg needs (the ride: the leg's estimated duration, at most the
    preset's longest ride; the swim: the leg, at most the swim planner's longest swim; the run: the leg, at most
    the run planner's longest run) says so and what held it. A full whose longest swim was about half its 3.8 km
    leg said nothing before. A sport without long sessions by its rules (a sprint's swim) is not checked, nor a
    plan with no normal week left to plan (1.2.0 final review V2-5: a sprint 10 days out, week 0 and the race
    week, said its longest sessions were "none" and blamed the long-session share and the weekly caps; the
    feasibility's weeks check says what is short there)."""
    if mp.preset is None or not any(w.kind == "normal" and not w.history for w in merged):
        return []
    out: List[Dict[str, Any]] = []

    def peak_long(sport: str) -> float:
        return max((pb.ride_seconds(s) if sport == "bike" else float(s.distance) for w in merged
                    if w.kind == "normal" and not w.history for s in w.sessions
                    if s.sport == sport and s.role == "long"), default=0.0)

    def say(sport: str, have: str, limit: str, why: str) -> None:
        out.append({"id": "long_short_of_race", "dates": [], "detail": (
            f"the plan's longest {sport} session ({have}) is under {limit}: {why}")})

    bike_p, swim_p, run_p = mp.planners.get("bike"), mp.planners.get("swim"), mp.planners.get("run")
    # 5d (owner's Claude-app test): each sport's limit is the one its feasibility long check reads (tri_long_limit)
    if isinstance(bike_p, BikePlanner):
        bp = bike_p.bp
        lim = tri_long_limit(mp, "bike")
        have = peak_long("bike")
        if lim is not None and have < lim[0] - EPS_S:
            say("bike", f"{pb.minutes(have)} min" if have else "none", lim[1], (
                f"a long ride is at most {float(pb.RULES['long_event_share']):g} of its week, and the weekly ride "
                f"time at most {pb.minutes(bp.ceiling)} min ({bp.ceiling_note or 'your ride history'})"))
    if isinstance(swim_p, SwimPlanner) and "swim" not in mp.layout.no_long:
        start = swim_p.parts.start
        sr = plan_swim.swim_rules(mp.rules)
        lim = tri_long_limit(mp, "swim")
        have = peak_long("swim")
        if lim is not None and have < lim[0] - 1.0:
            say("swim", f"{int(have)} m" if have else "none", lim[1], (
                f"a long swim is at most {float(sr['long_share']):g} of its week or your longest recent swim "
                f"({int(start.longest)} m), and the weekly swim volume at most {int(start.ceiling)} m"
                + (f" ({mp.layout.ceiling_notes['swim']})" if "swim" in mp.layout.ceiling_notes else "")))
    if isinstance(run_p, RunPlanner):
        ctx = run_p.run_ctx
        lim = tri_long_limit(mp, "run")
        have = peak_long("run")
        ceiling, _biggest = pe.plan_ceiling(ctx)
        if lim is not None and have < lim[0] - 1.0:
            # C4 (1.2.2): the cap that holds a triathlon's long run is max(long_share, tri_long_share_max) x the
            # week (pe.long_room), over the history floor too; the text named long_share "or your longest recent
            # run", a run the plan's long runs never get near
            share = (f"{max(ctx.inputs.long_share, ctx.long_share_max):g} of its week" if ctx.long_share_max
                     is not None else f"{ctx.inputs.long_share:g} of its week or your longest recent run "
                                      f"({pe.km(ctx.longest)} km)")
            say("run", f"{pe.km(have)} km" if have else "none", lim[1], (
                f"a long run is at most {share}, and the weekly km at most {pe.km(ceiling)} km"
                + (f" ({mp.layout.ceiling_notes['run']})" if "run" in mp.layout.ceiling_notes else "")))
    return out


# the warnings that say a week was too small for a sport's quality session (quality_not_kept)
QUALITY_SIZE_WARNINGS = {
    "run": frozenset({"quality_too_small", "quality_dropped", "quality_dropped_easy_share", "q1_to_strides"}),
    "bike": frozenset({"quality_too_small", "quality_dropped"}),
    "swim": frozenset({"swim_quality_downgraded", "swim_quality_dropped"})}
QUALITY_NOUN = {"run": "quality runs", "bike": "quality rides", "swim": "quality swims"}
# why a week planned fewer quality sessions (quality_not_kept), in this order, from the week's own warnings
QUALITY_WHY = (("small", "is too small for the session"), ("open_day", "has no open day for it"),
               ("easy_share", "would have under 80% of its time easy with it"),
               ("hard_apart", "keeps its hard days apart"))


def _quality_why(x: Mapping[str, Any]) -> str:
    """The reason warning x gives for a quality session a week does not hold (a key of QUALITY_WHY). App test
    6i: quality_not_kept said "too small" for every week, beside swim weeks whose warning said "no open swim day"."""
    wid, detail = str(x.get("id")), str(x.get("detail"))
    if (wid == "swim_quality_dropped" and "no open swim day" in detail) or \
            (wid == "quality_dropped" and "on the week layout's day" in detail):
        return "open_day"
    if wid == "quality_dropped_easy_share" or (wid == "quality_dropped" and "easy" in detail):
        return "easy_share"
    if wid == "q1_to_strides":
        return "hard_apart"
    return "small"


def quality_not_kept(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]
                     ) -> List[Dict[str, Any]]:
    """quality_not_kept (1.2.0 live test B3): a quality count the athlete gave (quality_given) is kept by the
    week layout, but each sport's planner may still find a week too small for the session (a ride's
    quality_too_small, a swim's dose cap). Each week said so, but nothing said that the count given was not what
    the plan delivers. One warning per sport given, naming the normal weeks that plan fewer of its quality
    sessions than the layout gave them because of such a size rule."""
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        if sport not in mp.inputs.quality_given or sport not in mp.planners:
            continue
        roles = QUALITY_OF[sport]
        sized: Dict[str, Set[str]] = {}
        for x in warnings:
            if str(x.get("id")) in QUALITY_SIZE_WARNINGS[sport] and _says_quality_gone(x, sport):
                for d in x.get("dates") or []:
                    sized.setdefault(str(d), set()).add(_quality_why(x))
        normal = 0
        weeks: List[str] = []
        why: Set[str] = set()
        for w in merged:
            if w.history or mp.layout.week_of(sport, w).kind != "normal":
                continue
            capped = mp.layout.size_capped.get(sport, {}).get(w.start)
            slots = max(int(mp.layout.week_quality.get(w.start, {}).get(sport, 0)), int(capped or 0))
            if not slots:
                continue
            normal += 1
            got = sum(1 for s in w.sessions if s.sport == sport and s.role in roles)
            said: Set[str] = set().union(*(sized.get(d.isoformat(), set()) for d in w.days()))
            if got < slots and (capped is not None or said):
                weeks.append(w.start.isoformat())
                why |= said | ({"small"} if capped is not None else set())
        if not weeks:
            continue
        n = int(mp.layout.quality.get(sport, 0))
        out.append({"id": "quality_not_kept", "dates": weeks, "detail": (
            f"{QUALITY_FIELDS[sport]} {n} was given, but {len(weeks)} of {normal} normal weeks plan fewer "
            f"{QUALITY_NOUN[sport]}: the week " + " or ".join(text for key, text in QUALITY_WHY if key in why)
            + f" (the {sport} warnings of those weeks say which)"
            + ("; no normal week keeps it" if len(weeks) == normal else ""))})
    return out


def multi_invariants(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """Every rule of a multisport plan, recomputed from the sessions: each sport's own loop ("<sport>.<id>"),
    then the plan-wide ones."""
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        if sport in mp.planners:
            out += mp.planners[sport].invariants()

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    i = mp.inputs
    sessions = [s for w in merged for s in w.sessions if not s.history]
    planned = [s for s in sessions if s.role not in ("race", "b_race")]
    cal: Dict[dt.date, List[pe.FixedSession]] = {}
    for f in mp.snap.fixed:
        if not f.own:
            cal.setdefault(f.date, []).append(f)
    b_tri: Set[dt.date] = set()
    for bw in mp.windows:   # 1.2: a B race counts as a hard calendar session of its day (a triathlon: a brick)
        b = bw.race
        tri = b.kind not in plan_sports.SPORTS
        cal.setdefault(b.date, []).append(pe.FixedSession(b.date, "bike" if tri else b.kind, True))
        if tri:
            b_tri.add(b.date)
    per_sport: Dict[Tuple[dt.date, str], int] = {}
    keys: Dict[str, int] = {}
    for s in sessions:
        keys[s.key] = keys.get(s.key, 0) + 1
    for s in planned:
        sport = s.sport
        per_sport[(s.date, sport)] = per_sport.get((s.date, sport), 0) + 1
    add("one_session_per_sport_per_day",
        [f"{d.isoformat()}: {n} {sp} sessions" for (d, sp), n in sorted(per_sport.items()) if n > 1]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys.items()) if n > 1])
    days = sorted({s.date for s in planned})
    count = {d: sum(1 for s in planned if s.date == d) + len(cal.get(d, ())) for d in days}
    add("max_sessions_per_day", [f"{d.isoformat()}: {n} sessions" for d, n in count.items() if n > 2])
    bricks = {s.date for s in planned if s.key.endswith("-brick")}
    hard_days: Dict[dt.date, int] = {}
    for s in planned:
        if s.hard_or_long:
            hard_days[s.date] = hard_days.get(s.date, 0) + 1
    one_hard = []
    for d, n in sorted(hard_days.items()):
        n += sum(1 for f in cal.get(d, ()) if f.hard or f.long)
        if n > 1 and not (n == 2 and _swim_shared(planned, d, bricks)):
            one_hard.append(f"{d.isoformat()}: {n} hard sessions")
    add("one_hard_per_day", one_hard)
    shape: List[str] = []
    for w in merged:
        cap = plan_tri.brick_cap(w.phase, mp.preset) if mp.preset is not None and w.kind == "normal" else 0
        items = [(s.date, s.key.split("-", 1)[1], (pb.ride_seconds(s) / 60.0 if s.key.endswith("-brick") else 0.0))
                 for s in w.sessions if s.role not in ("race", "b_race")]
        shape += plan_tri.brick_problems(items, float(cap))
    add("brick_shape", shape)
    runs: Dict[dt.date, int] = {}
    for s in planned:
        if s.sport == "run":
            runs[s.date] = runs.get(s.date, 0) + 1
    add("one_run_per_day", [f"{d.isoformat()}: {n} runs" for d, n in sorted(runs.items()) if n > 1])
    add("slot_matches_sport", [f"{s.key}: {pe.a_an(s.sport)} session in the {s.key.split('-', 1)[1]} slot" for s in sessions
                               if plan_sports.sport_of_slot(s.key.split("-", 1)[1]) not in (None, s.sport)])
    # D5 and the brick rule, with the calendar's hard sessions and the race
    land: Set[dt.date] = set()
    water: Set[dt.date] = set()
    any_hard: Set[dt.date] = set()
    mine: Set[dt.date] = set()
    for s in planned:
        if s.hard_or_long:
            mine.add(s.date)
            any_hard.add(s.date)
            (water if s.sport == "swim" else land).add(s.date)
    land |= bricks
    any_hard |= bricks
    mine |= bricks
    for d, fs in cal.items():
        for f in fs:
            if f.hard or f.long:
                any_hard.add(d)
                if f.sport == "swim":
                    water.add(d)
                elif f.sport in ("run", "bike"):
                    land.add(d)
    race_land = i.sport != "swim"
    (land if race_land else water).add(i.race_date)
    any_hard.add(i.race_date)
    if i.sport == "tri":
        bricks = bricks | {i.race_date}
    bricks = bricks | b_tri
    adj: List[str] = []
    one = dt.timedelta(days=1)
    pairs = _long_pairs(i, planned, cal)
    for group, name in ((land, "hard run or bike days"), (water, "hard swims")):
        for d in sorted(group):
            if d + one in group and (d in mine or d + one in mine) and (d, d + one) not in pairs:
                adj.append(f"{d.isoformat()} and {(d + one).isoformat()}: {name} adjacent")
    for d in sorted(bricks):
        for near in (d - one, d + one):
            if near in any_hard and (near in mine or d in mine) and (min(d, near), max(d, near)) not in pairs:
                first, second = (d, near) if d < near else (near, d)
                adj.append(f"{first.isoformat()} and {second.isoformat()}: a hard session next to a brick")
    add("no_adjacent_hard", sorted(set(adj)))
    out.append(hard_days_in_a_row(mp, merged))
    add("rest_days", [f"{s.date.isoformat()}: a session on a rest day or blocked date" for s in planned
                      if s.date.weekday() in i.rest_days or s.date in i.blocked_dates])
    if mp.windows:   # 1.2: checked when the plan has B races (a plan without keeps its list)
        add("b_race_day", [f"{s.date.isoformat()}: {pe.a_an(s.sport)} session on the day of {pe.a_an(bw.race.kind)} B race"
                           for bw in mp.windows for s in planned
                           if s.date == bw.race.date and pe.b_race_blocks(bw.race.kind, s.sport)])
    model = mp.model
    if model is None or not model.enforced:
        out.append({"id": "acwr_cap", "ok": True, "not_enforced": True,
                    "detail": f"not enforced: {model.reason if model is not None else None}"})
    else:
        limit = float(mp.rules["acwr"]["max"])
        held = {d for d, _r in mp.held}
        bad = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r in mp.ratios()
               if r > limit + 1e-9 and d not in held and mp.planned_near(d)]   # F8: the others acwr_unplanned
        add("acwr_cap", bad)
        if mp.held:
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r in mp.held]
    # D-cal (1.2.0 app test 1.5): a long calendar session of a sport is the week's long session of it (classified
    # long; the size rule is each planner's)
    add("calendar_counted", pe.calendar_counted_problems([w for w in merged if w.kind != "week0"], mp.snap.fixed))
    return out


def _run_km(s: pe.Session) -> float:
    return pe.km(s.distance)


_LONG_SHOWN = {"run": _run_km, pb.SPORT: _ride_min}


def _volume_after_passes(mp: MultiPlan, p: SportPlanner) -> None:
    """pe.volume_after_passes for one sport's planner of a plan of several sports: its volume_capped warnings go on
    with the week's final numbers after the combined load cap's cuts and the edits (app test 6b)."""
    assert p.ctx is not None
    weeks = _planner_weeks(p)
    placed = pe.placed_of(p.sport, p.measure)

    def say(w: pe.Week) -> str:
        block = p.week_block(w)
        return f"{block['planned']} of {block['target']} {block['unit']}"

    pe.volume_after_passes(p.ctx.warnings, weeks, p.sport, placed, mp.before_edits.get(p.sport, {}), say, 1.0)
    if p.sport in _LONG_SHOWN:   # b_race_capped's held long run or ride, after the same passes
        pe.held_after_passes(p.ctx.warnings, weeks, p.sport, _LONG_SHOWN[p.sport], mp.before_long.get(p.sport, {}))
def hard_days_in_a_row(mp: MultiPlan, merged: Sequence[pe.Week]) -> Dict[str, Any]:
    """hard_days_in_a_row (owner's Claude-app test, D-hard): no more than MULTI_RULES max_hard_days_in_a_row days
    in a row hold a hard or long session of any sport (a planned one, a brick, a hard or long calendar session,
    the race, a B race), unless the layout found none without such a run there (MultiLayout.hard_relaxed, said
    in the warning hard_days_relaxed). A run of calendar days alone is not the plan's: one counts when it holds
    a planned hard session. Among the plan-wide rules, so an override that makes such a run is refused."""
    limit = int(MULTI_RULES["max_hard_days_in_a_row"])
    planned = [s for w in merged for s in w.sessions if not s.history and s.role not in ("race", "b_race")]
    mine = {s.date for s in planned if s.hard_or_long or s.key.endswith("-brick")}
    hard = set(mine) | {f.date for f in mp.snap.fixed if not f.own and (f.hard or f.long)}
    hard |= {mp.inputs.race_date} | {bw.race.date for bw in mp.windows}
    said = {d.isoformat() for r in mp.layout.hard_relaxed for d in r}
    if not mine:
        return {"id": "hard_days_in_a_row", "ok": True, "detail": "", "problems": []}
    first = min(hard)
    problems = [f"{(first + dt.timedelta(days=a)).isoformat()} to {(first + dt.timedelta(days=b)).isoformat()}: "
                f"{b - a + 1} hard days in a row"
                for a, b in plan_tri.hard_runs([(d - first).days for d in hard], [(d - first).days for d in mine],
                                               limit)
                if not all((first + dt.timedelta(days=k)).isoformat() in said for k in range(a, b + 1))]
    return {"id": "hard_days_in_a_row", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def long_held_warnings(mp: MultiPlan) -> List[Dict[str, Any]]:
    """D-long (owner's Claude-app test): each sport's long_held (pe.long_held) on its own weeks as planned, with
    the fixed limits of its long session: the run's (pe.run_long_limits), the ride's cap, twice a triathlon's
    bike leg and the longest recent ride, the swim's cap and the longest recent swim."""
    out: List[Dict[str, Any]] = []
    least = int(pe.RULES["long_held_weeks"])
    for sport in SPORT_ORDER:
        p = mp.planners.get(sport)
        if p is None:
            continue
        weeks = [w for w in _planner_weeks(p) if not w.history]
        if isinstance(p, RunPlanner):
            held = pe.long_held(weeks, "run", "km", lambda v: f"{pe.km(v)} km", p.measure,
                                lambda w: float(w.target), pe.run_long_limits(p.run_ctx), least, 100.0)
            share = pe.long_share_warning(weeks, p.run_ctx)
            if share is not None:
                out.append(share)
        elif isinstance(p, BikePlanner):
            held = bike_long_held(p.bp, weeks)
        elif isinstance(p, SwimPlanner):
            held = plan_swim.long_held(p.parts.ctx, p.parts.start, weeks)
        else:   # pragma: no cover (the three planners)
            held = None
        if held is not None:
            out.append(held)
    return out


def support_ramp(mp: MultiPlan) -> List[Dict[str, Any]]:
    """Rules v5 (C7): support_ramp for each supporting sport (planned beside another sport's race; a triathlon has
    none) whose biggest normal week's target is support_ramp_warn x its start or more: the sport builds to the
    ceiling of a race of its own while the race's sport builds too, and nothing said so (a half marathon with
    rides took the rides to about 1.6 x the rider's weekly time, an easy ride on every run day). Report only: the
    weeks do not change."""
    i = mp.inputs
    # a fitness plan (1.2.2) has no race and no supporting sport: each sport grows to the share of the hours the
    # athlete asked for, and the plan's own texts say so (assumption fitness_split, peak_capped, target_beyond_block)
    if i.sport == "tri" or i.goal != "race":
        return []
    out: List[Dict[str, Any]] = []
    race_noun = {"run": "runs", "bike": "rides", "swim": "swims"}[i.sport]
    for sport in SPORT_ORDER:
        p = mp.planners.get(sport)
        if p is None or sport == i.sport:
            continue
        basis = p.basis()
        start = float(basis.get("km0_m" if sport == "run" else "v0_s" if sport == "bike" else "v0_m") or 0.0)
        weeks = [w for w in p.weeks if w.kind == "normal" and not w.history]
        if start <= 0 or not weeks:
            continue
        top = max(weeks, key=lambda w: (p.target(w), -w.number))
        if p.target(top) < float(MULTI_RULES["support_ramp_warn"]) * start:
            continue
        noun = pe.CALENDAR_NOUN[sport]
        block = p.week_block(top)
        out.append({"id": "support_ramp", "dates": [top.start.isoformat()], "detail": (
            f"the {noun}s grow from {pe.calendar_volume_text(sport, start)} a week to {block['target']} "
            f"{block['unit']} (week {top.number}), {round(p.target(top) / start, 1)} x your recent weeks, while the "
            f"{race_noun} build to their own peak: a sport planned beside the race's own follows the rules of a "
            f"race of its own. To keep your {noun}s as they are, leave {sport} out of plan_sports: the plan then "
            f"works around the {noun}s on your calendar")})
    return out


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


def fewer_run_days(mp: MultiPlan) -> List[Dict[str, Any]]:
    """Rules v5 (owner's decision 4): fewer_run_days for a triathlon's normal and deload weeks whose easy runs,
    split over every free run day, would be under tri_easy_min_km and are fewer, longer runs of the same km
    (plan_engine._easy_run_count). One warning names the weeks. The long run, the quality run and a brick run are
    not its to change, and a week whose km fit no smaller number of runs under the easy cap keeps its runs and
    is not named."""
    p = mp.planners.get("run")
    weeks = [w for w in p.weeks if w.easy_runs_fewer and not w.history] if isinstance(p, RunPlanner) else []
    if not weeks:
        return []
    least = float(mp.rules["tri_easy_min_km"])
    return [{"id": "fewer_run_days", "dates": [w.start.isoformat() for w in weeks], "detail": (
        f"{len(weeks)} week(s) plan fewer, longer easy runs than their free run days would hold "
        f"({week_numbers_text([w.number for w in weeks])}): split over every free run day the easy runs would be "
        f"under {least:g} km each, so the same km are on fewer run days; the long run, a quality run and a brick "
        f"run stay as they are")}]


def blocked_runs(mp: MultiPlan) -> List[Dict[str, Any]]:
    """blocked_run_dropped (plan_engine.blocked_run_warning) for the runs of a plan of several sports."""
    p = mp.planners.get("run")
    return pe.blocked_run_warning(p.weeks) if isinstance(p, RunPlanner) else []


def default_long_day_moved(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """App test A (1.2.2): long_day_moved for a triathlon's long ride not on Saturday or long run not on Sunday
    when the athlete gave no day for it (those are the plan's own days: the long ride Saturday, the long run
    Sunday). A day the athlete gave is said from the week layout (build_combined, "the one asked"); a default was
    not, so week 1's long ride on a Sunday, its Saturday taken by the calendar, had no word. Read from the
    sessions as placed: a week without that long session says nothing here."""
    i = mp.inputs
    if i.sport != "tri":
        return _support_long_day_moved(mp, merged)
    usual: Dict[str, int] = {}
    if "bike" in mp.planners and i.long_ride_day is None:
        usual["bike"] = DEFAULT_LONG_RIDE_DAY
    if "run" in mp.planners and i.long_run_day == 6:
        usual["run"] = 6
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        if sport not in usual:
            continue
        days: List[str] = []
        for w in merged:
            if w.history or w.kind == "week0":
                continue
            if sport == "bike" and i.brick_day is not None and w.start in mp.layout.brick_min:
                continue   # a brick week's long ride goes on brick_day, a day the athlete gave
            longs = [s for s in w.sessions if s.sport == sport and s.role == "long" and not s.history
                     and not s.key.endswith("-brick")]
            if longs and longs[0].date.weekday() != usual[sport]:
                days.append(w.start.isoformat())
        if days:
            out.append({"id": "long_day_moved", "dates": days, "detail": (
                f"{len(days)} week(s) have the long {sport} session on another day than its usual one "
                f"({pe.WEEKDAYS[usual[sport]]}): no week layout fit it there with one hard session a day and the "
                f"hard-day spacing, or the day is not open that week")})
    return out


LONG_NOUN = {"run": "long run", "bike": "long ride", "swim": "long swim"}


def _support_long_day_moved(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """1.2.3 app test: default_long_day_moved for a plan of several sports that is no triathlon. A supporting
    sport's long session with no day given (the long ride's usual day Saturday, the long run's and the long
    swim's Sunday) on another day is said, with why: a race plan keeps its long sessions a day apart, so a half
    marathon's long ride is on Tuesday or Thursday beside Sunday's long run, and nothing said so. Not a sport
    whose usual day is the race's (or the fitness plan's lead) sport's own long day, which it never takes, nor a
    week whose usual day is no day of that sport; a week without that long session says nothing. No session
    changes."""
    i = mp.inputs
    usual: Dict[str, int] = {}
    if "bike" in mp.planners and i.long_ride_day is None:
        usual["bike"] = DEFAULT_LONG_RIDE_DAY
    if "run" in mp.planners and i.long_run_day == 6:
        usual["run"] = 6
    if "swim" in mp.planners and i.long_swim_day == 6:
        usual["swim"] = 6
    own_day = mp.layout._preferred_long_day(i.sport) if i.sport in mp.planners else None
    race = i.goal != "fitness"
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        day = usual.get(sport)
        if day is None or sport == i.sport or day == own_day:
            continue
        beside: List[str] = []   # the usual day next to another sport's long session (a race plan's spacing)
        other: List[str] = []
        near_sports: Set[str] = set()
        for w in merged:
            if w.history or w.kind == "week0" or day not in mp.layout._allowed_days(sport, w.start):
                continue
            longs = [s for s in w.sessions if s.role == "long" and not s.history and not s.key.endswith("-brick")]
            mine = [s for s in longs if s.sport == sport]
            if not mine or mine[0].date.weekday() == day:
                continue
            near = {s.sport for s in longs if s.sport != sport and abs(s.date.weekday() - day) == 1}
            near_sports |= near if race else set()
            (beside if race and near else other).append(w.start.isoformat())
        if beside or other:
            out.append(_support_moved_warning(sport, day, beside, other, near_sports))
    return out


def _support_moved_warning(sport: str, day: int, beside: List[str], other: List[str],
                           near: Set[str]) -> Dict[str, Any]:
    """_support_long_day_moved's warning for `sport` (its usual weekday `day`): the weeks `beside` (that day next
    to the long session of a sport of `near`) and `other`."""
    name, noun = pe.WEEKDAYS[day], LONG_NOUN[sport]
    apart = ("a race plan keeps its long sessions a day apart, and that day is next to the week's "
             + " or ".join(LONG_NOUN.get(s, f"long {s} session") for s in SPORT_ORDER if s in near))
    generic = ("no week layout fit it there with one hard session a day and the hard-day spacing, or the day is "
               "not open that week")
    if beside and other:
        why = f"in {len(beside)} of them {apart}; in the others {generic}"
    else:
        why = apart if beside else generic
    days = sorted(beside + other)
    return {"id": "long_day_moved", "dates": days, "detail": (
        f"{len(days)} week(s) have the {noun} on another day than its usual one ({name}): {why}")}


def brick_held(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """D-brick (owner's Claude-app test, 2d): a triathlon whose brick run never reaches its peak (45 min for a
    70.3 and a full, else 30: plan_tri.brick_cap) has the warning brick_held, with the brick weeks it had and how
    the brick run grows. None to say: [] (no preset, no ride or run planned, or the peak reached)."""
    rp = mp.planners.get("run")
    if mp.preset is None or "bike" not in mp.planners or not isinstance(rp, RunPlanner):
        return []
    peak = plan_tri.brick_cap("peak", mp.preset)
    runs = [(w, s) for w in merged if not w.history for s in w.sessions if s.key.endswith("-brick")]
    reached = max((float(pe.session_seconds(s, rp.run_ctx.paces) or 0.0) / 60.0 for _w, s in runs), default=0.0)
    if reached >= peak - 0.5:
        return []
    phases = [w.phase for w, _s in runs]
    long_ = peak > int(plan_tri.RULES["triathlon"]["brick"]["build_max_min"])
    how = ("15 min, +5 a brick week to 30, then +5 every other build week and each peak week to 45" if long_
           else "15 min, +5 a brick week to 30")
    return [{"id": "brick_held", "dates": [w.start.isoformat() for w, _s in runs], "detail": (
        f"the brick run reaches {int(round(reached))} min, not the {peak} min of {pe.a_an(mp.preset)}'s peak: the "
        f"plan has {phases.count('build')} build and {phases.count('peak')} peak week(s) with a brick ({how}; a brick needs "
        f"a build or peak week, the long ride and the long run, and a day the week layout fits it on)"
        if runs else
        f"the plan has no brick: a brick needs a build or peak week, the long ride and the long run, and a day the "
        f"week layout fits it on ({how}, up to {peak} min)")}]


def plan_said(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]
              ) -> List[Dict[str, Any]]:
    """The plan-wide checks that read the answer's warnings: quality_said, long_said, slot_unused."""
    return [quality_said(mp, merged, warnings), multi_long_said(mp, merged, warnings),
            slot_unused(mp, merged, warnings)]


def multi_answer(mp: MultiPlan, grid: Sequence[pe.Week], anchored: bool, born: Optional[dt.date]) -> Dict[str, Any]:
    inputs, snap = mp.inputs, mp.snap
    merged = merged_weeks(mp, grid)
    for p in mp.planners.values():
        if p.ctx is not None:
            _volume_after_passes(mp, p)
            mp.warnings.extend(w for w in p.ctx.warnings if w["id"] != "acwr_not_enforced")
            mp.missing.extend(p.ctx.missing)
    bike_p, swim_p = mp.planners.get("bike"), mp.planners.get("swim")
    if isinstance(bike_p, BikePlanner):
        mp.assumptions += [a for a in bike_p.bp.assumptions if inputs.sport == "bike"]
    if isinstance(swim_p, SwimPlanner):
        mp.assumptions += swim_p.parts.assumptions
    acwr = multi_acwr(mp, merged)
    week_list = [_week_json(mp, w) for w in merged]
    if inputs.sport == "tri":
        est = next((a for a in mp.assumptions if a["id"] == "race_estimate"), None)
        pe.race_sessions_json(week_list, merged, inputs, mp.model, mp.rules, est["minutes"] if est else None, None)
    else:
        run_p = mp.planners.get("run")
        pe.race_sessions_json(week_list, merged, inputs, mp.model, mp.rules,
                              pe.run_race_minutes(inputs, snap, run_p.run_ctx.rules)
                              if inputs.sport == "run" and isinstance(run_p, RunPlanner) else None)
    echo = inputs.echo()
    summ = multi_summary(mp, merged)
    feas = multi_feasibility(mp, len([w for w in merged if w.kind != "week0"]), summ["by_sport"])
    if mp.model is not None and not mp.model.lpm:
        mp.missing.append("training_load")
    elif mp.model is not None and not mp.model.checks:
        mp.missing.append("garmin_load")
    first_ctx = next(p.ctx for p in mp.planners.values() if p.ctx is not None)
    # the overrides the coordinator applied, in order (plan_tools stores only these: _check ctx)
    first_ctx.applied_overrides = list(mp.applied_overrides)
    basis = {"born": (first_ctx.born or snap.today).isoformat(), "sport": inputs.sport,
             "by_sport": {s: p.basis() for s, p in mp.planners.items()}}
    starts = {sport: (p.basis()) for sport, p in mp.planners.items()}
    start: Dict[str, Any] = {}
    if "run" in starts:
        start["km0"] = pe.km(starts["run"]["km0_m"])
    if "bike" in starts:
        start["bike_min0"] = pb.minutes(mp.planners["bike"].bp.v0_recorded)  # type: ignore[attr-defined]
        start["ftp_w"] = snap.ftp_w
    if "swim" in starts:
        start["swim_m0"] = int(round(float(starts["swim"]["v0_raw_m"])))
    plan: Dict[str, Any] = {
        "kind": "training_plan", "rules_version": pe.RULES_VERSION,
        "race": multi_race_block(mp),
        "b_races": pe.b_races_answer(mp.windows),
        "start": start,
        "summary": summ,
        "weeks": week_list,
        "warnings": [],
        "feasibility": feas,
        "missing": sorted(set(mp.missing)),
        "assumptions": mp.assumptions,
        "overrides": {"applied": list(mp.applied), "refused": list(mp.refused)},
        "acwr": acwr,
        "inputs": echo,
        # app test 7e: the quality sessions a week each sport plans from (the layout's count), beside the inputs
        # echo, whose quality_per_week is the run plan's default 2 where a triathlon's preset resolves 1
        "quality_resolved": {sport: int(mp.layout.quality.get(sport, 0)) for sport in SPORT_ORDER
                             if sport in mp.planners},
        "content_hash": pe.content_hash(pe.RULES_VERSION, echo, week_list),
        "_check": {"weeks": merged, "ctx": first_ctx, "multi": mp, "basis": basis,
                   "invariants": lambda _plan, _rules, _as_built: (multi_invariants(mp, merged)
                                                                   + plan_said(mp, merged, _plan["warnings"]))},
    }
    mp.warnings.extend(quality_not_kept(mp, merged, mp.warnings) + long_short_of_race(mp, merged)
                       + long_held_warnings(mp) + brick_held(mp, merged) + support_ramp(mp)
                       + default_long_day_moved(mp, merged) + fewer_run_days(mp) + blocked_runs(mp)
                       + pe.calendar_warnings(snap.fixed, merged, inputs, mp.windows, snap.today))
    pe.drop_unused_band_warnings(merged, mp.warnings)
    plan["warnings"] = pe._dedupe(mp.warnings)
    inv = [{k: v for k, v in x.items() if k != "problems"}
           for x in multi_invariants(mp, merged) + plan_said(mp, merged, plan["warnings"])]
    plan["invariants"] = {"ok": all(x["ok"] for x in inv), "failed": [x for x in inv if not x["ok"]],
                          "checked": [x["id"] for x in inv if not x.get("not_enforced")],
                          "not_enforced": [{"id": x["id"], "detail": x["detail"]} for x in inv
                                           if x.get("not_enforced")],
                          "held": [{"id": x["id"], "days": len(x["held"]),
                                    "detail": "above the limit with nothing left to cut: " + "; ".join(x["held"][:5])}
                                   for x in inv if x.get("held")]}
    plan["what_if"] = []
    del anchored, born
    return plan


# --- overrides in a multisport plan (1.2) --------------------------------------------------------------------------
#
# The same eight kinds as a single-sport plan, each routed to the planner of its sport (plan_engine.apply_overrides
# for the runs, plan_sport_overrides for the rides and swims) with that planner's own checks and unit (km, minutes,
# m). Then the plan-wide rules (multi_invariants: two sessions and one hard session a day, D5, the bricks, the B
# races, the combined load cap) and every sport's weekly volume and long session: an edit that adds a problem or
# raises any of them is undone and refused, so an override only ever moves a session within its week or reduces.
#
# Its sport: the override's sport; else the session its key names; else its unit (km a run, minutes a ride, m a
# swim); else what the day holds: easy {date} takes the day's hard or long session and cap_long {date} its long
# session (one hard session a day at most, so there is one), cap_km {date} the day's only session; rest {date}
# rests every sport that day (a brick's run with its ride) and swap {date, date_b} swaps every sport's sessions of
# the two days; long_run_day moves the runs' long run. Otherwise (several sports that day, cap_week_km with
# neither sport nor unit) it is refused: sport_required.

UNIT_SPORT: Tuple[Tuple[str, str], ...] = (("km", "run"), ("minutes", "bike"), ("m", "swim"))


def _sessions_on(mp: MultiPlan, day: dt.date) -> List[Tuple[str, pe.Session]]:
    return [(sport, s) for sport, _w, s in mp.all_sessions() if s.date == day and not s.history]


def override_sports(mp: MultiPlan, o: pe.Override) -> Tuple[List[str], Optional[pso.Refusal]]:
    """The sports override `o` edits in multisport plan mp, or why it is refused before any edit."""
    planned = [s for s in SPORT_ORDER if s in mp.planners]
    names = ", ".join(planned)
    if o.sport is not None:
        if o.sport not in mp.planners:
            return [], ("not_for_sport", o.sport, names)
        return [o.sport], None
    if o.key:
        slot = plan_sports.key_slot(o.key)
        if slot == "brick":
            return [], ("brick_session", o.key, "a brick's run goes with its ride: rest {date} rests both")
        races = {mp.inputs.race_date.strftime("%Y%m%d") + "-race"} | {
            b.date.strftime("%Y%m%d") + "-b" for b in mp.inputs.b_races}
        if o.key in races:   # live test A13: the race's own key is no unknown session
            return [], (pe.RACE_SESSION_RULE, o.key, pe.RACE_SESSION_LIMIT)
        sport = plan_sports.SLOT_SPORT.get(slot)
        if sport is None or sport not in mp.planners:
            return [], ("unknown_session", o.key, f"a session key of this plan ({names})")
        return [sport], None
    race_days = {mp.inputs.race_date} | {b.date for b in mp.inputs.b_races}
    for day in ([o.date] if o.kind in ("easy", "cap_km", "cap_long", "rest") else
                [o.date, o.date_b] if o.kind == "swap" else []):
        if day in race_days and not any(s.role not in ("race", "b_race") for _sport, s in _sessions_on(mp, day)):
            # 1.2.0 final review V2-2: a day that holds the A race or a B race and no other session of the plan is
            # the race's day (race_session), as in a plan of one sport, not an unknown session. App test 6h: a
            # rest or a swap there too (it was refused no_session_that_day, "run, bike, swim", beside the race)
            return [], (pe.RACE_SESSION_RULE, day.isoformat(), pe.RACE_SESSION_LIMIT)
    units = [sport for name, sport in UNIT_SPORT if getattr(o, name) is not None]
    if units:
        return ([units[0]], None) if units[0] in mp.planners else ([], ("not_for_sport", units[0], names))
    if o.kind == "long_run_day":
        return (["run"], None) if "run" in mp.planners else ([], ("sport_required", None, names))
    if o.kind in ("rest", "swap"):
        days = [d for d in (o.date, o.date_b) if d is not None]
        if not days or (o.kind == "swap" and (len(days) < 2 or o.date == o.date_b)):
            return planned[:1], None   # its planner refuses it (date_required, two_dates_required)
        busy = {sport for d in days for sport, _s in _sessions_on(mp, d)}
        sports = [s for s in planned if s in busy]
        if not sports and not any(b.date in days for b in mp.bricks):
            return [], (("no_session_that_day", days[0].isoformat(), names) if o.kind == "rest"
                        else ("nothing_to_swap", None, None))
        return sports, None
    if o.kind in ("easy", "cap_km", "cap_long") and o.date is not None:
        here = [(sport, s) for sport, s in _sessions_on(mp, o.date) if s.role not in ("race", "b_race")]
        if not here:
            return [], ("unknown_session", o.date.isoformat(), f"a day with a session of this plan ({names})")
        if o.kind == "easy":
            hits = sorted({sport for sport, s in here if s.hard_or_long})
        elif o.kind == "cap_long":
            hits = sorted({sport for sport, s in here if s.role == "long"})
        else:
            hits = []
        if len(hits) == 1:
            return hits, None
        if len({sport for sport, _s in here}) == 1:
            return [here[0][0]], None
        return [], ("sport_required", o.date.isoformat(),
                    f"the sport of the session ({', '.join(sorted({sport for sport, _s in here}))} that day)")
    if o.kind == "cap_week_km":
        return [], ("sport_required", None, "sport, or km (runs), minutes (rides) or m (swims)")
    return [], ("unknown_session", o.key or None, f"a session key of this plan ({names})")


def _planner_weeks(p: SportPlanner) -> List[pe.Week]:
    return p.parts.weeks if isinstance(p, SwimPlanner) else p.weeks


def _apply_sport(p: SportPlanner, o: pe.Override) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Override `o` on one sport's planner, by that sport's own rules (applied, refused)."""
    ctx = p.ctx
    assert ctx is not None
    saved = ctx.inputs
    ctx.inputs = dataclasses.replace(saved, overrides=(o,))
    try:
        if isinstance(p, RunPlanner):
            return pe.apply_overrides(p.weeks, p.run_ctx, relaxed=False)
        if isinstance(p, BikePlanner):
            return pso.apply(p.weeks, p.bp.ctx, bike_ops(p.bp), relaxed=False)
        assert isinstance(p, SwimPlanner)
        return pso.apply(p.parts.weeks, p.parts.ctx, plan_swim.swim_ops(p.parts.ctx, p.parts.start), relaxed=False)
    finally:
        ctx.inputs = saved


def _relaxed_of(p: SportPlanner) -> Tuple[Set[Tuple[str, str]], float]:
    """One sport's override_relaxed problems on the plan as it is (plan_engine.relaxed_set, plan_sport_overrides.
    relaxed_set) and its easy share."""
    if isinstance(p, RunPlanner):
        return pe.relaxed_set(p.weeks, p.run_ctx), float(p.run_ctx.rules["easy_share_min"])
    if isinstance(p, BikePlanner):
        ops = bike_ops(p.bp)
    else:
        assert isinstance(p, SwimPlanner)
        ops = plan_swim.swim_ops(p.parts.ctx, p.parts.start)
    return pso.relaxed_set(_planner_weeks(p), ops), ops.easy_share_min


def _save(mp: MultiPlan) -> Dict[str, Any]:
    weeks = []
    for p in mp.planners.values():
        for w in _planner_weeks(p):
            weeks.append((w, copy.deepcopy(w.sessions), w.acwr_from, w.acwr_held, copy.deepcopy(w.acwr_ops),
                          w.acwr_first))
    ctxs = [(p.ctx, dict(p.ctx.cap_as), dict(p.ctx.cap_ghosts), len(p.ctx.warnings), list(p.ctx.applied_overrides))
            for p in mp.planners.values() if p.ctx is not None]
    return {"weeks": weeks, "ctxs": ctxs, "bricks": list(mp.bricks), "ghosts": list(mp.brick_ghosts),
            "held": list(mp.held)}


def _restore(mp: MultiPlan, saved: Mapping[str, Any]) -> None:
    for w, sessions, a_from, a_held, a_ops, a_first in saved["weeks"]:
        w.sessions, w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = sessions, a_from, a_held, a_ops, a_first
    for ctx, cap_as, ghosts, n_warn, applied in saved["ctxs"]:
        ctx.cap_as, ctx.cap_ghosts, ctx.applied_overrides = cap_as, ghosts, applied
        del ctx.warnings[n_warn:]
    mp.bricks, mp.brick_ghosts, mp.held = saved["bricks"], saved["ghosts"], saved["held"]


def _plan_problems(mp: MultiPlan) -> Set[Tuple[str, str]]:
    """(rule, problem) of every failing rule of the plan as it stands, and each day the load cap holds."""
    inv = multi_invariants(mp, merged_weeks(mp, mp.grid))
    out = {(i["id"], str(p)) for i in inv if not i["ok"] for p in (i.get("problems") or [i["detail"]])}
    return out | {("acwr_cap", f"{d.isoformat()}: above the limit with nothing left to cut") for d, _r in mp.held}


def _volumes(mp: MultiPlan) -> Dict[Tuple[str, dt.date, str], float]:
    """Each sport's planned volume and longest long session per week (its unit), and each week's brick minutes."""
    out: Dict[Tuple[str, dt.date, str], float] = {}
    for sport, p in mp.planners.items():
        for w in p.weeks:
            mine = [s for s in w.sessions if s.sport == sport and s.counts and not s.history]
            out[(sport, w.start, "week")] = math.fsum(p.measure(s) for s in mine)
            out[(sport, w.start, "long")] = max((p.measure(s) for s in mine if s.role == "long"), default=0.0)
    for b in mp.bricks:
        key = ("brick", pe.monday(b.date), "week")
        out[key] = out.get(key, 0.0) + pb.ride_seconds(b)
    return out


def apply_overrides(mp: MultiPlan) -> None:
    """The inputs' overrides on the finished multisport plan, one at a time and in order (mp.applied, mp.refused,
    mp.applied_overrides). Then each sport's warning override_relaxed, once, on the final plan (live test A12)."""
    base = ({sport: _relaxed_of(p)[0] for sport, p in mp.planners.items()}
            if any(o.kind in pe.REDUCE_ONLY_OVERRIDES for o in mp.inputs.overrides) else {})
    reduced: Dict[str, List[Tuple[pe.Override, Optional[dt.date], Set[Tuple[str, str]]]]] = {}
    running = {sport: set(b) for sport, b in base.items()}   # each sport's relaxed problems after the edits so far
    mp.before_edits = {sport: {w.start: pe.placed_of(p.sport, p.measure)(w) for w in _planner_weeks(p)}
                       for sport, p in mp.planners.items()}
    mp.before_long = {sport: pe.long_of(_planner_weeks(p), sport, _LONG_SHOWN[sport])
                      for sport, p in mp.planners.items() if sport in _LONG_SHOWN and mp.inputs.overrides}
    for o in mp.inputs.overrides:
        sports, why = override_sports(mp, o)
        if why is not None:
            mp.refused.append(pe._refuse(o, *why))
            continue
        was = {s.key: (w, s) for p in mp.planners.values() for w in _planner_weeks(p) for s in w.sessions}
        bricks = [b for b in mp.bricks if o.kind == "rest" and b.date == o.date and o.sport in (None, "bike", "run")]
        if o.kind == "rest" and o.sport == "run" and bricks and not any(
                sp == "run" for sp, _s in _sessions_on(mp, bricks[0].date)):
            sports = []   # the day's run is the brick's: it goes alone
        saved = _save(mp)
        before = _plan_problems(mp)
        volumes = _volumes(mp)
        refusal: Optional[Dict[str, Any]] = None
        for sport in sports:
            _ok, no = _apply_sport(mp.planners[sport], o)
            if no:
                refusal = no[0]
                break
        if refusal is None:
            for b in bricks:   # a rested ride takes its brick run along (the load cap still counts it as built)
                mp.bricks.remove(b)
                mp.brick_ghosts.append(b)
            if o.kind not in pe.REDUCE_ONLY_OVERRIDES:   # a moved session: the load cap again (it only cuts)
                mp.held = []
                mp.combined_cap(mp.grid)
            new = sorted(_plan_problems(mp) - before)
            raised = sorted(k for k, v in _volumes(mp).items() if v > volumes.get(k, 0.0) + 1e-6)
            if new:
                rule = new[0][0]
                refusal = pe._refuse(o, rule, "; ".join([p for r, p in new if r == rule][:5]), "the plan's rules")
            elif raised:
                sport, start, what = raised[0]
                refusal = pe._refuse(o, "raises_load", f"{sport} {what} of the week of {start.isoformat()}",
                                     "never above the plan as built")
        if refusal is not None:
            _restore(mp, saved)
            mp.refused.append(refusal)
            continue
        mp.applied.append(o.echo())
        mp.applied_overrides.append(o)
        for sport in running:
            # owner's second live test (N3): what this edit added, so override_relaxed names its own
            cur = _relaxed_of(mp.planners[sport])[0]
            if o.kind in pe.REDUCE_ONLY_OVERRIDES and sport in sports:
                reduced.setdefault(sport, []).append((o, pe.edit_day(o, was), cur - running[sport]))
            running[sport] = cur
    for sport, edits in reduced.items():
        p = mp.planners[sport]
        assert p.ctx is not None
        now, share = _relaxed_of(p)
        p.ctx.warnings.extend(pe.relaxed_warnings(edits, _planner_weeks(p), base[sport], now, share))


# --- what-if for a multisport plan (1.2) ----------------------------------------------------------------------------
#
# The variants: the goal +-5% (+-5 min for a half or a marathon run race, plan_engine.what_if_goal_delta) when the
# race has a goal and its sport's planner reads it (a triathlon's goal_time shapes no session yet, so it has none),
# and per scheduled sport one quality session a week fewer and one more (quality_per_week, bike_quality,
# swim_quality: 0 to 2), each a count the athlete gives (quality_given, so 2 is kept, F5), left out when the
# quality the plan resolves does not change. Each is the whole plan built again with that one input changed; one the planner
# refuses (PlanError) is left out, and so is one whose plan is the base plan again (pe.what_if_unchanged). At most 2 + 2 x 3 builds (a triathlon builds in well under 0.1 s).

QUALITY_FIELDS: Dict[str, str] = {"run": "quality_per_week", "bike": "bike_quality", "swim": "swim_quality"}


def what_if_combined(inputs: pe.PlanInputs, snap: pe.Snapshot, base: Mapping[str, Any],
                     rules: Mapping[str, Any] = pe.RULES, born: Optional[dt.date] = None,
                     history: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    """A multisport plan's what-if variants: [{variant, goal_time, quality {sport: n}, by_sport {sport: {unit,
    peak, peak_long, delta_peak, delta_peak_long}}, verdict, checks_failed, checks_passed, warnings_added,
    warnings_removed, invariants_ok}]."""
    variants: List[Tuple[str, pe.PlanInputs]] = []
    if inputs.goal_time_s and inputs.sport != "tri":
        delta, names = pe.what_if_goal_delta(inputs, rules)
        for sign, name in zip((-1, 1), names):
            variants.append((name, dataclasses.replace(inputs, goal_time_s=inputs.goal_time_s + sign * delta)))
    preset_name = tri_preset_of(inputs, snap) if inputs.sport == "tri" else None
    quality = resolved_quality(inputs, preset_name)
    for sport in SPORT_ORDER:
        if sport not in inputs.sports:
            continue
        for n in (quality[sport] - 1, quality[sport] + 1):
            if not 0 <= n <= 2:
                continue
            # the variant's count is one the athlete would give (quality_given): 2 is kept, not read as the
            # default (F5)
            given = tuple(sorted(set(inputs.quality_given) | {sport}))
            var = (dataclasses.replace(inputs, quality_per_week=n, quality_given=given) if sport == "run" else
                   dataclasses.replace(inputs, bike_quality=n, quality_given=given) if sport == "bike" else
                   dataclasses.replace(inputs, swim_quality=n, quality_given=given))
            if resolved_quality(var, preset_name) != quality:
                variants.append((f"{QUALITY_FIELDS[sport]}_{n}", var))
    base_ids = {w["id"] for w in base["warnings"]}
    base_by = base["summary"]["by_sport"]
    out: List[Dict[str, Any]] = []
    for name, var in variants:
        try:
            other = pe.build_plan(var, snap, rules, what_if_runs=False, born=born, history=history)
        except pe.PlanError:
            continue
        if pe.what_if_unchanged(base, other):   # 1.2: the base plan again, session for session
            continue
        ids = {w["id"] for w in other["warnings"]}
        by: Dict[str, Any] = {}
        for sport in SPORT_ORDER:
            o_s, b_s = other["summary"]["by_sport"].get(sport), base_by.get(sport)
            if o_s is None or b_s is None:
                continue
            by[sport] = {"unit": o_s["unit"], "peak": o_s["peak"], "peak_long": o_s["peak_long"],
                         "delta_peak": round(float(o_s["peak"] or 0) - float(b_s["peak"] or 0), 1),
                         "delta_peak_long": round(float(o_s["peak_long"] or 0) - float(b_s["peak_long"] or 0), 1)}
        out.append({
            "variant": name,
            "goal_time": pe.hms(var.goal_time_s) if var.goal_time_s else None,
            "quality": resolved_quality(var, preset_name),
            "by_sport": by,
            "verdict": other["feasibility"]["verdict"], **pe.checks_changed(base, other),
            "warnings_added": sorted(ids - base_ids), "warnings_removed": sorted(base_ids - ids),
            "invariants_ok": other["invariants"]["ok"],
        })
    return out


def sport_history(mp: MultiPlan, sport: str) -> Dict[str, Any]:
    """plan_assess' per_sport numbers of one planned sport beside the plan's own (1.2.0 live test A1, B5: a
    multisport assess gave only the plan's peaks): the recorded weeks, the 4-week average and the longest
    session as the sport's own assess gives them; the run's lactate threshold pace (and Garmin's prediction for
    a run A race), the ride speed, FTP and the event's minutes (a bike race's or a triathlon's bike leg's only), the
    swim threshold."""
    p, snap = mp.planners[sport], mp.snap
    if isinstance(p, RunPlanner):
        rules = p.run_ctx.rules
        recent = list(snap.week_m)[-int(rules["km0_weeks"]):]
        out: Dict[str, Any] = {
            "history": [{"km": pe.km(m), "runs": r} for m, r in zip(snap.week_m, snap.week_runs)],
            "avg_km_4w": pe.km(sum(recent) / len(recent)) if recent and sum(recent) > 0 else None,
            "longest_run_8w_km": pe.km(snap.longest_run_8w_m) if snap.longest_run_8w_m else None,
            "lt_pace": pe.pace_text(snap.lt_speed_mps) if snap.lt_speed_mps else None}
        if mp.inputs.sport == "run":
            pred = pe.race_prediction(p.inputs, snap)
            out["prediction"] = pe.hms(pred) if pred else None
        return out
    if isinstance(p, BikePlanner):
        bp = p.bp
        rides = list(snap.bike_week_rides) + [0] * max(0, len(snap.bike_week_s) - len(snap.bike_week_rides))
        speed = pb.ride_speed(snap)
        bike: Dict[str, Any] = {
            "history": [{"minutes": pb.minutes(x), "rides": k} for x, k in zip(snap.bike_week_s, rides)],
            "avg_min_4w": pb.minutes(bp.v0_recorded) if snap.bike_week_s else None,
            "longest_ride_8w_min": pb.minutes(bp.longest) if snap.longest_ride_8w_s else None,
            "ride_speed_kmh": round(speed * 3.6, 1) if speed else None, "ftp_w": snap.ftp_w}
        if mp.inputs.sport in (pb.SPORT, "tri"):   # a supporting ride's event is the made-up ride, not the race
            bike["event_minutes"] = pb.minutes(bp.event_s) if bp.event_s else None
        return bike
    assert isinstance(p, SwimPlanner)
    week_m, longest, _n = plan_swim.swim_history(snap, p.parts.ctx.rules)
    setup = p.parts.setup
    return {"history": [{"m": int(round(m))} for m in week_m], "avg_m_4w": int(round(p.parts.start.v0_raw)),
            "longest_swim_8w_m": int(round(longest)) if longest else None,
            "swim_threshold": plan_swim.pace_text(setup.threshold_mps) if setup.threshold_mps else None,
            "swim_threshold_source": setup.threshold_source}


def assess_combined(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a multisport plan: the race, the weeks, per sport the recorded history and start
    (sport_history), the projected peak week and long session (the plan build_combined would build), the
    feasibility."""
    missing: List[str] = []
    per_sport: Dict[str, Any] = {}
    n: Optional[int] = None
    race: Dict[str, Any] = {"date": inputs.race_date.isoformat(), "sport": inputs.sport}
    feas: Dict[str, Any] = {"verdict": "unrealistic", "checks": [], "missing": []}
    assumptions: List[Dict[str, Any]] = []
    try:
        plan = build_combined(inputs, snap, rules)
        race, feas, assumptions = plan["race"], plan["feasibility"], plan["assumptions"]
        n = int(plan["summary"]["weeks"] or 0)
        mp: MultiPlan = plan["_check"]["multi"]
        per_sport = {sport: {**sport_history(mp, sport), **entry} if sport in mp.planners else entry
                     for sport, entry in plan["summary"]["by_sport"].items()}
        missing = list(plan["missing"])
    except pe.PlanError as exc:
        missing.append(f"plan: {exc}")
        first = pe.week1_start(snap.today)
        if inputs.race_date > first:
            n = (pe.monday(inputs.race_date) - first).days // 7 + 1
    return {"kind": "plan_assessment", "rules_version": pe.RULES_VERSION, "race": race, "weeks_to_race": n,
            "per_sport": per_sport, "assumptions": assumptions, "acwr": snap.acwr, "feasibility": feas,
            "missing": sorted(set(missing + list(feas.get("missing") or [])))}


def sample_snapshot(today: dt.date, run_km: Sequence[float], bike_h: Sequence[float], swim_m: Sequence[float], *,
                    lt_pace_s: Optional[float] = 300.0, ftp_w: Optional[int] = 220, swim_pace_s: float = 120.0,
                    loads: bool = True, garmin_gap: float = 0.03,
                    fixed: Sequence[pe.FixedSession] = ()) -> pe.Snapshot:
    """A fictional triathlete for tests: per full week before today's (oldest first) run km (Tue, Thu, Sun 40%),
    ride hours (Wed, Sat 50%) and pool swim metres (Mon, Fri), the LT pace (s per km), FTP and swim pace (s per
    100 m); loads: the activity list's training loads and Garmin's acute/chronic on the check days (the model's
    ratio raised by garmin_gap x chronic). A sport with zeros has no history."""
    n = max(len(run_km), len(bike_h), len(swim_m))
    first = pe.monday(today) - dt.timedelta(days=7 * n)
    acts: List[pe.ActivityLoad] = []
    swims: List[pe.SwimActivity] = []
    for k in range(n):
        start = first + dt.timedelta(days=7 * k)
        run = float(run_km[k]) * 1000.0 if k < len(run_km) else 0.0
        for off, share in ((1, 0.3), (3, 0.3), (6, 0.4)):
            if run > 0:
                m = run * share
                acts.append(pe.ActivityLoad(start + dt.timedelta(days=off), "run", pe.Seconds(m / 2.9),
                                            round(m / 2.9 / 60 * 1.6, 1), pe.Meters(m)))
        ride = float(bike_h[k]) * 3600.0 if k < len(bike_h) else 0.0
        for off, share in ((2, 0.5), (5, 0.5)):
            if ride > 0:
                acts.append(pe.ActivityLoad(start + dt.timedelta(days=off), "bike", pe.Seconds(ride * share),
                                            round(ride * share / 60 * 1.1, 1), pe.Meters(ride * share * 7.5)))
        swim = float(swim_m[k]) if k < len(swim_m) else 0.0
        for off in (0, 4):
            if swim > 0:
                secs = swim / 2 / 100.0 * swim_pace_s
                swims.append(pe.SwimActivity(start + dt.timedelta(days=off), swim / 2, secs, True, 25.0))
                acts.append(pe.ActivityLoad(start + dt.timedelta(days=off), "swim", pe.Seconds(secs * 1.1),
                                            round(secs * 1.1 / 60 * 0.9, 1), pe.Meters(swim / 2)))
    garmin: List[pe.GarminLoad] = []
    if loads:
        daily: Dict[dt.date, float] = {}
        for a in acts:
            daily[a.date] = daily.get(a.date, 0.0) + a.load
        for back in pe.RULES["acwr"]["check_days_ago"]:
            day = today - dt.timedelta(days=int(back))
            acute = sum(daily.get(day - dt.timedelta(days=i), 0.0) for i in range(7))
            chronic = sum(daily.get(day - dt.timedelta(days=i), 0.0) for i in range(28)) / 4
            if chronic > 0:
                garmin.append(pe.GarminLoad(day, round(acute + garmin_gap * chronic, 1), round(chronic, 1)))
    return pe.Snapshot(
        today=today, week_m=tuple(pe.Meters(float(x) * 1000.0) for x in run_km), week_runs=(3,) * len(run_km),
        longest_run_8w_m=pe.Meters(max(run_km, default=0.0) * 400.0) if any(run_km) else None,
        lt_speed_mps=pe.MetersPerSecond(1000.0 / lt_pace_s) if lt_pace_s else None,
        bike_week_s=tuple(pe.Seconds(h * 3600.0) for h in bike_h), bike_week_rides=(2,) * len(bike_h),
        longest_ride_8w_s=pe.Seconds(max(bike_h, default=0.0) * 1800.0) if any(bike_h) else None, ftp_w=ftp_w,
        swims=tuple(swims), activity_load=tuple(acts) if loads else (), garmin_load=tuple(garmin),
        fixed=tuple(fixed))
