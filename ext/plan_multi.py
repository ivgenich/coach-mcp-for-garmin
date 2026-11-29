"""The multisport coordinator (plan rules v4, 1.2.0): the plans plan_engine's run planner does not build.

plan_engine.build_plan hands a plan to build_multi() when its A race is not a run or it schedules another sport
than running (plan_engine.multisport). Step B builds a bike A race with rides only (plan_sports "bike"; runs and
swims on the Garmin calendar stay fixed sessions, as today); step C hands a swim A race (plan_sports "swim") to
plan_swim, which builds it whole; the triathlon steps extend this module. Pure and standard library only, like
plan_engine; plan_bike holds the bike rules and the ride library, plan_swim the swim planner.

A bike plan, by the same fixed rules as a run plan where they apply (docs/training-plan.md, "Plan rules v4"):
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
Step E: B races (plan_bike, the B races block) and overrides (plan_sport_overrides). Not yet for a bike plan (later
steps): race pacing, what-if variants and the weekly review.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import itertools
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sport_overrides as pso
import plan_sports
import plan_swim

EPS_S = 1.0   # rounding slack for the invariants, in seconds
DEFAULT_LONG_RIDE_DAY = 5   # Saturday
DEFAULT_BIKE_QUALITY = 2

_FALLBACK_TEXT = {
    "q2_dropped": "the second quality ride did not fit without two hard days in a row",
    "long_moved": "the long ride moved one day to keep hard days apart",
    "q1_dropped": "the quality ride became an easy ride to keep hard days apart",
    "long_dropped": "no day for the long ride without two hard days in a row (or the days are blocked)",
}


# --- inputs ----------------------------------------------------------------------------------------------------

TEXT_SPORT = "sport must be run, bike or swim"


def check_inputs(i: pe.PlanInputs) -> None:
    """The inputs of a plan plan_engine hands over (multisport); PlanError with a fixed text. A bike A race is
    checked here, a swim A race by plan_swim."""
    if i.sport not in plan_sports.SPORTS:
        raise pe.PlanError(TEXT_SPORT)
    sports = i.sports
    if any(s not in plan_sports.SPORTS for s in sports) or len(set(sports)) != len(sports):
        raise pe.PlanError("plan_sports must name run, bike or swim, each once")
    if i.sport == "run":
        raise pe.PlanError("a running race's plan schedules runs only so far: plan_sports run (rides and swims on "
                           "the Garmin calendar count as fixed sessions)")
    if i.sport not in sports:
        raise pe.PlanError("plan_sports must include the race's own sport")
    if i.sport == "swim":
        _check_swim(i)
        return
    if i._swim_echo():
        raise pe.PlanError(pe.TEXT_SWIM_INPUTS)
    if sports != ("bike",):
        raise pe.PlanError("a bike race's plan schedules rides only so far: plan_sports bike (runs and swims on the "
                           "Garmin calendar count as fixed sessions)")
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


def _check_swim(i: pe.PlanInputs) -> None:
    """A swim A race: swims only, no ride inputs, then plan_swim's own checks."""
    if i.sports != ("swim",):
        raise pe.PlanError("a swim race's plan schedules swims only so far: plan_sports swim (runs and rides on the "
                           "Garmin calendar count as fixed sessions)")
    if i.bike_days or i.long_ride_day is not None or i.bike_quality is not None or i.max_long_ride_min is not None:
        raise pe.PlanError("bike_days, long_ride_day, bike_quality and max_long_ride_min are for a plan that "
                           "schedules rides (plan_sports bike)")
    plan_swim.check_inputs(i)


def ride_days(i: pe.PlanInputs) -> Set[int]:
    """The weekdays rides go on: bike_days (else the training days, run_days) without the rest days."""
    return set(i.bike_days or i.run_days) - set(i.rest_days)


def long_ride_day(i: pe.PlanInputs) -> int:
    return DEFAULT_LONG_RIDE_DAY if i.long_ride_day is None else i.long_ride_day


def bike_quality(i: pe.PlanInputs) -> int:
    return DEFAULT_BIKE_QUALITY if i.bike_quality is None else i.bike_quality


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
                and (self.ctx.opens_after or self.today) < day < i.race_date)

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


