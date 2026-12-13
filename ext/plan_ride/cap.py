"""The ride planner's load cap (rule 12): the planned ACWR and the cuts that keep it under the cap."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_bike as pb
import plan_engine as pe

from plan_ride.state import BikePlan, sw
from plan_ride.fill import _hard_share_ok


# --- the planned ACWR (rule 12): plan_engine's one load cap with the rides' part --------------------------------

RIDE_NAMES = {
    "easy": "easy ride",
    "long": "long ride",
    "sweetspot": "sweet spot",
    "threshold": "threshold",
    "intervals": "intervals",
}


def easy_floor(bp: BikePlan, s: Optional[pe.Session] = None) -> float:
    """The shortest a load-cap cut takes an easy ride: 45 min, or the floor of the 45-minute rides a longer one
    stands for (BikePlan.easy_floors, a plan of several sports: final5 open 1)."""
    base = float(pb.RULES["easy_min_s"])
    return max(base, bp.easy_floors.get(s.key, base)) if s is not None else base


def long_floor(w: pe.Week, s: pe.Session, rules: Mapping[str, Any]) -> float:
    """The shortest a load-cap cut takes a long ride: min_keep_of_target x it as built and, in a normal week, the
    last normal week's long ride (the next weeks' long rides step from it)."""
    low = float(rules["acwr"]["min_keep_of_target"]) * pe.cap_built(w, s, pb.ride_seconds)
    if w.kind == "normal":
        low = max(low, sw(w).long_ref)
    return low


def shorter_by(s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
    """Ride s about `by` seconds shorter in whole round_s steps, not under `floor`; None under one step."""
    secs = pb.ride_seconds(s)
    new_s = pb.floor_s(max(floor, secs - by))
    if secs - new_s < float(pb.RULES["round_s"]):
        return None
    return pb.make_ride(s.key, s.date, s.role, new_s)


def fewer_reps(s: pe.Session) -> Optional[pe.Session]:
    """A quality ride one rep shorter, or None at RULES min_reps."""
    reps, rep_s, rest_s = pb.reps_of(s)
    if reps - 1 < int(pb.RULES["min_reps"][s.role]):
        return None
    return pb.make_ride(s.key, s.date, s.role, work=(reps - 1, rep_s, rest_s))


def _shorter(bp: BikePlan, w: pe.Week, s: pe.Session, cut: float, long_ok: bool) -> Optional[pe.Session]:
    """A ride as the load cap shortens it: a quality ride one rep shorter, an easy ride `cut` shorter (not under
    easy_floor), the long ride (long_ok: only while the plan is built) `cut` shorter (not under long_floor)."""
    if s.role in pb.QUALITY_ROLES:
        return fewer_reps(s)
    if cut < float(pb.RULES["round_s"]):
        return None
    if s.role == "easy":
        return shorter_by(s, cut, easy_floor(bp, s))
    if s.role == "long" and long_ok:
        return shorter_by(s, cut, long_floor(w, s, bp.ctx.rules))
    return None


def cap_sport(bp: BikePlan) -> pe.CapSport:
    """The rides' part of plan_engine's load cap."""
    return pe.CapSport(
        sport=pb.SPORT,
        unit="min",
        noun="ride time",
        session_noun="ride",
        measure=pb.ride_seconds,
        shown=pb.minutes,
        target=lambda w: sw(w).target,
        credit=lambda w: sw(w).cal_credit,
        rounded=pb.floor_s,
        shorter=lambda w, s, cut, long_ok: _shorter(bp, w, s, cut, long_ok),
        share_ok=_hard_share_ok,
        drop_roles=("easy",),
        built=lambda: bp.built,
        cut_step=float(pb.RULES["acwr_cut_step"]),
        names=RIDE_NAMES,
        same_within=float(pb.RULES["round_s"]) / 2.0,
    )


def enforce_acwr(bp: BikePlan, w: pe.Week) -> bool:
    """Rule 12 for week w's rides (plan_engine.enforce_cap)."""
    return pe.enforce_cap(cap_sport(bp), w, bp.ctx)


def acwr_answer(bp: BikePlan, weeks: Sequence[pe.Week]) -> Dict[str, Any]:
    """The answer's "acwr" block (plan_engine.cap_answer, cuts in minutes) and its warnings."""
    a = bp.ctx.rules["acwr"]

    def floor_detail(w: pe.Week, days: List[Tuple[dt.date, float]]) -> str:
        return (
            f"the planned acute:chronic ratio stays above {a['max']} (up to {round(max(x for _d, x in days), 2)}) "
            f"with nothing of week {w.number} left to cut for it (quality at its fewest reps, easy rides at 45 "
            f"min, one easy ride and the week's first ride kept, 80% of the time easy, the week not under "
            f"{a['min_keep_of_target']} x its target)"
        )

    return pe.cap_answer(cap_sport(bp), weeks, bp.ctx, floor_detail)
