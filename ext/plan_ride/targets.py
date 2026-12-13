"""The ride planner's weekly targets: the history floor, the long ride's room and cap, the quality and the base."""

from __future__ import annotations

import datetime as dt
from typing import Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe

from plan_ride.state import BikePlan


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
    event = min(float(bp.event_s), bp.cap, float(br["long_event_share"]) * target) if bp.event_s else 0.0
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
        work = pb.quality_work(role, target, short=kind.endswith("_short")) or pb.quality_work(role, target, short=True)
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
        ref = max(
            [
                pb.ride_seconds(s)
                for w in weeks
                for s in w.sessions
                if s.role == "long" and s.date < day and s.sport == pb.SPORT
            ]
            + [bp.longest]
        )
    return ref * float(br["late_long_of_peak"]) if ref > 0 else None


def step_counts(bp: BikePlan, s: pe.Session, weeks: Sequence[pe.Week]) -> bool:
    """Rule 3: a normal week's long ride the next 20-minute step counts from, unless rule 7 limits it (5-13 days
    before a B race, or the first after one), as the run's plan_engine.step_counts. Rules v5 (C5): before, the
    long ride rule 7 held before a B race was the step's reference, so the long rides after the B race rebuilt
    from it 20 minutes a week, under the long rides before it, with no warning (a 70.3 with an olympic B race:
    175 min, the hold's 120, then 140, 160, 180; the long runs returned to their km at once)."""
    if not bp.ctx.windows:
        return True
    return (
        pb.b_long_limit_s(bp.ctx, s.date, weeks, pb.b_ref_s(weeks, s.date, bp.inputs.race_date, bp.longest), skip=s)[0]
        is None
    )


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


def count_given(bp: BikePlan) -> bool:
    """Whether the athlete gave bike_quality (in a plan of several sports, to the plan, not the coordinator)."""
    return (bp.ctx.layout.inputs if bp.ctx.layout is not None else bp.inputs).bike_quality is not None
