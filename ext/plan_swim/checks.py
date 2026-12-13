"""The swim planner's checks: the invariants of a swim plan, and the plan rules on a stored swim plan."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_engine as pe
import plan_sport_overrides as pso

from plan_swim.rules import EASY_SWIMS, EPS, QUALITY_SWIMS, SPORT, swim_rules
from plan_swim.pool import band, setup_of_ctx
from plan_swim.place import _fixed_swim, hard_days, long_cap_m
from plan_swim.week_notes import _leaves, calendar_share, week_hard_m
from plan_swim.cap import cap_sport


def stored_swim(s: pe.Session) -> pe.Session:
    """A stored quality swim (pe.history_session) with its steps' bands as planned. The stored JSON gives a pace
    target only to the work (step_json: an easy step has neither speed_mps nor target), and history_session bands
    an untargeted interval step by the session's role, so a stored intervals swim's 600 m easy part read as
    intervals work: a rebuild after it doubled the week's hard metres and failed easy_share (review 1.2.0
    TOOLS-3). An interval step with no speed_mps and no target is easy again; any other swim is unchanged."""
    raw = s.raw.get("steps") if isinstance(s.raw, Mapping) else None
    if s.sport != SPORT or s.role not in QUALITY_SWIMS or not isinstance(raw, list):
        return s
    steps = _rebanded(s.steps, raw)
    return dataclasses.replace(s, steps=steps) if steps is not None else s


def _rebanded(steps: Sequence[pe.Step], raw: Sequence[Any]) -> Optional[Tuple[pe.Step, ...]]:
    """`steps` (read from `raw` by pe.history_session) with an untargeted interval step easy; None when the two
    do not line up (then nothing changes)."""
    entries = [r for r in raw if isinstance(r, Mapping)]
    if len(entries) != len(steps):
        return None
    out: List[pe.Step] = []
    for st, r in zip(steps, entries):
        if st.kind == "repeat":
            inner = r.get("steps")
            kids = _rebanded(st.children, inner if isinstance(inner, list) else [])
            if kids is None:
                return None
            out.append(dataclasses.replace(st, children=kids))
        elif st.kind == "interval" and st.band in QUALITY_SWIMS and "speed_mps" not in r and "target" not in r:
            out.append(dataclasses.replace(st, band="easy"))
        else:
            out.append(st)
    return tuple(out)


# --- invariants -------------------------------------------------------------------------------------------------


def invariant_problems(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = pe.RULES, *, as_built: bool = True
) -> List[Dict[str, Any]]:
    """Every swim rule checked on a finished swim plan: [{id, ok, detail, problems}] in a fixed order. Recomputed
    from the sessions, not from the planner's bookkeeping; the weeks and days a rebuilt plan kept as stored are not
    checked again (they count as neighbours for the hard-day spacing)."""
    weeks: List[pe.Week] = plan["_check"]["weeks"]
    ctx: pe.Context = plan["_check"]["ctx"]
    del as_built
    sr = swim_rules(rules)
    basis = plan["_check"]["basis"]()
    out: List[Dict[str, Any]] = []

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    def swims(w: pe.Week) -> List[pe.Session]:
        return [s for s in w.sessions if s.sport == SPORT and s.counts]

    def planned(w: pe.Week) -> float:
        return math.fsum(float(s.distance) for s in swims(w))

    growth = 1 + float(rules["growth_max"])
    new = float(basis["v0_raw_m"]) < float(sr["min_v0_m"])
    ceiling = float(basis["ceiling_m"])
    step = float(sr["long_step_m"])
    cap = long_cap_m(ctx)
    last_normal = float(basis["v0_m"])
    peak = 0.0
    run_long = float(basis["longest_m"])
    peak_long = 0.0
    p: Dict[str, List[str]] = {
        k: []
        for k in (
            "growth_cap",
            "no_makeup",
            "deload_depth",
            "b_windows",
            "a_taper",
            "long_cap",
            "long_step",
            "easy_share",
            "peak_ceiling",
        )
    }
    prev_reduced = False
    real = [w for w in weeks if w.kind != "week0"]
    for w in real:
        sw = w.volumes.get(SPORT) or pe.SportWeek()
        if w.history:
            if w.kind == "normal" and sw.base > 0:
                last_normal = min(last_normal + float(sr["new_step_m"]) if new else last_normal * growth, sw.base)
                peak = max(peak, last_normal)
            if w.kind == "normal":  # a rebuilt plan's ended week: the next long swim steps from its long swim,
                # as the planner's chain does (else a rebuild after week 3 failed long_step from the start's longest)
                past = [s for s in swims(w) if s.role == "long"]
                if past and (ctx.inputs.race_date - min(s.date for s in past)).days >= int(sr["late_long_days"]):
                    run_long = max(float(s.distance) for s in past)
                    peak_long = max(peak_long, run_long)
            prev_reduced = w.kind != "normal"
            continue
        v = planned(w)
        longs = [float(s.distance) for s in swims(w) if s.role == "long"]
        lmax = max(longs, default=0.0)
        if max(v, float(sw.target)) > ceiling + EPS:
            p["peak_ceiling"].append(f"week {w.number}: {int(max(v, sw.target))} m > {int(ceiling)} m")
        if w.kind == "normal":
            allowed = last_normal + float(sr["new_step_m"]) if new else last_normal * growth
            if v > allowed + EPS:
                p["no_makeup" if prev_reduced else "growth_cap"].append(
                    f"week {w.number}: {int(v)} m > {int(allowed)} m"
                )
            ref = max(run_long, float(sr["long_min_m"]) - step)
            limit = min(max(float(sr["long_share"]) * float(sw.target), float(basis["longest_m"])), ref + step, cap)
            if lmax > limit + EPS:
                p["long_cap"].append(f"week {w.number}: long {int(lmax)} m > {int(limit)} m")
            if lmax > ref + step + EPS:
                p["long_step"].append(f"week {w.number}: long {int(lmax)} m > {int(ref)} m + {int(step)} m")
            if sw.base > max(v, float(sw.target)) + EPS or sw.base > min(allowed, ceiling) + EPS:
                p["growth_cap"].append(f"week {w.number}: grows from {int(sw.base)} m, placed {int(v)} m")
            last_normal = min(min(allowed, ceiling), float(sw.base))
            peak = max(peak, last_normal)
            day = min((s.date for s in swims(w) if s.role == "long"), default=None)
            if day is not None and (ctx.inputs.race_date - day).days >= int(sr["late_long_days"]):
                run_long = lmax
                peak_long = max(peak_long, lmax)
            prev_reduced = False
        else:
            prev_reduced = True
            if w.kind == "deload" and v > last_normal * float(rules["deload_factor"]) + EPS:
                p["deload_depth"].append(
                    f"week {w.number}: " + pe.over_text(v, last_normal * float(rules["deload_factor"]), "m")
                )
            if w.kind == "b_race" and v > last_normal * w.factor + EPS:
                p["b_windows"].append(f"week {w.number}: " + pe.over_text(v, last_normal * w.factor, "m"))
            if w.kind in ("taper", "race"):
                f = float(rules["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if w.kind == "race":
                    f *= (ctx.inputs.race_date - w.start).days / 7.0
                if v > (peak or last_normal) * f + EPS:
                    p["a_taper"].append(f"week {w.number}: {int(v)} m > {int((peak or last_normal) * f)} m")
            ref_l = (
                peak_long
                if peak_long > 0
                else min(
                    max(float(sr["long_share"]) * last_normal, float(basis["longest_m"])),
                    max(run_long, float(sr["long_min_m"]) - step) + step,
                    cap,
                )
            )
            if lmax > ref_l + EPS:
                p["long_step"].append(f"week {w.number}: long {int(lmax)} m in a reduced week")
        hard_m, total = week_hard_m(swims(w))
        if pe.easy_share_over(hard_m, total, float(sr["easy_share_min"])):
            p["easy_share"].append(f"week {w.number}: {round(100 * (1 - hard_m / total))}% easy")
        for s in swims(w):
            if s.role in QUALITY_SWIMS and not s.history:  # a carried swim was checked against its own week
                work = math.fsum(
                    st.value * t for st, t in _leaves(s.steps) if st.kind == "interval" and st.band == s.role
                )
                capped = float(sw.target) * float(sr["dose_caps"][s.role])
                if work > capped + EPS:
                    p["easy_share"].append(f"{s.key}: {s.role} work {int(work)} m > {int(capped)} m")
    p["growth_cap"] += pe.stalled_weeks(
        [
            (
                w,
                planned(w),
                planned(w) < float((w.volumes.get(SPORT) or pe.SportWeek()).target) - 100.0 * max(1, len(swims(w))),
            )
            for w in real
            if w.kind == "normal" and not w.history
        ],
        float(basis["v0_m"]),
        ceiling,
        ctx.warnings,
        "m",
        lambda w: calendar_share(w, ctx) > 0 or bool(w.acwr_ops) or w.start <= ctx.snapshot.today,
    )
    add("growth_cap", p["growth_cap"])
    add("no_makeup", p["no_makeup"])
    cad: List[str] = []
    run = 0
    for i, w in enumerate(real):
        run = run + 1 if w.kind == "normal" else 0
        nxt = real[i + 1].kind if i + 1 < len(real) else None
        allowed_n = int(rules["normal_weeks_before_deload"]) + (1 if nxt in pe.NO_DELOAD_BEFORE else 0)
        if run > allowed_n and w.phase not in ("taper", "race"):
            cad.append(f"week {w.number}: {run} normal weeks in a row")
    add("deload_cadence", cad)
    add("deload_depth", p["deload_depth"])

    def swum(x: pe.Week) -> float:
        return math.fsum(float(s.distance) for s in x.sessions if s.counts and s.sport == SPORT)

    def counted(x: pe.Week) -> float:  # the calendar's metres and the blocked days' share (SportWeek.credit)
        v = x.volumes.get(SPORT) or pe.SportWeek()
        return float(v.cal_credit) + float(v.credit) + pe.acwr_taken(x)

    add(
        "deload_lower",
        pe.deload_lower_problems(
            weeks,
            ctx,
            SPORT,
            swum,
            counted,
            lambda x: 100.0 * max(1, sum(1 for s in x.sessions if s.counts and s.sport == SPORT)),
            lambda v: f"{int(round(v))} m",
        ),
    )
    add("long_cap", p["long_cap"])
    add("long_step", p["long_step"])
    late: List[str] = []
    days_out = int(sr["late_long_days"])
    for w in real:
        for s in swims(w):
            if s.role != "long" or s.history:
                continue
            if (ctx.inputs.race_date - s.date).days < days_out:
                ref = peak_long if peak_long > 0 else float(basis["longest_m"])
                if ref > 0 and s.distance > ref * float(sr["late_long_of_peak"]) + EPS:
                    late.append(f"{s.date.isoformat()}: {int(s.distance)} m within {days_out} days of the race")
            if ctx.window_factor(s.date) is not None:
                late.append(f"{s.date.isoformat()}: a long swim inside a B window")
    add("peak_long_timing", late)
    add("easy_share", p["easy_share"])
    add("peak_ceiling", p["peak_ceiling"])
    hard = hard_days(weeks, ctx)
    planned_hard = {s.date for w in weeks for s in swims(w) if s.hard_or_long and not s.history}
    pairs = [
        (d, d + dt.timedelta(days=1))
        for d in sorted(hard)
        if d + dt.timedelta(days=1) in hard and (d in planned_hard or d + dt.timedelta(days=1) in planned_hard)
    ]
    add("no_adjacent_hard", [f"{a.isoformat()} and {b.isoformat()}" for a, b in pairs])
    bands: List[str] = []
    lo_lim, hi_lim = (float(x) for x in sr["speed_limits_mps"])
    allowed_bands = {
        "easy": {"easy"},
        "technique": {"easy", "drill"},
        "long": {"easy", "long"},
        "threshold": {"easy", "threshold"},
        "intervals": {"easy", "intervals"},
        "race": {"race"},
    }
    for w in weeks:
        for s in w.sessions:
            if s.sport != SPORT or s.history or s.role == "b_race":
                continue
            for st, _t in _leaves(s.steps):
                if st.kind == "rest":
                    continue
                if st.band not in allowed_bands.get(s.role, set()):
                    bands.append(f"{s.key}: {st.band} step in {pe.a_an(s.role)} swim")
                b = band(st.band, setup_of_ctx(ctx), rules)
                if b is not None and not lo_lim <= b[0] <= b[1] <= hi_lim:
                    bands.append(f"{s.key}: {st.band} band outside the speed limits")
            if (
                s.role in QUALITY_SWIMS
                and setup_of_ctx(ctx).threshold_mps is not None
                and band(s.role, setup_of_ctx(ctx), rules) is None
                and "swim_threshold" not in ctx.missing
            ):
                bands.append(f"{s.key}: {s.role} work without its pace target")
    add("bands_match_roles", bands)
    bw: List[str] = []
    for w in weeks:
        for s in w.sessions:
            if s.sport != SPORT or s.history or s.role in ("race", "b_race"):
                continue
            if ctx.window_factor(s.date) is not None and s.role not in EASY_SWIMS:
                bw.append(f"{s.date.isoformat()}: {s.role} swim in a B window")
            if ctx.b_race_on(s.date) is not None:
                bw.append(f"{s.date.isoformat()}: a swim on a B race day")
    add("b_windows", bw + p["b_windows"])
    add("a_taper", p["a_taper"])
    lq = [
        f"{s.date.isoformat()}: quality {(ctx.inputs.race_date - s.date).days} days before the race"
        for w in weeks
        for s in swims(w)
        if s.role in QUALITY_SWIMS
        and not s.history
        and 0 <= (ctx.inputs.race_date - s.date).days < int(sr["last_quality_days_before_race"])
    ]
    add("last_quality", lq)
    rd = [
        f"{s.date.isoformat()}: a swim on a rest day or blocked date"
        for w in weeks
        for s in swims(w)
        if not s.history and (s.date.weekday() in ctx.inputs.rest_days or s.date in ctx.inputs.blocked_dates)
    ]
    add("rest_days", rd)
    per_day: Dict[dt.date, int] = {}
    all_day: Dict[dt.date, int] = {}
    keys: Dict[str, int] = {}
    for w in weeks:
        for s in w.sessions:
            keys[s.key] = keys.get(s.key, 0) + 1
            if s.role in ("race", "b_race"):
                continue
            all_day[s.date] = all_day.get(s.date, 0) + 1
            if s.sport == SPORT:
                per_day[s.date] = per_day.get(s.date, 0) + 1
    one = [
        f"{d.isoformat()}: {n} swims" for d, n in sorted(per_day.items()) if n > 1 or (n >= 1 and _fixed_swim(ctx, d))
    ] + [f"key {k}: {n} sessions" for k, n in sorted(keys.items()) if n > 1]
    add("one_session_per_sport_per_day", one)
    add(
        "max_sessions_per_day",
        [
            f"{d.isoformat()}: {n + len(ctx.fixed.get(d, ()))} sessions"
            for d, n in sorted(all_day.items())
            if n + len(ctx.fixed.get(d, ())) > 2
        ],
    )
    if ctx.load is None or not ctx.load.enforced:
        reason = ctx.load.reason if ctx.load is not None else None
        out.append({"id": "acwr_cap", "ok": True, "not_enforced": True, "detail": f"not enforced: {reason}"})
    else:
        held, bad = pe.acwr_held(weeks, ctx, cap_sport(ctx))
        add("acwr_cap", bad)
        if held:
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r, _o in held]
    # D-cal (1.2.0 app test 1.5): a long calendar swim is the week's long swim
    add(
        "calendar_counted",
        pe.calendar_counted_problems(
            [w for w in weeks if w.kind != "week0"],
            (f for fs in ctx.fixed.values() for f in fs),
            lambda w, _s: float(w.volumes[SPORT].long_target) if SPORT in w.volumes else 0.0,
        ),
    )
    out.append(
        pe.long_said(
            [w for w in weeks if w.kind != "week0"],
            plan.get("warnings") or ctx.warnings,
            SPORT,
            small=lambda w: pe.long_rule_small(w, SPORT, float(sr["long_min_m"])),
            exempt=lambda w: pe._long_exempt(w, ctx, SPORT),
        )
    )
    return out


# --- overrides (v4, step E: plan_sport_overrides) ------------------------------------------------------------------


def invariants_built(plan: Mapping[str, Any], rules: Mapping[str, Any], as_built: bool = True) -> List[Dict[str, Any]]:
    """invariant_problems with the rules that compare weeks counted on the plan as built (a reduce-only override's
    swims as they were, plan_sport_overrides.merged); as_built False: the plan exactly as it is."""
    if not as_built:
        return invariant_problems(plan, rules)
    chk = plan["_check"]
    return pso.merged(
        chk["weeks"], chk["ctx"], lambda ws: invariant_problems({**plan, "_check": {**chk, "weeks": ws}}, rules)
    )


# --- the plan rules on a stored plan (plan_review; plan_engine's "the plan rules on a stored plan") ----------------


def stored_swims(week: Mapping[str, Any]) -> List[pe.Session]:
    """A stored week's swims as a rebuild reads them (pe.history_session, then stored_swim: a quality swim's
    untargeted interval easy), each at its stored metres ("m"; history_session reads the km, rounded to 100 m)."""
    out: List[pe.Session] = []
    for raw in pe.stored_sessions(week, SPORT):
        s = pe.history_session(raw)
        if s is None:
            continue
        m = raw.get("m")
        if isinstance(m, (int, float)) and not isinstance(m, bool):
            s = dataclasses.replace(s, distance=pe.Meters(float(m)))
        out.append(stored_swim(s))
    return out


def stored_swim_steps(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = pe.RULES
) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-swim step on a stored plan's swims, as invariant_problems checks it (pe.long_step_chain in
    metres): from the longest swim of the last 8 weeks, the reference the last normal week's long swim late_long_days
    or more before the race, never under long_min_m - long_step_m. (problems, limits) by week start."""
    sr = swim_rules(rules)
    race_day = pe.stored_race_day(plan)
    chain: List[pe.LongWeek] = []
    for w in pe.stored_weeks(plan):
        longs = [s for s in stored_swims(w) if s.role == "long"]
        lmax = max((float(s.distance) for s in longs), default=None)
        late = bool(longs) and (
            race_day is None or (race_day - min(s.date for s in longs)).days >= int(sr["late_long_days"])
        )
        chain.append(pe.LongWeek(str(w.get("start")), str(w.get("kind")), lmax, late, late))
    raw = plan.get("start")
    longest = raw.get("longest_swim_8w_m") if isinstance(raw, dict) else None
    first = float(longest) if isinstance(longest, (int, float)) and not isinstance(longest, bool) else None
    return pe.long_step_chain(
        chain, float(sr["long_step_m"]), first, EPS, floor=float(sr["long_min_m"]) - float(sr["long_step_m"])
    )


