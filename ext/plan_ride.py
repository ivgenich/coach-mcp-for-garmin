"""The bike planner (plan rules v7; since v4 step B, 1.2.0): a bike A race's plan, and the rides of a multisport plan.

plan_multi.build_multi hands a bike A race here (build_ride: plan_sports "bike"; runs and swims on the Garmin
calendar stay fixed sessions: step B), and its coordinator (plan_multi.BikePlanner) plans the rides of a triathlon
or of a plan of several sports with bike_weeks. Pure and standard library only, like plan_engine; plan_bike holds
the bike rules and the ride library. Moved out of plan_multi in 1.2.4, unchanged.

A bike plan, by the same fixed rules as a run plan where they apply (docs/training-plan.md, "Plan rules v7"):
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
(course_id) stays for running races (check_ride_inputs refuses it).
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import itertools
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sport_overrides as pso
import plan_sports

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


def ride_hard_share(sessions: Sequence[pe.Session]) -> Tuple[float, float]:
    """(quality seconds, all seconds) of the rides among `sessions` (the races left out)."""
    rides = [s for s in sessions if s.counts and s.sport == pb.SPORT]
    return sum(pb.quality_seconds(s) for s in rides), sum(pb.ride_seconds(s) for s in rides)


def _hard_share_ok(sessions: Sequence[pe.Session]) -> bool:
    hard, total = ride_hard_share(sessions)
    return not pe.easy_share_over(hard, total, float(pb.RULES["easy_share_min"]))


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


# --- the plan rules on a stored plan (plan_review; plan_engine's "the plan rules on a stored plan") ----------------

def stored_ride(s: Mapping[str, Any]) -> pe.Session:
    """A stored ride as the planner's Session: its timed steps, a quality ride's work steps at its own band (the
    stored JSON names a power or heart-rate target, not the band; pe.history_session would read a sweetspot ride's
    work as easy)."""
    role = str(s.get("role"))

    def band_of(st: Mapping[str, Any]) -> Optional[str]:
        if st.get("type") == "interval" and role in pb.QUALITY_ROLES:
            return role
        return str(st["target"]) if st.get("target") else None

    return pe.Session(str(s.get("key")), dt.date.fromisoformat(str(s.get("date"))), role, pe.Meters(0.0),
                      pe.stored_steps(s.get("steps"), band_of), sport=pb.SPORT)


def stored_ride_steps(plan: Mapping[str, Any]) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-ride step on a stored plan's rides, as bike_invariants checks it (pe.long_step_chain in
    seconds): from the longest ride of the last 8 weeks (long_start_s when that is under easy_min_s), the reference
    the last normal week's long ride 14 or more days before the race that rule 7 does not hold (step_counts: 5-13
    days before a B race, or the first long ride after one; rules v5, C5). (problems, limits) by week start."""
    br = pb.RULES
    race_day = pe.stored_race_day(plan)
    windows = pe.b_windows_of_answer(plan.get("b_races"))
    weeks = pe.stored_weeks(plan)
    long_days = [dt.date.fromisoformat(str(s.get("date"))) for w in weeks for s in pe.stored_sessions(w, pb.SPORT)
                 if s.get("role") == "long"]
    chain: List[pe.LongWeek] = []
    for w in weeks:
        longs = [stored_ride(s) for s in pe.stored_sessions(w, pb.SPORT) if s.get("role") == "long"]
        lmax = max((pb.ride_seconds(s) for s in longs), default=None)
        counts = peak = False
        if longs:
            day = longs[0].date
            peak = race_day is None or (race_day - day).days >= int(br["late_long_days"])
            others = [d for d in long_days if d != day]
            counts = peak and all(pb.b_window_side_s(pe.RULES, bw, day, others) is None for bw in windows)
        chain.append(pe.LongWeek(str(w.get("start")), str(w.get("kind")), lmax, counts, peak))
    raw = plan.get("start")
    longest = raw.get("longest_ride_8w_min") if isinstance(raw, dict) else None
    first: Optional[float] = None
    if isinstance(longest, (int, float)) and not isinstance(longest, bool):
        first = float(longest) * 60.0
        first = max(first, float(br["long_start_s"])) if first < float(br["easy_min_s"]) else first
    return pe.long_step_chain(chain, float(br["long_step_s"]), first, EPS_S)


def stored_ride_problems(plan: Mapping[str, Any]) -> Dict[str, Dict[str, str]]:
    """Rules 3 and 9 on a stored plan's rides, and the shortest ride: long_step (stored_ride_steps), session_min
    (an easy or long ride under easy_min_s, which the planner never builds; 1 min of rounding slack) and easy_share
    (ride_hard_share of each week's rides, 80% easy). {rule: {week start, or a ride's date: detail}}."""
    br = pb.RULES
    out: Dict[str, Dict[str, str]] = {"long_step": {}, "session_min": {}, "easy_share": {}}
    for w in pe.stored_weeks(plan):
        if w.get("kind") == "week0":
            continue
        rides = [stored_ride(s) for s in pe.stored_sessions(w, pb.SPORT)]
        for s in rides:
            if s.role in ("easy", "long") and pb.ride_seconds(s) < float(br["easy_min_s"]) - 60.0:
                out["session_min"][s.date.isoformat()] = f"{s.date.isoformat()}: {pb.minutes(pb.ride_seconds(s))} min"
        hard, total = ride_hard_share(rides)
        if pe.easy_share_over(hard, total, float(br["easy_share_min"])):
            out["easy_share"][str(w.get("start"))] = f"week of {w.get('start')}: {round(100 * (1 - hard / total))}% easy"
    for start, (long, limit) in stored_ride_steps(plan)[0].items():
        out["long_step"][start] = f"week of {start}: long ride {pb.minutes(long)} min > {pb.minutes(limit)} min"
    return out