def _start(snap: pe.Snapshot, inputs: pe.PlanInputs, rules: Mapping[str, Any]) -> BikePlan:
    br = pb.RULES
    warnings: List[Dict[str, Any]] = []
    missing: List[str] = []
    recent = [float(x) for x in list(snap.bike_week_s)[-int(br["v0_weeks"]):]]
    v0_rec = sum(recent) / len(recent) if recent else 0.0
    if len(recent) < int(br["v0_weeks"]):
        missing.append("bike_history_weeks")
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

def long_cap(bp: BikePlan, target: float, last_long: float) -> float:
    """Rule 3 for a normal week's long ride."""
    br = pb.RULES
    return min(max(float(br["long_share"]) * target, bp.longest), last_long + float(br["long_step_s"]), bp.cap)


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


def growth_limit(bp: BikePlan, last_normal: float) -> float:
    if bp.new:
        return last_normal + float(pb.RULES["new_step_s"])
    return last_normal * (1 + float(bp.ctx.rules["growth_max"]))


def week_base(target: float, placed: float, n: int) -> float:
    """plan_engine.week_base in seconds: the round_s rounding of each ride is not a shortfall."""
    if placed >= target - float(pb.RULES["round_s"]) * max(1, n):
        return target
    return min(target, placed)


def assign_targets_for(bp: BikePlan, weeks: List[pe.Week], hard: Set[dt.date]) -> None:
    """Each week's ride time and long-ride target (plan_engine's growth, deload, taper and race-week factors),
    then fill_week; the step and the peak long ride follow the long rides as placed."""
    r = bp.ctx.rules
    br = pb.RULES
    last_normal = bp.v0
    last_long = max(bp.longest, float(br["long_start_s"])) if bp.longest < float(br["easy_min_s"]) else bp.longest
    peak = 0.0
    warned = False
    for w in weeks:
        v = sw(w)
        ref_long = bp.peak_long if bp.peak_long > 0 else long_cap(bp, last_normal, last_long)
        v.long_ref = last_long if w.kind == "normal" else ref_long
        if w.kind == "normal":
            v.target = growth_limit(bp, last_normal)
            if v.target > bp.ceiling:
                v.target = bp.ceiling
                if not warned:
                    warned = True
                    bp.ctx.warnings.append({
                        "id": "peak_capped", "dates": [w.start.isoformat()],
                        "detail": f"weekly ride time held at {pb.minutes(bp.ceiling)} min, the larger of "
                                  f"{br['peak_ceiling']['of_max_week']} x the biggest week of the last "
                                  f"{br['history_weeks']} ({pb.minutes(bp.biggest)} min) and the start "
                                  f"{pb.minutes(bp.v0)} min + {pb.minutes(float(br['peak_ceiling']['over_v0_s']))} "
                                  f"min; deloads still apply"})
            v.long_target = long_cap(bp, v.target, last_long)
        elif w.kind == "deload":
            w.factor = float(r["deload_factor"])
            v.target = last_normal * w.factor
            v.long_target = ref_long * w.factor
        elif w.kind == "b_race":   # v4 (step E): the window days' factors, as a run plan's B week
            w.factor = pb_week_factor(bp, w)
            v.target = last_normal * w.factor
            v.long_target = ref_long * w.factor
        elif w.kind == "taper":
            w.factor = float(r["taper_factor"])
            v.target = (peak or last_normal) * w.factor
            v.long_target = ref_long * w.factor
        else:   # race week: no long ride, pro rata to the days before the race
            w.factor = float(r["race_week_factor"])
            v.target = (peak or last_normal) * w.factor * (bp.inputs.race_date - w.start).days / 7.0
            v.long_target = 0.0
        long_day = w.start + dt.timedelta(days=long_ride_weekday(bp.inputs))
        late = late_long_limit(bp, long_day, bp.ctx.all_weeks)
        v.long_target = pb.floor_s(min(v.long_target, v.target) if late is None
                                   else min(v.long_target, v.target, late))
        if not w.history:
            fill_week(bp, w, hard)
            enforce_acwr(bp, w)
        longs = [s for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
        placed_long = max((pb.ride_seconds(s) for s in longs), default=0.0)
        if w.kind == "normal" and not w.history:
            got = planned_s(w)
            n = sum(1 for s in w.sessions if s.counts and s.sport == pb.SPORT)
            if w.acwr_from[0] > got:
                got, n = w.acwr_from
            v.base = week_base(v.target, got, n)
            last_normal = v.base
            peak = max(peak, v.base)
        if w.kind == "normal" and longs and (bp.inputs.race_date - longs[0].date).days >= int(br["late_long_days"]):
            last_long = placed_long
            bp.peak_long = max(bp.peak_long, placed_long)


def assign_quality(bp: BikePlan, weeks: List[pe.Week]) -> None:
    """plan_engine.assign_quality with the bike's quality mix and bike_quality."""
    mix = pb.RULES["quality_mix"]
    base_n = sum(1 for w in weeks if w.phase == "base")
    seen = {"base": 0, "build": 0, "peak": 0}
    n = bike_quality(bp.inputs)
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
    make Q1 an easy ride, drop the long ride."""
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
    long_opts: List[Optional[dt.date]] = [d for d in options if d in free and w.start <= d <= w.end] \
        if want_long else [None]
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
    if not want_long or not long_opts:
        drop = ["long_dropped"] if want_long else []
        attempts.append((None, qs, drop))
        if len(qs) > 1:
            attempts.append((None, qs[:1], drop + ["q2_dropped"]))
        if qs:
            attempts.append((None, [], drop + ["q1_dropped"]))
    for long_day, kinds, why in attempts:
        placed = try_place(long_day, kinds)
        if placed is None:
            continue
        for part in why:
            bp.ctx.warnings.append({"id": part, "dates": [w.start.isoformat(), w.end.isoformat()],
                                    "detail": _FALLBACK_TEXT[part]})
        return long_day, placed
    return None, []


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
    if want_long and w.kind == "b_race":   # v4 (step E): a B week's long ride only on a day outside the window
        want_long = any(bp.ctx.window_factor(d) is None for d in long_day_options(bp, w)[:3] if w.start <= d <= w.end)
    long_day, placed = place_week(bp, w, hard_before, quality, want_long)
    rides: List[pe.Session] = []
    if long_day is not None:
        long_s = v.long_target
        late = late_long_limit(bp, long_day, bp.ctx.all_weeks)
        if late is not None:
            long_s = pb.floor_s(min(long_s, late))
        long_s = b_long_capped(bp, long_day, long_s)
        if long_s >= float(br["easy_min_s"]):
            rides.append(pb.make_ride(pe.session_key(long_day, "bike"), long_day, "long", long_s))
    for kind, day in placed:
        short = kind.endswith("_short")
        role = kind[:-len("_short")] if short else kind
        work = pb.quality_work(role, v.target, short=short)
        if work is None:
            bp.ctx.warnings.append({"id": "quality_too_small", "dates": [day.isoformat()],
                                    "detail": f"the week is too small for a {role} ride"})
            continue
        rides.append(pb.make_ride(pe.session_key(day, "bike"), day, role, work=work))
    # the fixed parts past the week's target (a small week): quality rides off from the last, then the long ride
    while sum(pb.ride_seconds(s) for s in rides) > target + EPS_S and any(s.role in pb.QUALITY_ROLES for s in rides):
        rides.remove([s for s in rides if s.role in pb.QUALITY_ROLES][-1])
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
    rides += easy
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


def _easy_rides(bp: BikePlan, w: pe.Week, rides: Sequence[pe.Session], carried: Sequence[pe.Session],
                target: float) -> List[pe.Session]:
    """The easy rides that fill week w's target beside `rides` and `carried`: on the ride days left, those not
    next to a hard day first, an even split of 45-90 min each (warning volume_capped at 90 min)."""
    br = pb.RULES
    used = {s.date for s in rides} | {s.date for s in carried}
    left = target - sum(pb.ride_seconds(s) for s in rides)
    easy_min, easy_max = float(br["easy_min_s"]), float(br["easy_max_s"])
    easy_days = [d for d in w.days() if bp.rideable(d) and d not in used]
    if not easy_days or left < easy_min:
        return []
    k = min(len(easy_days), int(left // easy_min))
    hard = {s.date for s in list(rides) + list(carried) if s.hard_or_long} | {d for d in w.days() if bp.event_hard(d)}
    ranked = sorted(easy_days, key=lambda d: (not _adjacent_ok(d, hard), d))[:k]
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
    room = planned_s(w) - float(a["min_keep_of_target"]) * v.target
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
    """([(day, ratio, owner)] above the limit with no cut left, [problems]: such days that still have a cut)."""
    model = bp.ctx.load
    if model is None or not model.enforced:
        return [], []
    limit = float(bp.ctx.rules["acwr"]["max"])
    held, bad = [], []
    for d, r, owner in pe.acwr_cap_days(weeks, bp.ctx):
        if r <= limit + 1e-9:
            continue
        if _cuts(bp, owner, d):
            bad.append(f"{d.isoformat()}: ratio {round(r, 2)}")
        else:
            held.append((d, r, owner))
    return held, bad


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
        for d, ratio, _o in pe.acwr_cap_days(weeks, ctx):
            if cap_top is None or ratio > cap_top[0] + 1e-12:
                cap_top = (ratio, d)
        held, _bad = acwr_held(bp, weeks)
        for w in weeks:
            days = [(d, ratio) for d, ratio, owner in held if owner is w]
            if days:
                ctx.warnings.append({"id": "acwr_floor", "dates": [d.isoformat() for d, _r in days[:5]],
                                     "detail": f"the planned acute:chronic ratio stays above {a['max']} (up to "
                                               f"{round(max(x for _d, x in days), 2)}) with nothing of week "
                                               f"{w.number} left to cut for it (quality at its fewest reps, easy "
                                               f"rides at 45 min, one easy ride and the week's first ride kept, 80% "
                                               f"of the time easy, the week not under {a['min_keep_of_target']} x "
                                               f"its target)"})
    else:
        ctx.warnings.append({"id": "acwr_not_enforced", "dates": [], "detail": str(model.reason)})
    gap = model.deciding_gap
    if gap is not None and abs(gap - float(a["track_tolerance"])) <= float(a["marginal_band"]) + 1e-9:
        ctx.warnings.append({"id": "acwr_marginal", "dates": [],
                             "detail": f"the cap is {'enforced' if model.enforced else 'not enforced'} by a small "
                                       f"margin: the deciding check's gap between the model's and Garmin's ratio is "
                                       f"{round(gap, 3)} against the {a['track_tolerance']} tolerance"})
    if not model.enforced and over:
        ctx.warnings.append({"id": "acwr_high", "dates": [d.isoformat() for d in over[:5]],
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
    for w in real:
        v = sw(w)
        p = planned_s(w)
        longs = [s for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
        lmax = max((pb.ride_seconds(s) for s in longs), default=0.0)
        if max(p, v.target) > bp.ceiling + EPS_S:
            probs["peak_ceiling"].append(f"week {w.number}: {pb.minutes(max(p, v.target))} min > "
                                         f"{pb.minutes(bp.ceiling)} min")
        if w.kind == "normal":
            allowed = min(growth_limit(bp, last_normal), bp.ceiling)
            if p > allowed + EPS_S:
                probs["growth_cap"].append(f"week {w.number}: {pb.minutes(p)} min > {pb.minutes(allowed)} min")
            limit = min(max(float(br["long_share"]) * v.target, bp.longest), last_long + float(br["long_step_s"]),
                        bp.cap) + EPS_S
            if lmax > limit:
                probs["long_cap"].append(f"week {w.number}: long ride {pb.minutes(lmax)} min > {pb.minutes(limit)} min")
            if lmax > last_long + float(br["long_step_s"]) + EPS_S:
                probs["long_step"].append(f"week {w.number}: long ride {pb.minutes(lmax)} min > "
                                          f"{pb.minutes(last_long)} min + {pb.minutes(float(br['long_step_s']))} min")
            got = w.acwr_from if w.acwr_from[0] > p else (p, sum(1 for s in w.sessions if s.counts
                                                                and s.sport == pb.SPORT))
            base = week_base(v.target, got[0], got[1])
            last_normal = min(allowed, base)
            peak = max(peak, last_normal)
            if longs and (i.race_date - longs[0].date).days >= late_days:
                last_long = lmax
                peak_long = max(peak_long, lmax)
        else:
            b_last[w.number] = last_normal   # v4 (step E): a B week's ride time is of the last normal week
            if w.kind == "deload" and p > last_normal * float(r["deload_factor"]) + EPS_S:
                probs["deload_depth"].append(f"week {w.number}: {pb.minutes(p)} min")
            if w.kind in ("taper", "race"):
                f = float(r["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if p > (peak or last_normal) * f + EPS_S:
                    probs["a_taper"].append(f"week {w.number}: {pb.minutes(p)} min > "
                                            f"{pb.minutes((peak or last_normal) * f)} min")
            ref = peak_long if peak_long > 0 else long_cap(bp, last_normal, last_long)
            if lmax > ref + EPS_S:
                probs["long_step"].append(f"week {w.number}: long ride {pb.minutes(lmax)} min in a reduced week")
        if not _hard_share_ok(w.sessions):
            total = sum(pb.ride_seconds(s) for s in w.sessions if s.counts and s.sport == pb.SPORT)
            hard = sum(pb.quality_seconds(s) for s in w.sessions if s.counts and s.sport == pb.SPORT)
            probs["easy_share"].append(f"week {w.number}: {round(100 * (1 - hard / total))}% easy")
    for k in ("growth_cap",):
        add(k, probs[k])
    cad: List[str] = []
    run = 0
    plain = [w for w in weeks if w.kind != "week0"]
    for n, w in enumerate(plain):
        run = run + 1 if w.kind == "normal" else 0
        nxt = plain[n + 1].kind if n + 1 < len(plain) else None
        allowed_run = int(r["normal_weeks_before_deload"]) + (1 if nxt == "b_race" else 0)
        if run > allowed_run and w.phase not in ("taper", "race"):
            cad.append(f"week {w.number}: {run} normal weeks in a row")
    add("deload_cadence", cad)
    add("deload_depth", probs["deload_depth"])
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
    planned_hard = {s.date for w in weeks for s in w.sessions if s.hard_or_long and s.role != "race"}
    hard_days = planned_hard | {d for w in weeks for d in w.days() if bp.event_hard(d)}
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
                    bands.append(f"{s.key}: {st.band} work in a {s.role} ride")
                if s.role in ("easy", "long") and st.band not in (None, "easy", "long"):
                    bands.append(f"{s.key}: {st.band} step in an {s.role} ride")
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
          if not s.history and s.role != "race" and (s.date.weekday() in i.rest_days or s.date in i.blocked_dates)]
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
    slots = [f"{s.key}: a {s.sport} session in the {s.key.split('-', 1)[1]} slot" for w in weeks for s in w.sessions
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
            check("peak_min", "warn", peak_s < need - EPS_S, pb.minutes(peak_s), pb.minutes(need))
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
        return dict(w.raw)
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
    """A stored bike plan's weeks that ended by today (kept whole, as stored) and today's week's sessions up to
    today (kept as stored)."""
    today = bp.today
    past: List[pe.Week] = []
    carried: List[pe.Session] = []
    for raw in body.get("weeks") or []:
        w = pe.history_week(raw, None)
        if w is None:
            continue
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
    if inputs.sport == "swim":   # a swim A race: plan_swim plans it (the same answer shape, "_check" included)
        swim: Dict[str, Any] = plan_swim.build(inputs, snap, rules, what_if_runs=what_if_runs, born=born,
                                               history=history)
        return swim
    del what_if_runs   # no what-if variants for a bike plan yet
    bp = _start(snap, inputs, rules)
    ctx = bp.ctx
    today = snap.today
    first = pe.week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= pe.monday(today)
    ctx.born = min(born, today) if born is not None else today
    weeks, windows, warns = pe.skeleton(inputs, today, rules, first=first if anchored else None)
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
    hard: Set[dt.date] = {s.date for w in past for s in w.sessions if s.hard_or_long}
    hard |= {s.date for s in carried if s.hard_or_long}
    ctx.load = pe.load_model(snap, ctx, pb.SPORT)
    if ctx.load.lpm and pb.SPORT not in ctx.load.lpm and "all" in ctx.load.lpm:
        ctx.warnings.append({"id": "load_rate_fallback", "dates": [],
                             "detail": "no recorded ride with a Garmin training load: planned rides count at the "
                                       "all-sport load per minute"})
    if w0 is not None:
        enforce_acwr(bp, w0)
    assign_targets_for(bp, weeks, hard)
    bp.built = True
    for w in all_weeks:
        enforce_acwr(bp, w)
    applied, refused = pso.apply(all_weeks, ctx, bike_ops(bp)) if inputs.overrides else ([], [])   # step E
    week_list = [week_json(bp, w) for w in all_weeks]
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
    basis = {"born": (ctx.born or today).isoformat(), "sport": pb.SPORT, "v0_s": bp.v0, "longest_s": bp.longest,
             "ceiling_s": bp.ceiling, "biggest_s": bp.biggest,
             "weeks": {w.start.isoformat(): {"base_s": sw(w).base} for w in real if w.kind == "normal"}}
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
    """The invariants of a bike plan built by build_multi (plan_engine.check_invariants' shape)."""
    bp: BikePlan = plan["_check"]["bike"]
    return [{k: v for k, v in x.items() if k != "problems"} for x in bike_invariants_built(bp, plan["_check"]["weeks"])]


def assess_multi(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a bike race: the ride history, the start, the targets, the event's duration and
    the feasibility with the peak week and long ride build_multi would plan (per_sport.bike). A swim race: plan_swim's
    own assessment."""
    check_inputs(inputs)
    if inputs.sport == "swim":
        swim: Dict[str, Any] = plan_swim.assess(inputs, snap, rules)
        return swim
    bp = _start(snap, inputs, rules)
    missing = list(bp.ctx.missing)
    peak = long_s = None
    n: Optional[int] = None
    try:
        plan = build_multi(inputs, snap, rules, what_if_runs=False)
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


# --- B races (v4, step E) ------------------------------------------------------------------------------------------
# plan_bike holds the rules (b_long_limit_s, b_window_problems); these apply them to a BikePlan.

def pb_week_factor(bp: BikePlan, w: pe.Week) -> float:
    """A B week's share of the last normal week: the mean of its days' window factors (1 outside the window)."""
    factors = [bp.ctx.window_factor(d) for d in w.days()]
    return sum(1.0 if f is None else f for f in factors) / 7.0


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
                                          f"{soon.kind} B race"})
        return 0.0
    if limit is not None and long_s > limit + EPS_S:
        bp.ctx.warnings.append({"id": "b_race_capped", "dates": [day.isoformat()],
                                "detail": f"the long ride is held at {pb.minutes(pb.floor_s(limit))} min around a B race "
                                          f"(rule 7); the minutes taken off are not made up"})
        return pb.floor_s(limit)
    return long_s


def b_easy_capped(bp: BikePlan, day: dt.date, secs: float) -> float:
    """An easy ride inside a B window: at most b_window_easy_max_s (not made up)."""
    cap = float(pb.RULES["b_window_easy_max_s"])
    if bp.ctx.window_factor(day) is None or secs <= cap:
        return secs
    bp.ctx.warnings.append({"id": "b_race_capped", "dates": [day.isoformat()],
                            "detail": f"easy rides around a B race are at most {pb.minutes(cap)} min"})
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
        if not bp.rideable(day):
            return ("not_a_ride_day", day.isoformat(),
                    "a ride day that is not a rest day, a blocked date, a race day or a day with a fixed ride")
        if any(x is not s and all(x is not y for y in ignore) and x.date == day and pso.mine(x, ops)
               for x in w.sessions):
            return ("one_session_per_sport_per_day", day.isoformat(), "one ride a day")
        return None

    def reenforce(weeks: List[pe.Week]) -> None:
        for w in weeks:
            enforce_acwr(bp, w)

    ops = pso.SportOps(pb.SPORT, "minutes", size, resize, easy, float(br["easy_min_s"]) / 60.0, day_ok,
                       lambda ws: bike_invariants(bp, ws), pb.QUALITY_ROLES, reenforce=reenforce)
    return ops