def stored_swim_problems(plan: Mapping[str, Any], rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Dict[str, str]]:
    """Rules 3 and 9 on a stored plan's swims, and the shortest swim: long_step (stored_swim_steps), session_min (an
    easy, technique or long swim under session_min_m, a race week's under race_week_session_min_m, with 100 m of
    slack: a yard pool's sets round down in yards; the planner builds none) and easy_share (week_hard_m of each
    week's swims, 70% easy). {rule: {week start, or a swim's date: detail}}."""
    sr = swim_rules(rules)
    out: Dict[str, Dict[str, str]] = {"long_step": {}, "session_min": {}, "easy_share": {}}
    for w in pe.stored_weeks(plan):
        if w.get("kind") == "week0":
            continue
        swims = stored_swims(w)
        least = float(sr["race_week_session_min_m" if w.get("kind") == "race" else "session_min_m"]) - 100.0
        for s in swims:
            if s.role in ("easy", "technique", "long") and float(s.distance) < least - 1.0:
                out["session_min"][s.date.isoformat()] = f"{s.date.isoformat()}: {int(round(s.distance))} m"
        hard, total = week_hard_m(swims)
        if pe.easy_share_over(hard, total, float(sr["easy_share_min"])):
            out["easy_share"][str(w.get("start"))] = (
                f"week of {w.get('start')}: {round(100 * (1 - hard / total))}% easy"
            )
    for start, (long, limit) in stored_swim_steps(plan, rules)[0].items():
        out["long_step"][start] = f"week of {start}: long {int(round(long))} m > {int(round(limit))} m"
    return out
