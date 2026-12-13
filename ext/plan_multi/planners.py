"""The per-sport planners of a multisport plan, driven through one interface (SportPlanner)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_swim

from plan_multi.rules import SPORT_INVARIANTS
from plan_multi.layout import MultiLayout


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
    return (
        f"; {n} of them hold the {n_rides} quality rides bike_quality gives, each on a hard day of its own (the "
        f"what_if variant bike_quality_{n_rides - 1} plans one)"
    )


def _turns_text(layout: MultiLayout, sport: str, days: Sequence[str]) -> str:
    """The clause quality_reduced and brick_run_quality add for the weeks of `days` in which `sport` stepped
    down for another sport's turn (MultiLayout.turn_order); empty when none did."""
    turns = [d for d in layout.turns.get(sport, ()) if d in set(days)]
    if not turns:
        return ""
    others = " and ".join(sorted(layout.turn_to.get(sport, ())))
    return (
        f"; in {len(turns)} of them the week held the {sport} or the {others} quality session, not both, and "
        f"gave it to the {others}, which had none the normal week before (they take turns)"
    )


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

    def long_floor(self, w: pe.Week, s: pe.Session) -> float:
        """The shortest the combined cap takes a reduced week's long session: the sport's own floor, as a plan of
        that sport alone has it (plan_engine.run_long_floor, plan_ride.long_floor, plan_swim.long_floor)."""
        raise NotImplementedError


def _filtered(sport: str, inv: Iterable[Mapping[str, Any]], ctx: Optional[pe.Context] = None) -> List[Dict[str, Any]]:
    """A planner's own invariants named "<sport>.<id>": SPORT_INVARIANTS, and its b_windows when it plans
    around a B race (1.2; a plan without B races keeps its list)."""
    ids = set(SPORT_INVARIANTS) | ({"b_windows"} if ctx is not None and ctx.windows else set())
    return [dict(x, id=f"{sport}.{x['id']}") for x in inv if x["id"] in ids]


