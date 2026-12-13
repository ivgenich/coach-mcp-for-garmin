"""The multisport answer's weeks: merged weeks, JSON, the summary, feasibility, the triathlon long checks and multi_acwr."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_sports
import plan_swim
import plan_tri

from plan_multi.rules import MULTI_RULES, SPORT_ORDER, tri_legs
from plan_multi.layout import long_pair_allowed
from plan_multi.planners import BikePlanner, RunPlanner, SwimPlanner
from plan_multi.cap import MultiPlan


# --- the answer ----------------------------------------------------------------------------------------------------


def merged_weeks(mp: MultiPlan) -> List[pe.Week]:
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
        return {
            "key": s.key,
            "date": s.date.isoformat(),
            "weekday": pe.WEEKDAYS[s.date.weekday()],
            "role": "race",
            "km": pe.km(s.distance),
            "minutes": None,
            "pace": None,
            "hard_or_long": True,
            "structure": f"triathlon: {plan_tri.legs_text(legs)}",
            "steps": [],
            "sport": "tri",
        }
    if s.key.endswith("-brick"):
        out = mp.planners["run"].session_json(s) if "run" in mp.planners else {}
        out["brick"] = True
        return out
    if s.role == "b_race":  # 1.2: as every single-sport plan shows a B race (its kind as the structure)
        return pe.b_race_json(s)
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
            if pw.kind != w.kind:  # 1.2: its own grid (a B race that shapes this sport only, D5)
                sports[sport]["kind"] = pw.kind
    out: Dict[str, Any] = {
        "week": w.number,
        "start": w.start.isoformat(),
        "end": w.end.isoformat(),
        "phase": w.phase,
        "kind": w.kind,
        "target_km": pe.km(w.target) if run is not None else 0.0,
        "planned_km": pe.shown_km(runs) if run is not None else 0.0,
        "long_km": pe.km(max(longs)) if longs else None,
    }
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
        by_sport[sport] = {
            "unit": blocks[0]["unit"] if blocks else None,
            "sessions": len(mine),
            "hard_or_long": len(hard),
            "peak": max(planned, default=None),
            "peak_long": max(longs, default=None),
        }
    if mp.bricks:
        by_sport["brick"] = {"sessions": len([b for b in mp.bricks if any(b in w.sessions for w in real)])}
    run = by_sport.get("run")
    return {
        "peak_km": run["peak"] if run else None,
        "peak_long_km": run["peak_long"] if run else None,
        "weeks": float(len(real)),
        "by_sport": by_sport,
    }


def _recorded_km0(snap: pe.Snapshot, rules: Mapping[str, Any]) -> float:
    """The recorded runs' km a week (the mean of the last km0_weeks), 0 without runs: a multisport plan's run
    planner starts a new runner at MULTI_RULES run_start_m (_run_snapshot), which feasibility does not count."""
    recent = list(snap.week_m)[-int(rules["km0_weeks"]) :]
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
        return pe.feasibility(
            p.inputs, ctx.snapshot, n_weeks, peak, float(long_ or 0.0), _recorded_km0(mp.snap, ctx.rules), ctx.rules
        )
    if isinstance(p, BikePlanner):
        return pr.feasibility(p.bp, n_weeks, float(peak or 0.0) * 60.0, float(long_ or 0.0) * 60.0)
    assert isinstance(p, SwimPlanner)
    return plan_swim.feasibility(
        p.inputs, n_weeks, p.parts.start.v0_raw, peak, float(long_ or 0.0), p.parts.setup, p.parts.ctx.rules
    )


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
    else:  # pragma: no cover - the ride's peak check holds itself to its ceiling
        return c
    if limit >= float(c["limit"]):
        return c
    slack = 100.0 * max(1, n_days)
    reached = float(c["value"]) * (1.0 if unit == "m" else 1000.0) >= ceiling - slack - 1e-6
    note = mp.layout.ceiling_notes.get(sport, f"the {mp.preset} preset's {sport} share of its peak week")
    return {
        **c,
        "ok": reached,
        "limit": limit,
        "detail": f"the planned peak is held at {limit} {unit} by {note}, under the leg's {c['limit']} {unit}",
    }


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
        if share * need >= own - pr.EPS_S:
            return share * need, (
                f"{share:g} x what the race's bike leg needs ({pb.minutes(need)} min: the leg's "
                f"estimated duration, at most the {mp.preset} preset's longest ride)"
            )
        return own, (
            f"{pb.minutes(own)} min, {float(pb.RULES['feasibility']['min_long_of_event']):g} x the bike "
            f"leg's estimated duration ({pb.minutes(float(event_s))} min)"
        )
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
        return own, (f"{pe.km(own)} km, the smallest long run of {name} (the run leg, {pe.km(float(legs.run_m))} km)")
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
        ok = value >= limit - pr.EPS_S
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
            checks += [
                {**tri_long_check(mp, sport, held_peak_check(mp, sport, c)), "level": "warn", "sport": sport}
                for c in own["checks"]
                if c["id"] not in skip
            ]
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
    return {
        "verdict": verdict,
        "checks": checks,
        "corrected_goal_s": corrected,
        "corrected_goal": pe.hms(corrected) if corrected else None,
        "missing": missing,
    }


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


def multi_acwr(mp: MultiPlan) -> Dict[str, Any]:
    model = mp.model
    a = mp.rules["acwr"]
    rules_echo = {k: a[k] for k in sorted(a)}
    if model is None:  # pragma: no cover - build_combined always builds one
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
                shown = [
                    pb.minutes(x) if sport == "bike" else pe.km(x) if sport == "run" else int(round(x))
                    for x in (was, now)
                ]
                parts.append(f"{sport} {role} {day.isoformat()} {shown[0]} -> {shown[1]} {unit}")
            cuts.append(
                {
                    "week": w.number,
                    "sport": sport,
                    "date": w.acwr_first[0].isoformat(),
                    "ratio": round(w.acwr_first[1], 2),
                    "detail": ", ".join(parts),
                }
            )
            mp.warnings.append(
                {
                    "id": "acwr_cut",
                    "dates": [w.start.isoformat()],
                    "detail": (
                        f"week {w.number}: {', '.join(parts)}: the planned acute:chronic ratio reached "
                        f"{round(w.acwr_first[1], 2)} on {w.acwr_first[0].isoformat()} (limit {a['max']})"
                    ),
                }
            )
    model.cuts = cuts
    if model.enforced:
        unplanned = pe.acwr_unplanned_warning(
            [(d, r) for d, r in ratios if r > float(a["max"]) + 1e-9],
            [d for d in over if mp.planned_near(d)],
            a["max"],
            "session",
            pe.has_race(mp.rules),
        )
        if unplanned is not None:
            mp.warnings.append(unplanned)
    if model.enforced and mp.held:
        # F8: the text names what the combined cap never cuts (a quality swim, a normal week's long session), so
        # "nothing left to cut" beside an uncut session is not read as a cut forgotten (a strides run is cut since
        # the owner's Claude-app test, 4, as in a plan of runs only)
        mp.warnings.append(
            {
                "id": "acwr_floor",
                "dates": [d.isoformat() for d, _r in mp.held],
                "detail": (
                    f"the planned acute:chronic ratio stays above {a['max']} (up to {round(max(r for _d, r in mp.held), 2)}) "
                    f"with nothing left to cut (easy sessions at their floors, run and ride quality at its fewest reps, a "
                    f"reduced week's long sessions at their floors, every sport's week not under "
                    f"{a['min_keep_of_target']} x its target; the cap of a plan of several sports never cuts a quality "
                    f"swim or a normal week's long session)"
                    + pe.acwr_calendar_clause(mp.snap.fixed, (d for d, _r in mp.held), int(a["acute_days"]))
                ),
            }
        )
    elif not model.enforced:
        mp.warnings.append({"id": "acwr_not_enforced", "dates": [], "detail": str(model.reason)})
        if over:
            mp.warnings.append(
                {
                    "id": "acwr_high",
                    "dates": [d.isoformat() for d in over],
                    "detail": (
                        f"the planned acute:chronic ratio passes {a['max']} on {len(over)} days (up to "
                        f"{round(top[1], 2) if top else None}); not enforced"
                    ),
                }
            )
    return {
        "enforced": model.enforced,
        "reason": model.reason,
        "rules": rules_echo,
        "load_per_min": {k: round(v, 3) for k, v in model.lpm.items()},
        "checks": model.checks,
        "b_races": pe.b_race_loads(mp.windows, model, mp.rules),
        "cuts": cuts,
        "planned_max": {"ratio": round(top[1], 2), "date": top[0].isoformat()} if top else None,
        "days_over": len(over),
        "held": [{"date": d.isoformat(), "ratio": round(r, 2)} for d, r in mp.held],
    }


def _long_pairs(
    i: pe.PlanInputs, planned: Sequence[pe.Session], cal: Mapping[dt.date, Sequence[pe.FixedSession]]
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
        return (
            len(longs) == 1
            and len(xs) == 1 + (len(bricks) if sport == "bike" else 0)
            and day != i.race_date
            and not any(f.hard or f.long for f in cal.get(day, ()))
        )

    one = dt.timedelta(days=1)
    out: Set[Tuple[dt.date, dt.date]] = set()
    # the long run the day before the long ride only when the athlete chose those days (run_first_given: a
    # triathlon's; never a fitness plan's)
    run_first = (
        {x for x in (i.long_ride_day, i.brick_day) if x is not None} & {i.long_run_day + 1}
        if i.sport == "tri"
        else set()
    )
    for d in sorted(hard):  # the long ride, then the long run the day after: never the other way round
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
        [(s.sport, "long" if s.role == "long" else "quality") for s in hard]
    )
