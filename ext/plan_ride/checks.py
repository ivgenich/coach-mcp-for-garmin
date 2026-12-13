"""The ride planner's checks: the invariants of a bike plan, feasibility, and the plan rules on a stored bike plan."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sports

from plan_ride.state import BikePlan, EPS_S, planned_s, ride_days, sw
from plan_ride.targets import base_floor, growth_limit, long_cap, long_room, step_counts, week_base
from plan_ride.fill_easy import calendar_share
from plan_ride.fill import _hard_share_ok, ride_hard_share
from plan_ride.cap import cap_sport


# --- invariants -------------------------------------------------------------------------------------------------


def bike_invariants(bp: BikePlan, weeks: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """Every bike rule checked on the finished plan, recomputed from its rides: [{id, ok, detail, problems}]."""
    r = bp.ctx.rules
    br = pb.RULES
    i = bp.inputs
    out: List[Dict[str, Any]] = []

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    probs: Dict[str, List[str]] = {
        k: [] for k in ("growth_cap", "deload_depth", "a_taper", "long_cap", "long_step", "easy_share", "peak_ceiling")
    }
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
        if w.history:  # a rebuilt plan's ended week: the chain goes on from it as the planner's does (its base,
            # its long ride), not checked again
            if w.kind == "normal" and v.base > 0:
                last_normal = v.base
                peak = max(peak, last_normal)
            if (
                w.kind == "normal"
                and longs
                and (i.race_date - longs[0].date).days >= late_days
                and step_counts(bp, longs[0], weeks)
            ):
                last_long = lmax
                peak_long = max(peak_long, lmax)
            continue
        if max(p, v.target) > bp.ceiling + EPS_S:
            probs["peak_ceiling"].append(
                f"week {w.number}: " + pe.over_text(max(p, v.target) / 60.0, bp.ceiling / 60.0, "min")
            )
        if w.kind == "normal":
            allowed = min(growth_limit(bp, last_normal), bp.ceiling)
            if p > allowed + EPS_S:
                probs["growth_cap"].append(f"week {w.number}: " + pe.over_text(p / 60.0, allowed / 60.0, "min"))
            limit = min(long_room(bp, v.target), last_long + float(br["long_step_s"]), bp.cap) + EPS_S
            if lmax > limit:
                probs["long_cap"].append(
                    f"week {w.number}: long ride " + pe.over_text(lmax / 60.0, limit / 60.0, "min")
                )
            if lmax > last_long + float(br["long_step_s"]) + EPS_S:
                probs["long_step"].append(
                    f"week {w.number}: long ride {pb.minutes(lmax)} min > "
                    f"{pb.minutes(last_long)} min + {pb.minutes(float(br['long_step_s']))} min"
                )
            got = (
                w.acwr_from
                if w.acwr_from[0] > p
                else (p, sum(1 for s in w.sessions if s.counts and s.sport == pb.SPORT))
            )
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
            stand_in = max(stand_in, min(float(v.cal_credit), max(0.0, left)))  # C1: every calendar ride counts
            credit = min(
                v.credit, max(0.0, v.target - got[0]), left * calendar_share(bp, w) + float(br["easy_min_s"]) + stand_in
            )
            base = max(week_base(v.target, got[0] + credit, got[1]), min(v.target, base_floor(bp)))
            last_normal = min(allowed, base)
            peak = max(peak, last_normal)
            if longs and (i.race_date - longs[0].date).days >= late_days and step_counts(bp, longs[0], weeks):
                last_long = lmax
                peak_long = max(peak_long, lmax)
        else:
            b_last[w.number] = last_normal  # v4 (step E): a B week's ride time is of the last normal week
            if w.kind == "deload" and p > last_normal * float(r["deload_factor"]) + EPS_S:
                probs["deload_depth"].append(
                    f"week {w.number}: " + pe.over_text(p / 60.0, last_normal * float(r["deload_factor"]) / 60.0, "min")
                )
            if w.kind in ("taper", "race"):
                f = float(r["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if p > (peak or last_normal) * f + EPS_S:
                    probs["a_taper"].append(
                        f"week {w.number}: " + pe.over_text(p / 60.0, (peak or last_normal) * f / 60.0, "min")
                    )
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
        [
            (
                w,
                planned_s(w) / 60.0,
                planned_s(w) + sw(w).credit
                < sw(w).target
                - float(br["round_s"]) * max(1, len([s for s in w.sessions if s.sport == pb.SPORT and s.counts])),
            )
            for w in real
            if w.kind == "normal"
        ],
        bp.v0 / 60.0,
        bp.ceiling / 60.0,
        bp.ctx.warnings,
        "min",
        lambda w: calendar_share(bp, w) > 0 or bool(w.acwr_ops) or w.start <= bp.today,
    )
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
    add(
        "deload_lower",
        pe.deload_lower_problems(
            weeks,
            bp.ctx,
            pb.SPORT,
            lambda x: math.fsum(pb.ride_seconds(s) for s in x.sessions if s.counts),
            lambda x: float(sw(x).cal_credit) + float(sw(x).credit) + pe.acwr_taken(x),
            lambda x: float(pb.RULES["round_s"]) * max(1, sum(1 for s in x.sessions if s.counts)),
            lambda v: f"{pb.minutes(v)} min",
        ),
    )
    add("long_cap", probs["long_cap"])
    add("long_step", probs["long_step"])
    late: List[str] = []
    for w in real:
        for s in w.sessions:
            if s.role != "long" or s.sport != pb.SPORT:
                continue
            if (i.race_date - s.date).days < late_days:
                ref = peak_long or max(
                    [pb.ride_seconds(x) for ww in weeks for x in ww.sessions if x.role == "long" and x.date < s.date]
                    + [bp.longest]
                )
                if ref > 0 and pb.ride_seconds(s) > ref * float(br["late_long_of_peak"]) + EPS_S:
                    late.append(
                        f"{s.date.isoformat()}: {pb.minutes(pb.ride_seconds(s))} min within {late_days} days "
                        f"of the race"
                    )
    add("peak_long_timing", late)
    add("easy_share", probs["easy_share"])
    add("peak_ceiling", probs["peak_ceiling"])
    # the race markers are the athlete's (fuzz cluster E: a B race beside a hard calendar ride is no planned pair),
    # but still hard days a planned hard ride may not touch
    races = ("race", "b_race")
    planned_hard = {s.date for w in weeks for s in w.sessions if s.hard_or_long and s.role not in races}
    hard_days = (
        planned_hard
        | {d for w in weeks for d in w.days() if bp.event_hard(d)}
        | {s.date for w in weeks for s in w.sessions if s.role == "b_race"}
    )
    pairs = [
        (d, d + dt.timedelta(days=1))
        for d in sorted(hard_days)
        if d + dt.timedelta(days=1) in hard_days and (d in planned_hard or d + dt.timedelta(days=1) in planned_hard)
    ]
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
    if bp.ctx.windows:  # v4 (step E): only a plan with a B race to plan around has the rule (the others' list stays)
        add("b_windows", pb.b_window_problems(bp.ctx, weeks, bp.longest, b_last, EPS_S))
    add("a_taper", probs["a_taper"])
    lq = [
        f"{s.date.isoformat()}: quality {(i.race_date - s.date).days} days before the race"
        for w in weeks
        for s in w.sessions
        if s.role in pb.QUALITY_ROLES
        and not s.history
        and 0 <= (i.race_date - s.date).days < int(br["last_quality_days_before_race"])
    ]
    add("last_quality", lq)
    rd = [
        f"{s.date.isoformat()}: a ride on a rest day or blocked date"
        for w in weeks
        for s in w.sessions
        if not s.history
        and s.role not in races  # a race on its day is the athlete's (fuzz cluster C)
        and (s.date.weekday() in i.rest_days or s.date in i.blocked_dates)
    ]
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
    add(
        "one_session_per_sport_per_day",
        [f"{d.isoformat()}: {n} {sport} sessions" for (d, sport), n in sorted(per_day.items()) if n > 1]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys.items()) if n > 1],
    )
    add("max_sessions_per_day", [f"{d.isoformat()}: {n} sessions" for d, n in sorted(count.items()) if n > 2])
    slots = [
        f"{s.key}: {pe.a_an(s.sport)} session in the {s.key.split('-', 1)[1]} slot"
        for w in weeks
        for s in w.sessions
        if plan_sports.sport_of_slot(s.key.split("-", 1)[1]) not in (None, s.sport)
    ]
    add("slot_matches_sport", slots)
    model = bp.ctx.load
    if model is None or not model.enforced:
        out.append(
            {
                "id": "acwr_cap",
                "ok": True,
                "not_enforced": True,
                "detail": f"not enforced: {model.reason if model is not None else None}",
            }
        )
    else:
        held, bad = pe.acwr_held(weeks, bp.ctx, cap_sport(bp))
        add("acwr_cap", bad)
        if held:
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(x, 2)}" for d, x, _o in held]
    # D-cal (1.2.0 app test 1.5): a long calendar ride is the week's long ride
    add(
        "calendar_counted",
        pe.calendar_counted_problems(
            [w for w in weeks if w.kind != "week0"],
            (f for fs in bp.ctx.fixed.values() for f in fs),
            lambda w, _s: float(sw(w).long_target),
        ),
    )
    out.append(
        pe.long_said(
            [w for w in weeks if w.kind != "week0"],
            bp.ctx.warnings,
            pb.SPORT,
            small=lambda w: pe.long_rule_small(w, pb.SPORT, float(pb.RULES["easy_min_s"])),
            exempt=lambda w: pe._long_exempt(w, bp.ctx, pb.SPORT),
        )
    )
    return out


# --- feasibility -------------------------------------------------------------------------------------------------


def feasibility(
    bp: BikePlan, n_weeks: Optional[int], peak_s: Optional[float], long_s: Optional[float]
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
    check(
        "base_min",
        "warn",
        bp.v0_recorded < float(f["min_v0_s"]),
        pb.minutes(bp.v0_recorded),
        pb.minutes(float(f["min_v0_s"])),
    )
    if bp.event_s is None:
        missing += ["long_ride_min", "peak_min"]
    else:
        if long_s is not None:
            need = min(float(f["min_long_of_event"]) * bp.event_s, bp.cap)
            check(
                "long_ride_min",
                "warn" if long_s > 0 else "fail",
                long_s < need - EPS_S,
                pb.minutes(long_s),
                pb.minutes(need),
            )
        if peak_s is not None:
            need = min(float(f["min_peak_of_event"]) * bp.event_s, bp.ceiling)
            # a peak held at the ceiling: each ride's 5-minute rounding is no shortfall (as week_base counts it);
            # without it a triathlon's peak a few minutes under its ride share warned (1.2.0 live test B5's check)
            slack = (
                float(pb.RULES["round_s"]) * max(1, len(ride_days(bp.inputs))) if need >= bp.ceiling - EPS_S else EPS_S
            )
            check("peak_min", "warn", peak_s < need - slack, pb.minutes(peak_s), pb.minutes(need))
    failed = [c for c in checks if not c["ok"]]
    verdict = "unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible"
    return {"verdict": verdict, "checks": checks, "corrected_goal_s": None, "corrected_goal": None, "missing": missing}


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

    return pe.Session(
        str(s.get("key")),
        dt.date.fromisoformat(str(s.get("date"))),
        role,
        pe.Meters(0.0),
        pe.stored_steps(s.get("steps"), band_of),
        sport=pb.SPORT,
    )


def stored_ride_steps(plan: Mapping[str, Any]) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-ride step on a stored plan's rides, as bike_invariants checks it (pe.long_step_chain in
    seconds): from the longest ride of the last 8 weeks (long_start_s when that is under easy_min_s), the reference
    the last normal week's long ride 14 or more days before the race that rule 7 does not hold (step_counts: 5-13
    days before a B race, or the first long ride after one; rules v5, C5). (problems, limits) by week start."""
    br = pb.RULES
    race_day = pe.stored_race_day(plan)
    windows = pe.b_windows_of_answer(plan.get("b_races"))
    weeks = pe.stored_weeks(plan)
    long_days = [
        dt.date.fromisoformat(str(s.get("date")))
        for w in weeks
        for s in pe.stored_sessions(w, pb.SPORT)
        if s.get("role") == "long"
    ]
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
            out["easy_share"][str(w.get("start"))] = (
                f"week of {w.get('start')}: {round(100 * (1 - hard / total))}% easy"
            )
    for start, (long, limit) in stored_ride_steps(plan)[0].items():
        out["long_step"][start] = f"week of {start}: long ride {pb.minutes(long)} min > {pb.minutes(limit)} min"
    return out