class BikePlanner(SportPlanner):
    sport = "bike"
    bp: pr.BikePlan

    def plan(self, layout: MultiLayout, snap: pe.Snapshot, born: Optional[dt.date]) -> None:
        self.bp, self.weeks = pr.bike_weeks(self.inputs, snap, self.rules, born=born, layout=layout)
        self.ctx = self.bp.ctx

    def measure(self, s: pe.Session) -> float:
        return pb.ride_seconds(s)

    def minutes(self, s: pe.Session) -> float:
        return pb.ride_seconds(s) / 60.0

    def invariants(self) -> List[Dict[str, Any]]:
        return _filtered(self.sport, pr.bike_invariants_built(self.bp, self.weeks), self.bp.ctx)

    def session_json(self, s: pe.Session) -> Dict[str, Any]:
        race_km = round(float(self.inputs.distance_m) / 1000.0, 1) if self.inputs.distance_m else None
        return pb.session_json(s, self.bp.targets, race_km)

    def basis(self) -> Dict[str, Any]:
        bp = self.bp
        return {
            "v0_s": bp.v0,
            "longest_s": bp.longest,
            "ceiling_s": bp.ceiling,
            "biggest_s": bp.biggest,
            "weeks": {
                w.start.isoformat(): {"base_s": pr.sw(w).base}
                for w in self.weeks
                if w.kind == "normal" and not w.history
            },
        }

    def week_block(self, w: pe.Week) -> Dict[str, Any]:
        longs = [pb.ride_seconds(s) for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
        return {
            "unit": "min",
            "target": pb.minutes(self.target(w)),
            "planned": pb.minutes(pr.planned_s(w)),
            "long": pb.minutes(max(longs)) if longs else None,
        }

    def easy_floor(self, s: Optional[pe.Session] = None) -> float:
        # an easy ride that stands for two 45-minute rides keeps their floor (BikePlan.easy_floors, final5 open 1)
        return pr.easy_floor(self.bp, s)

    def shorter(self, s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
        return pr.shorter_by(s, by, floor)

    def fewer_reps(self, s: pe.Session) -> Optional[pe.Session]:
        return pr.fewer_reps(s)

    def long_floor(self, w: pe.Week, s: pe.Session) -> float:
        return pr.long_floor(w, s, self.rules)

    def easy_share_ok(self, sessions: Sequence[pe.Session]) -> bool:
        return pr._hard_share_ok(sessions)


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
        plan_like = {
            "_check": {
                "weeks": parts.weeks,
                "ctx": parts.ctx,
                "basis": lambda: plan_swim.basis_of(parts.ctx, parts.weeks, parts.start),
            }
        }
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
        return {
            "unit": "m",
            "target": int(round(self.target(w))),
            "planned": plan_swim.shown_m(swims),
            "long": int(round(max(longs))) if longs else None,
        }

    def easy_floor(self, s: Optional[pe.Session] = None) -> float:
        return float(plan_swim.swim_rules(self.parts.ctx.rules)["floor_m"])

    def shorter(self, s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
        return plan_swim.shorter_by(s, by, floor, self.parts.ctx)

    def easy_share_ok(self, sessions: Sequence[pe.Session]) -> bool:
        return plan_swim._hard_share_ok(sessions, self.parts.ctx.rules)

    def long_floor(self, w: pe.Week, s: pe.Session) -> float:
        # the swim planner's own floor (never under long_min_m, 1500 m) and rule 1 of the swims (owner decision
        # for 1.2.0): never under the week's other swims. Without them the combined cap cut a reduced week's
        # 1500 m long swim to 900 m beside 1200-1500 m easy and technique swims
        return plan_swim.long_floor(w, s, self.rules)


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
        days = [
            d
            for d in w.days()
            if d.weekday() in i.run_days
            and d.weekday() not in i.rest_days
            and (ctx.opens_after or ctx.snapshot.today) < d < i.race_date
            and d not in i.blocked_dates
        ]
        ran = {s.date for s in w.sessions if s.sport == "run" and s.counts}
        full = [d for d in days if d not in ran and layout._used(d, "run") >= 2]
        if not full:
            continue
        held = " and ".join(d.isoformat() for d in full)
        x["detail"] = (
            f"{held} already hold{'s' if len(full) == 1 else ''} two sessions of the other sports (at "
            f"most two a day), so the runs have {len(ran & set(days))} of the week's {len(days)} run days: "
            f"{x['detail']}"
        )


class RunPlanner(SportPlanner):
    sport = "run"
    run_ctx: pe.Context

    def plan(self, layout: MultiLayout, snap: pe.Snapshot, born: Optional[dt.date]) -> None:
        rules = _run_rules(self.rules)
        self.weeks, self.run_ctx = pe._build_core(self.inputs, snap, rules, born, None, layout=layout)
        self.ctx = self.run_ctx
        _say_full_run_days(layout, self.weeks, self.run_ctx)
        if layout.inputs.sport != "run":  # a triathlon's run leg, or runs beside another sport's race
            label = pe.leg_pace_label(self.inputs)
            self.run_ctx.paces.mp_label = label
            # 1.2.0 live test: the MP warnings name the sessions by their band, a standalone race's pace, not the
            # pace of the race the plan is for (a full's taper session read as the triathlon's marathon pace)
            for x in self.run_ctx.warnings:
                if x["id"] in ("mp_below_band", "mp_clamped"):
                    x["detail"] = str(x["detail"]).replace(
                        pe.race_pace_sessions(self.inputs),
                        f"{label[0].upper()}{label[1:]} sessions"
                        + (" (not the triathlon's run pace)" if layout.inputs.sport == "tri" else ""),
                    )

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
        return {
            "km0_m": float(self.run_ctx.km0),
            "longest_m": float(self.run_ctx.longest),
            "ceiling_m": float(ceiling),
            "biggest_m": float(biggest),
            "weeks": {w.start.isoformat(): {"base_m": float(w.base)} for w in self.weeks if w.kind == "normal"},
        }

    def target(self, w: pe.Week) -> float:
        return float(w.target)

    def week_block(self, w: pe.Week) -> Dict[str, Any]:
        runs = [s for s in w.sessions if s.counts and s.sport == "run"]
        longs = [float(s.distance) for s in runs if s.role == "long"]
        return {
            "unit": "km",
            "target": pe.km(w.target),
            "planned": pe.shown_km(runs),
            "long": pe.km(max(longs)) if longs else None,
        }

    def easy_floor(self, s: Optional[pe.Session] = None) -> float:
        return float(self.run_ctx.rules["easy_min_km"]) * 1000.0

    def shorter(self, s: pe.Session, by: float, floor: float) -> Optional[pe.Session]:
        return pe.run_shorter_by(s, by, floor, self.run_ctx)

    def fewer_reps(self, s: pe.Session) -> Optional[pe.Session]:
        return pe._fewer_reps(s, self.run_ctx)

    def easy_share_ok(self, sessions: Sequence[pe.Session]) -> bool:
        return pe._easy_share_ok(sessions, self.run_ctx)

    def long_floor(self, w: pe.Week, s: pe.Session) -> float:
        # the run planner's own floor (pe.run_long_floor): never under the distance's smallest long run
        # (acwr_long_floor_m: 8 km for a 5K, 12 km for a 10K, else 15 km), as the docs' "its sport's floors" say;
        # without it the combined cap cut a 10K's 6 km long run in a B race week to 3.6 km (run.long_cap)
        return pe.run_long_floor(w, s, self.run_ctx)


_SKELETON_KEYS = frozenset(
    {
        "taper_weeks",
        "peak_weeks",
        "base_share_of_rest",
        "normal_weeks_before_deload",
        "b_mini_taper_days",
        "b_recovery_days",
        "b_mini_factor",
        "b_recovery_factor",
    }
)


def _run_rules(rules: Mapping[str, Any]) -> Mapping[str, Any]:
    """The run planner's rules in a multisport plan: its distance's own numbers (long-run caps, quality mix, dose
    caps, peak ceiling) but the shared week grid (no distance's own taper or phase lengths), so every sport's
    planner has the same weeks."""
    by = rules.get("by_distance") or {}
    out = dict(rules)
    out["by_distance"] = {d: {k: v for k, v in own.items() if k not in _SKELETON_KEYS} for d, own in by.items()}
    out["rotate_one_quality"] = True  # 1.2.0 live test B4: one quality run a week rotates its kinds
    return out


def _brick_session(day: dt.date, minutes: int) -> pe.Session:
    """The run off the bike (session-key slot "brick"): an easy-to-steady run of `minutes` (its km follow the
    run planner's easy pace once known)."""
    return pe.Session(
        pe.session_key(day, "brick"),
        day,
        "easy",
        pe.Meters(0.0),
        (pe.Step("interval", "time", float(minutes * 60), "easy"),),
        sport="run",
    )


def _own_fixed(sessions: Iterable[pe.Session], minutes: Callable[[pe.Session], float]) -> List[pe.FixedSession]:
    return [
        pe.FixedSession(s.date, s.sport, s.hard_or_long, False, minutes(s), own=True)
        for s in sessions
        if s.role not in ("race", "b_race") and not s.history
    ]


def _planner_weeks(p: SportPlanner) -> List[pe.Week]:
    return p.parts.weeks if isinstance(p, SwimPlanner) else p.weeks
