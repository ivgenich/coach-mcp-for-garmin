"""The checks (plan_engine, rules 8 and 9): the invariants on a finished plan, long_said and feasibility.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
import re
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from plan_engine.rules import _floor_m, a_an, EPS_M, km, LONG_YIELD_SHARE, Meters, pace_text, QUALITY_ROLES, RULES
from plan_engine.sessions import hard_seconds
from plan_engine.planners import hms, long_run_weekday, rules_for
from plan_engine.inputs import Override, PlanInputs, Snapshot
from plan_engine.weeks import (
    b_long_limit,
    Context,
    late_long_limit,
    long_cap,
    long_room,
    long_step_start,
    long_time_cap,
    max_long_m,
    NO_DELOAD_BEFORE,
    plan_ceiling,
    SportWeek,
    Week,
)
from plan_engine.paces import corrected_goal_s, race_prediction
from plan_engine.calendar import (
    base_floor,
    calendar_counted_problems,
    CALENDAR_NOUN,
    calendar_week,
    closed_days,
    long_gap,
    step_counts,
)
from plan_engine.model import _built_m, _leaves, acwr_taken, EASY_ROLES, easy_share_over
from plan_engine.cap import acwr_held
from plan_engine.targets import week_base
from plan_engine.fill_parts import _adjacent_ok, _mini_days
from plan_engine.place import long_day_options


# --- invariants (Engine v1 item 9) ----------------------------------------------------------------------------


def _adjacent_hard_pairs(weeks: Sequence[Week], ctx: Context) -> List[Tuple[dt.date, dt.date]]:
    planned = {s.date for w in weeks for s in w.sessions if s.hard_or_long and s.role not in ("race", "b_race")}
    hard = _hard_days(weeks, ctx) | {ctx.inputs.race_date} | {w.race.date for w in ctx.windows}
    out = []
    for d in sorted(hard):
        nxt = d + dt.timedelta(days=1)
        if nxt in hard and (d in planned or nxt in planned):
            out.append((d, nxt))
    return out


def _as_built_week(w: Week, ctx: Context) -> Week:
    """Week `w` as rules 3 and 4 count it after reduce-only overrides (easy, cap_km, cap_long, rest,
    cap_week_km): a session such an override changed counts as it was before it, and a run it removed counts
    too, as the ratio cap counts them (_cap_sessions). So a long run reduced or removed by an override never
    becomes the step reference, and such an override never breaks the step, the long-run cap or 80% easy (it
    warns override_relaxed instead, apply_overrides)."""
    if not ctx.cap_as and not ctx.cap_ghosts:
        return w
    sessions = [dataclasses.replace(ctx.cap_as[s.key], date=s.date) if s.key in ctx.cap_as else s for s in w.sessions]
    sessions += [g for gw, g in ctx.cap_ghosts.values() if gw.start == w.start]
    sessions.sort(key=lambda s: (s.date, s.key))
    return dataclasses.replace(w, sessions=sessions)


def check_invariants(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES, *, as_built: bool = True
) -> List[Dict[str, Any]]:
    """Every rule checked on a finished plan dict (build_plan's answer): [{id, ok, detail}] in a fixed order.
    The plan carries what the checks need ("_check" is internal and never part of the answer). as_built: the
    long-run step and cap and 80% easy count the sessions reduce-only overrides changed or removed as they were
    (_as_built_week); False checks the plan exactly as it is (apply_overrides' warnings)."""
    return [
        {k: v for k, v in i.items() if k != "problems"} for i in _invariant_problems(plan, rules, as_built=as_built)
    ]


def _invariant_problems(
    plan: Mapping[str, Any], rules: Mapping[str, Any] = RULES, *, as_built: bool = True
) -> List[Dict[str, Any]]:
    """check_invariants with every problem of each rule ("problems"; the detail shows the first five)."""
    chk = plan["_check"]
    if chk.get("invariants") is not None:  # v4: a plan of another sport checks its own rules (plan_multi)
        own: List[Dict[str, Any]] = chk["invariants"](plan, rules, as_built)
        return own
    weeks: List[Week] = chk["weeks"]
    ctx: Context = chk["ctx"]
    rules = rules_for(rules, ctx.inputs)
    paces = ctx.paces
    out: List[Dict[str, Any]] = []

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    def planned(w: Week) -> float:
        return sum(s.distance for s in w.sessions if s.counts)

    growth = 1 + float(rules["growth_max"])
    ceiling, _biggest = plan_ceiling(ctx, rules)
    step = float(rules["long_step_m"])
    days_late = int(rules["late_long_days"])
    t_cap = long_time_cap(paces, rules, ctx.inputs.easy_band_slowdown)
    # Recomputed here, not taken from the engine's own bookkeeping: the km the weeks grow from (min of the
    # target and what was placed plus the blocked days' share), and the long run the 2 km step counts from.
    last_normal = float(ctx.km0)
    peak = 0.0
    run_long = float(long_step_start(ctx))
    easy_min_m = float(rules["easy_min_km"]) * 1000.0
    gap = False  # rule 3: a gap week since the last normal week's long run (long_gap): the next one, no step
    peak_long = 0.0
    probs: Dict[str, List[str]] = {
        k: []
        for k in (
            "growth_cap",
            "deload_depth",
            "no_makeup",
            "b_windows",
            "a_taper",
            "long_cap",
            "long_step",
            "easy_share",
            "peak_ceiling",
        )
    }
    prev_reduced = False
    # the last normal week as placed (an ACWR cut and rule 7's cut not counted, as rule 2 counts it) and its
    # 100 m rounding allowance; None when its calendar items, closed days or overrides make it no measure
    prev_got: Optional[Tuple[float, float]] = None
    long_wd = long_run_weekday(ctx.inputs)
    early_normal = early_long = early_clean = 0  # normal weeks 21+ days out: all, with a long run, clean
    for w_now in weeks:
        if w_now.kind == "week0":
            continue
        p = planned(w_now)
        # rules 3 and 4 below on the week as built (reduce-only overrides counted as they were), the rest on it now
        w = _as_built_week(w_now, ctx) if as_built else w_now
        long_s = [s for s in w.sessions if s.role == "long"]
        lmax = max((s.distance for s in long_s), default=0.0)
        step_ref = run_long
        w_step = 0.0 if gap else step
        if max(p, float(w.target)) > ceiling + EPS_M:
            probs["peak_ceiling"].append(f"week {w.number}: {km(max(p, float(w.target)))} km > {km(ceiling)} km")
        if not w.history:
            # the weekly km never collapse (rule 2) and no long run is under the easy minimum (rule 3)
            if w.kind == "normal" and w.number > 1 and float(w.target) <= 0 and ctx.km0 > 0:
                probs["growth_cap"].append(f"week {w.number}: a 0 km target (the weekly km collapsed)")
            for s in long_s:
                if s.distance < easy_min_m - EPS_M:
                    probs["long_cap"].append(
                        f"week {w.number}: long {km(s.distance)} km under the easy minimum {km(easy_min_m)} km"
                    )
        if w.kind == "normal":
            if p > last_normal * growth + EPS_M:
                probs["no_makeup" if prev_reduced else "growth_cap"].append(
                    f"week {w.number}: {km(p)} km > {km(last_normal * growth)} km"
                )
            limit = (
                min(
                    [long_room(ctx, w.target), step_ref + w_step, max_long_m(ctx)]
                    + ([float(t_cap)] if t_cap is not None else [])
                )
                + EPS_M
            )
            if lmax > limit:
                probs["long_cap"].append(
                    f"week {w.number}: long {km(lmax)} km > {km(limit)} km"
                    + (" (the first normal week after a gap: no step)" if gap else "")
                )
            if lmax > step_ref + w_step + EPS_M:
                probs["long_step"].append(
                    f"week {w.number}: long {km(lmax)} km > {km(step_ref)} km"
                    + (" (the first normal week after a gap: no step)" if gap else " + 2 km")
                )
            # the engine's base may only be lower than the target it could have had; before any override it
            # is at most what was placed plus the blocked days' share
            target = min(last_normal * growth, float(ceiling))
            # (what rule 7 took off a long run around a B race is no shortfall either)
            got = w.acwr_from if w.acwr_from[0] > p else (p, sum(1 for s in w_now.sessions if s.counts))
            allowed = (
                week_base(float(w.target), got[0] + w.b_cut + w.q_credit + w.review_cut, got[1], None) - w.review_cut
            )
            if w.review_cut <= 0:
                allowed = max(allowed, min(float(w.target), base_floor(ctx)))
            if (
                not ctx.inputs.overrides
                and not calendar_week(w, ctx)
                and not closed_days(w, ctx)
                and not w.history
                and w.base > allowed + EPS_M
            ):
                probs["growth_cap"].append(f"week {w.number}: grows from {km(w.base)} km, placed {km(p)} km")
            last_normal = min(target, float(w.base))
            peak = max(peak, last_normal)
            prev_got = (
                None
                if ctx.inputs.overrides or calendar_week(w, ctx) or closed_days(w, ctx) or w.history
                else (got[0] + w.b_cut, 100.0 * max(1, got[1]))
            )
            if long_s and (ctx.inputs.race_date - long_s[0].date).days >= days_late:
                # the last normal week's long run as placed, not the longest so far (rule 3; rule 7's holds
                # around a B race leave it)
                if step_counts(dataclasses.replace(ctx, rules=rules), long_s[0], weeks):
                    run_long = lmax
                peak_long = max(peak_long, lmax)
            if (ctx.inputs.race_date - (w.start + dt.timedelta(days=long_wd))).days >= days_late:
                early_normal += 1
                early_long += bool(long_s)
                # clean: a long run was due (a target), its day is still open (not today or earlier: a plan
                # built on the long-run day plans nothing on it), and no blocked date, fixed session or B
                # window took it, nor rule 7 (under 10 days after a full-distance triathlon: an easy run), nor a
                # fixed hard session or race next to every day it may go on (one the day before the week too),
                # nor rule 7's cap holding it under the easy minimum (no long run is planned under it) or under
                # the week's easy runs (1.2.0 final review: the held run is an easy run then, so a week rule 7
                # holds and that has no long run is no missing long run)
                events = {
                    d
                    for d in w.days() + [w.start - dt.timedelta(days=1), w.end + dt.timedelta(days=1)]
                    if ctx.event_hard(d)
                }
                b_cap, soon = b_long_limit(
                    dataclasses.replace(ctx, rules=rules), w.start + dt.timedelta(days=long_wd), weeks
                )
                # nor the long run's yield (_long_run_yields) taking it whole: the km the week keeps for its long
                # run and easy runs beside its quality and strides runs hold no long run and one easy run of the
                # minimum, and the rest beside the long run is over LONG_YIELD_SHARE of the week (a 10 km week
                # of seven run days with a 5 km quality run: its 4 km long run left 1.1 km, so easy runs instead;
                # long_run_dropped). Found when the calendar's weeks (D-cal) left only such weeks
                room = (
                    float(w.target)
                    - w.b_cut
                    - math.fsum(float(s.distance) for s in w.sessions if s.counts and s.role not in ("long", "easy"))
                )
                yielded = (
                    not long_s
                    and w.kind in ("normal", "deload")
                    and room < 2 * easy_min_m - EPS_M
                    and room - float(w.long_target) > LONG_YIELD_SHARE * float(w.target)
                )
                early_clean += (
                    w.long_target > 0
                    and not calendar_week(w, ctx)
                    and not yielded
                    and ctx.runnable(w.start + dt.timedelta(days=long_wd))
                    and any(ctx.runnable(d) for d in w.days())
                    and all(ctx.window_factor(d) is None for d in w.days())
                    and any(
                        w.start <= d <= w.end and ctx.runnable(d) and _adjacent_ok(d, events)
                        for d in long_day_options(w, ctx)
                    )
                    and soon is None
                    and (b_cap is None or (_floor_m(b_cap) >= easy_min_m and bool(long_s)))
                )
            prev_reduced = False
        else:
            prev_reduced = True
            if w.kind == "deload" and p > last_normal * float(rules["deload_factor"]) + EPS_M:
                probs["deload_depth"].append(
                    f"week {w.number}: "
                    + over_text(p / 1000.0, last_normal * float(rules["deload_factor"]) / 1000.0, "km", 1)
                )
            if (
                w.kind in ("deload", "taper")
                and prev_got is not None
                and not w.history
                and not calendar_week(w, ctx)
                and p > prev_got[0] + prev_got[1] + EPS_M
            ):
                # rule 2: a reduced week scales the normal weeks as placed: never above the one before it
                probs["deload_depth" if w.kind == "deload" else "a_taper"].append(
                    f"week {w.number}: {km(p)} km > the last normal week's {km(prev_got[0])} km as placed"
                )
            if w.kind == "b_race" and p > last_normal * w.factor + EPS_M:
                probs["b_windows"].append(
                    f"week {w.number}: " + over_text(p / 1000.0, last_normal * w.factor / 1000.0, "km", 1)
                )
            if w.kind in ("taper", "race"):
                f = float(rules["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if p > (peak or last_normal) * f + EPS_M:
                    probs["a_taper"].append(f"week {w.number}: {km(p)} km > {km((peak or last_normal) * f)} km")
            ref = peak_long if peak_long > 0 else float(long_cap(ctx, Meters(last_normal), Meters(step_ref)))
            if lmax > ref + EPS_M:
                probs["long_step"].append(f"week {w.number}: long {km(lmax)} km in a reduced week")
        # rule 3's gap, from the plan as it is: after a week without a long run (long_gap), the first normal
        # week's long run gets no step; deload and B-race long runs between them change nothing
        if long_s and w.kind == "normal":
            gap = False
        elif not long_s and long_gap(w, ctx):
            gap = True
        hard = sum(hard_seconds(s, paces)[0] for s in w.sessions if s.counts)
        total = sum(hard_seconds(s, paces)[1] for s in w.sessions if s.counts)
        if easy_share_over(hard, total, float(rules["easy_share_min"])):
            probs["easy_share"].append(f"week {w.number}: {round(100 * (1 - hard / total))}% easy")
        # and an easy run in every week with a quality session or a long run, a run day left for one and room in
        # its target for one beside them
        used = {s.date for s in w.sessions}
        fixed_m = sum(_built_m(w, s) for s in w.sessions if s.role in QUALITY_ROLES + ("long",))  # before cuts
        room = w.target - w.b_cut  # plan_review's accepted cap of the week holds it too
        room = min(room, w.review_cap) if w.review_cap is not None else room
        if (
            fixed_m > 0
            and not any(s.role in EASY_ROLES for s in w.sessions)
            and not calendar_week(w, ctx)
            and room - fixed_m >= float(rules["easy_min_km"]) * 1000.0
            and any(ctx.runnable(d) and d not in used and ctx.window_factor(d) is None for d in w.days())
        ):
            probs["easy_share"].append(f"week {w.number}: no easy run")
    if early_clean and not early_long:
        # rule 3: a plan needs long runs (a 5K's and 10K's too: the v4 table gives them long runs and feasibility
        # a longest long run); their fallbacks may drop some, never every one (days_late: the distance's
        # late_long_days, 21 for a marathon or half, 14 for a 5K or 10K)
        probs["long_cap"].append(
            f"no long run in any normal week {days_late} or more days before the race ({early_normal} weeks)"
        )
    for k in ("growth_cap", "no_makeup"):
        add(k, probs[k])
    # deload cadence: at most 3 normal weeks in a row, 4 when a B week or the taper follows
    cad: List[str] = []
    run = 0
    real = [w for w in weeks if w.kind != "week0"]
    for i, w in enumerate(real):
        run = run + 1 if w.kind == "normal" else 0
        nxt = real[i + 1].kind if i + 1 < len(real) else None
        allowed = int(rules["normal_weeks_before_deload"]) + (1 if nxt in NO_DELOAD_BEFORE else 0)
        if run > allowed and w.phase not in ("taper", "race"):
            cad.append(f"week {w.number}: {run} normal weeks in a row")
    add("deload_cadence", cad)
    add("deload_depth", probs["deload_depth"])
    add(
        "deload_lower",
        deload_lower_problems(
            weeks,
            ctx,
            "run",
            lambda x: float(planned(x)),
            lambda x: x.cal_credit + x.b_cut + acwr_taken(x),
            lambda x: 100.0 * max(1, sum(1 for s in x.sessions if s.counts)),
            lambda v: f"{km(v)} km",
        ),
    )
    add("long_cap", probs["long_cap"])
    add("long_step", probs["long_step"])
    # peak long run >= 21 days before the A race and outside the B windows
    days_out = int(rules["late_long_days"])
    late: List[str] = []
    for w in real:
        for s in w.sessions:
            if s.role != "long":
                continue
            cap = late_long_limit(dataclasses.replace(ctx, rules=rules), s.date, weeks)
            if cap is not None and s.distance > cap + EPS_M:
                late.append(f"{s.date.isoformat()}: {km(s.distance)} km within {days_out} days of the race")
            if ctx.window_factor(s.date) is not None:
                late.append(f"{s.date.isoformat()}: a long run inside a B window")
    add("peak_long_timing", late)
    add("easy_share", probs["easy_share"])
    add("peak_ceiling", probs["peak_ceiling"])
    pairs = _adjacent_hard_pairs(weeks, ctx)
    add("no_adjacent_hard", [f"{a.isoformat()} and {b.isoformat()}" for a, b in pairs])
    bands: List[str] = []
    lo_lim, hi_lim = (float(x) for x in rules["speed_limits_mps"])
    for w in weeks:
        for s in w.sessions:
            for st in _leaves(s.steps):
                band = paces.raw_band(st.band) if st.band else None
                if (
                    band is not None
                    and not (lo_lim <= band[0] <= band[1] <= hi_lim)
                    and f"pace_targets.{st.band}" not in ctx.missing
                ):
                    # outside the speed limits the step has no pace target: only with it listed as missing
                    bands.append(
                        f"{s.key}: {st.band} band {round(band[0], 3)}-{round(band[1], 3)} m/s outside "
                        f"the speed limits, not reported"
                    )
                if st.band in ("easy", "long") and band is not None and paces.mp:
                    # rule 5: easy and long fast ends well slower than marathon pace
                    gap_s = float(rules["pace_anchors"][f"{st.band}_min_s_slower_than_mp"])
                    if 1000.0 / band[1] < 1000.0 / paces.mp + gap_s - 0.5:
                        bands.append(
                            f"{s.key}: {st.band} fast end {pace_text(band[1])}/km within {int(gap_s)} s/km "
                            f"of marathon pace {pace_text(paces.mp)}/km"
                        )
                if st.band and s.role in ("easy", "long") and st.band not in ("easy", "long"):
                    bands.append(f"{s.key}: {st.band} step in {a_an(s.role)} run")
                if s.role in QUALITY_ROLES and st.kind == "interval" and st.band != s.role:
                    bands.append(f"{s.key}: {st.band} work in {a_an(s.role)} session")
    add("bands_match_roles", bands)
    bw: List[str] = []
    mini_cap = float(rules["b_race"]["mini_taper_max_km"]) * 1000.0
    for w in weeks:
        for s in w.sessions:
            wf = ctx.window_factor(s.date)
            if wf is None or s.role in ("b_race", "race"):  # a B recovery may reach the A race day
                continue
            mini = s.date in _mini_days(ctx)
            if s.role not in (("strides", "easy") if mini else ("easy",)):
                bw.append(f"{s.date.isoformat()}: {s.role} in a B window")
            if mini and s.distance > mini_cap + EPS_M:
                bw.append(f"{s.date.isoformat()}: {km(s.distance)} km in a B race week > {km(mini_cap)} km")
    # rule 7: the long run 5-13 days before a B race and the first one after it
    b_ctx = dataclasses.replace(ctx, rules=rules)
    for w in real:
        for s in w.sessions:
            if s.role != "long":
                continue
            b_limit, soon = b_long_limit(b_ctx, s.date, weeks, skip=s)
            if soon is not None:
                bw.append(f"{s.date.isoformat()}: a long run {(s.date - soon.date).days} days after {a_an(soon.kind)}")
            if b_limit is not None and s.distance > b_limit + EPS_M:
                bw.append(f"{s.date.isoformat()}: long {km(s.distance)} km around a B race > {km(b_limit)} km")
    add("b_windows", bw + probs["b_windows"])
    add("a_taper", probs["a_taper"])
    lq: List[str] = []
    quals = [s for w in weeks for s in w.sessions if s.role in QUALITY_ROLES]
    for s in quals:
        if 0 <= (ctx.inputs.race_date - s.date).days < int(rules["last_quality_days_before_race"]):
            lq.append(f"{s.date.isoformat()}: quality {(ctx.inputs.race_date - s.date).days} days before the race")
    add("last_quality", lq)
    rd: List[str] = []
    days_seen: Dict[dt.date, int] = {}
    for w in weeks:
        for s in w.sessions:
            if s.role in ("b_race", "race"):  # a race on the calendar may be the race itself
                continue
            days_seen[s.date] = days_seen.get(s.date, 0) + 1
            if s.date.weekday() in ctx.inputs.rest_days or s.date in ctx.inputs.blocked_dates:
                rd.append(f"{s.date.isoformat()}: a run on a rest day or blocked date")
    add("rest_days", rd)
    keys_seen: Dict[str, int] = {}
    for w in weeks:
        for s in w.sessions:
            keys_seen[s.key] = keys_seen.get(s.key, 0) + 1
    add(
        "one_run_per_day",
        [f"{d.isoformat()}: {n} runs" for d, n in sorted(days_seen.items()) if n > 1 or (n >= 1 and ctx.fixed_run(d))]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys_seen.items()) if n > 1],
    )  # session_key is per day
    if ctx.load is None or not ctx.load.enforced:  # v2
        reason = ctx.load.reason if ctx.load is not None else None
        out.append({"id": "acwr_cap", "ok": True, "not_enforced": True, "detail": f"not enforced: {reason}"})
    else:
        held, bad = acwr_held(weeks, ctx)
        add("acwr_cap", bad)
        if held:  # allowed (nothing left to cut for them), but listed: ok is never read as "all under the cap"
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r, _o in held]
    # D-cal (1.2.0 app test 1.5): a long calendar run is the week's long run
    add(
        "calendar_counted",
        calendar_counted_problems(
            [w for w in weeks if w.kind != "week0"],
            (f for fs in ctx.fixed.values() for f in fs),
            lambda w, _s: float(w.long_target),
        ),
    )
    out.append(
        long_said(
            weeks,
            plan.get("warnings") or ctx.warnings,
            "run",
            small=lambda w: long_rule_small(w, "run", float(rules["easy_min_km"]) * 1000.0),
            exempt=lambda w: _long_exempt(w, ctx, "run"),
        )
    )
    return out


# --- long_said (owner's Claude-app test, 5.6 and 5.1): a week of a sport with long sessions holds one or says why --

# the warnings that say why a normal or deload week of a sport has no long session (says_long_gone)
LONG_GONE_WARNINGS: Dict[str, FrozenSet[str]] = {
    "run": frozenset(
        {
            "long_dropped",
            "long_run_dropped",
            "b_race_capped",
            "b_race_long_recovery",
            "long_run_acwr_cut",
            "calendar_long",
            "calendar_volume",
        }
    ),
    "bike": frozenset({"long_dropped", "long_ride_dropped", "b_race_capped", "calendar_long", "calendar_volume"}),
    "swim": frozenset({"long_dropped", "long_swim_dropped", "volume_capped", "calendar_long", "calendar_volume"}),
}
LONG_NOUN = {"run": "long run", "bike": "long ride", "swim": "long swim"}


def says_long_gone(x: Mapping[str, Any], sport: str) -> bool:
    """Warning x says why a week has no long `sport` session: the load cap's cut (acwr_cut), the sport's own ids
    (LONG_GONE_WARNINGS); a long_dropped only when it names the sport (a plan of several sports: "long bike
    session"; a planner's own: "long run", "long ride"), a swim's volume_capped only for a week with no swim, a
    calendar_long of the sport (D-cal: a calendar session at least 0.8 x the week's long target, though
    get_daily_status does not call it long, stands in for the week's long session; or the week's days for one are
    within 2 days of another week's long calendar session)."""
    wid, detail = str(x.get("id")), str(x.get("detail"))
    if wid == "acwr_cut":
        return acwr_cut_names_long(detail, sport)
    if wid not in LONG_GONE_WARNINGS[sport]:
        return False
    if wid == "calendar_long":
        return f"long {CALENDAR_NOUN[sport]}" in detail
    if wid == "calendar_volume":  # C1: the calendar's sessions leave the week too small for a long session
        return f"no long {CALENDAR_NOUN[sport]} of the plan" in detail
    if wid == "long_dropped":
        return f"long {sport} " in detail or LONG_NOUN[sport] in detail
    if wid == "volume_capped":
        return "no swim this week" in detail
    return True


# the start of each one-sport planner's acwr_cut detail ("run km cut from ...", "ride time cut ...", "swim metres ...")
_ACWR_CUT_HEAD = {"run": "run km cut", "bike": "ride time cut", "swim": "swim metres cut"}


def acwr_cut_names_long(detail: str, sport: str) -> bool:
    """An acwr_cut detail cuts `sport`'s long session (verifier of final7, V2-F7: any acwr_cut excused any sport's
    missing long session in long_said): a plan of several sports names "<sport> long <date>"; a one-sport
    planner's own cut ("run km cut ...", "ride time cut ...", "swim metres cut ...") names "long run", "long
    ride" or a swim's "long <date>"."""
    if f"{sport} long " in detail:
        return True
    if not detail.startswith(_ACWR_CUT_HEAD[sport]):
        return False
    return LONG_NOUN[sport] in detail or re.search(r"[(,] ?long \d{4}-", detail) is not None


def _long_exempt(w: Week, ctx: Context, sport: str) -> bool:
    """A week long_said does not ask a long session of: a B race in it or its day book's long or hard calendar
    session of the sport on its days or the day before or after (the calendar's own long session, the hard-day
    spacing), a run's rule 7 (an easy run for the long run soon after a B race), a blocked date, or an edit of the
    athlete's there."""
    days = w.days()
    if any(ctx.b_race_on(d) is not None for d in days) or any(d in ctx.inputs.blocked_dates for d in days):
        return True
    near = [w.start - dt.timedelta(days=1)] + days + [w.end + dt.timedelta(days=1)]  # the spacing's neighbours
    if any(f.sport == sport and (f.long or f.hard) and not f.own for d in near for f in ctx.fixed.get(d, ())):
        return True
    if sport == "run" and ctx.windows and any(b_long_limit(ctx, d)[1] is not None for d in days):
        return True  # rule 7: the first days after a B race hold an easy run for the long run
    return edited_week(w, ctx.inputs.overrides, sport)


def edited_week(w: Week, overrides: Iterable[Override], sport: str) -> bool:
    """An edit of the athlete's (given, applied or not: the edit itself is checked against the plan's rules) of
    `sport` (or of no sport) touches week w: long_said asks the week for no long session then (the edit says
    why)."""
    days = w.days()
    for o in overrides:
        day = o.date
        if day is None and len(o.key) >= 8 and o.key[:8].isdigit():
            day = dt.date(int(o.key[:4]), int(o.key[4:6]), int(o.key[6:8]))
        if o.sport in (None, sport) and (
            day in days or o.date_b in days or o.week_start == w.start or o.kind == "long_run_day"
        ):
            return True
    return False


def long_rule_small(w: Week, sport: str, low: float) -> bool:
    """long_said's small(week) of a sport's own week w: a normal week whose long target is under `low` (the
    shortest long session its planner places), a deload whose long_ref (the long session it scales) is."""
    if sport == "run":
        ref = float(w.long_target if w.kind == "normal" else w.long_ref)
    else:
        sw = w.volumes.get(sport) or SportWeek()
        ref = float(sw.long_target if w.kind == "normal" else sw.long_ref)
    return ref < low - 1e-6


def long_said(
    weeks: Sequence[Week],
    warnings: Sequence[Mapping[str, Any]],
    sport: str,
    *,
    kind_of: Optional[Callable[[Week], str]] = None,
    small: Optional[Callable[[Week], bool]] = None,
    exempt: Optional[Callable[[Week], bool]] = None,
    rule: str = "long_said",
) -> Dict[str, Any]:
    """The plan-wide check long_said (owner's Claude-app test, 5.6): every normal or deload week of a sport the plan
    gives long sessions to holds a long session of it, or a warning dated in the week says why (says_long_gone).
    A deload week's long swim the deload factor took under the 1500 m minimum went with no word, and so did a
    layout's long ride slot the planner left unused. kind_of(week): the week's kind on the sport's own grid
    (its B weeks); small(week): a week with no long session by the sport's own rule 3, which needs no word (a
    normal week's long target under the shortest long session the planner places; a deload's long_ref, the long
    session it scales, under it: no long session before it); exempt(week): a week whose calendar, B race,
    blocked dates or the athlete's edits say why."""
    problems: List[str] = []
    mine = [s for w in weeks for s in w.sessions if (s.sport or "run") == sport]
    if not any(s.role == "long" for s in mine):
        return {"id": rule, "ok": True, "detail": "", "problems": []}
    said = {d for x in warnings if says_long_gone(x, sport) for d in x.get("dates") or []}
    for w in weeks:
        kind = kind_of(w) if kind_of is not None else w.kind
        if w.history or kind not in ("normal", "deload"):
            continue
        if any(s.role == "long" and (s.sport or "run") == sport for s in w.sessions):
            continue
        if any(d.isoformat() in said for d in w.days()):
            continue
        if (small is not None and small(w)) or (exempt is not None and exempt(w)):
            continue
        problems.append(f"week {w.number} ({kind}): no {LONG_NOUN[sport]} and no warning says why")
    return {"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def deload_lower_problems(
    weeks: Sequence[Week],
    ctx: Context,
    sport: str,
    amount: Callable[[Week], float],
    credit: Callable[[Week], float],
    slack: Callable[[Week], float],
    unit: Callable[[float], str],
) -> List[str]:
    """The invariant deload_lower (L1, 1.2.0 decision): a deload week of `sport` places no more than the normal
    week right before it as placed (amount) with what that week counts besides (credit: its calendar's share,
    rule 7's cut; the load cap's cut, which can come after the deload was placed: a later pass, or a plan of
    several sports' combined cap),
    within slack(deload) of rounding. Not for a week kept as stored, nor a pair the athlete's edits, a blocked date
    or a B race touches (they say why themselves)."""
    out: List[str] = []
    real = [w for w in weeks if w.kind != "week0"]
    for prev, w in zip(real, real[1:]):
        if prev.kind != "normal" or w.kind != "deload" or w.history or prev.history:
            continue
        days = prev.days() + w.days()
        if (
            any(d in ctx.inputs.blocked_dates or ctx.b_race_on(d) is not None for d in days)
            or edited_week(prev, ctx.inputs.overrides, sport)
            or edited_week(w, ctx.inputs.overrides, sport)
        ):
            continue
        # a plan of several sports routes the edits to the planners, whose own inputs hold none: the applied ones
        # and the sessions an edit changed or removed
        edits = list(ctx.applied_overrides)
        edited = set(ctx.cap_as) | set(ctx.cap_ghosts)
        if (
            edited_week(prev, edits, sport)
            or edited_week(w, edits, sport)
            or any(s.key in edited for s in prev.sessions + w.sessions)
        ):
            continue
        have, ref = amount(w), amount(prev) + credit(prev)
        if have > ref + slack(w) + 1e-6:
            out.append(
                f"week {w.number}: the deload places {unit(have)}, more than the normal week before it ({unit(ref)})"
            )
    return out


# --- feasibility (Engine v1 item 8) ---------------------------------------------------------------------------


def feasibility(
    inputs: PlanInputs,
    snap: Snapshot,
    weeks_to_race: Optional[int],
    peak_km: Optional[float],
    longest_planned_km: Optional[float],
    km0_km: Optional[float],
    rules: Mapping[str, Any] = RULES,
) -> Dict[str, Any]:
    """Checks that warn or fail; never changes the plan. verdict: feasible | ambitious | unrealistic."""
    f = rules["feasibility"][inputs.rules_distance]
    dist = inputs.race_m
    lt = snap.lt_speed_mps
    pred = race_prediction(inputs, snap)
    goal = inputs.goal_time_s
    checks: List[Dict[str, Any]] = []
    missing: List[str] = []

    def check(cid: str, level: str, failed: bool, value: Any, limit: Any) -> None:
        checks.append({"id": cid, "level": level, "ok": not failed, "value": value, "limit": limit})

    if weeks_to_race is not None:
        check("weeks", "fail", weeks_to_race < int(f["min_weeks"]), weeks_to_race, int(f["min_weeks"]))
    if km0_km is not None:
        check("base_km", "warn", km0_km < float(f["min_km0"]), km0_km, float(f["min_km0"]))
    if peak_km is not None:
        check("peak_km", "warn", peak_km < float(f["min_peak_km"]), peak_km, float(f["min_peak_km"]))
    if longest_planned_km is not None:  # None: unknown (no plan); 0: the plan has no long run, not feasible
        check(
            "long_run_km",
            "warn" if longest_planned_km > 0 else "fail",
            longest_planned_km < float(f["min_long_km"]),
            longest_planned_km,
            float(f["min_long_km"]),
        )
    if goal:
        if lt is not None:
            ratio = round((dist / goal) / lt, 3)
            check("goal_vs_threshold", "fail", ratio > float(f["max_goal_of_lt"]), ratio, float(f["max_goal_of_lt"]))
        else:
            missing.append("goal_vs_threshold")
        if pred:
            pct = round(100.0 * (pred - goal) / pred, 1)
            fr = rules["feasibility"]
            check("goal_vs_prediction", "warn", pct > float(fr["ambitious_pct"]), pct, float(fr["ambitious_pct"]))
            check("goal_unrealistic", "fail", pct > float(fr["unrealistic_pct"]), pct, float(fr["unrealistic_pct"]))
        else:
            missing.append("goal_vs_prediction")
    corrected = corrected_goal_s(inputs, snap, rules)  # marathon_pace() uses it too
    failed = [c for c in checks if not c["ok"]]
    verdict = "unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible"
    return {
        "verdict": verdict,
        "checks": checks,
        "corrected_goal_s": corrected,
        "corrected_goal": hms(corrected) if corrected else None,
        "missing": missing,
    }


def _hard_days(weeks: Sequence[Week], ctx: Context) -> Set[dt.date]:
    out = {s.date for w in weeks for s in w.sessions if s.hard_or_long}
    return out | {d for d in ctx.fixed if ctx.fixed_hard(d)}


def over_text(value: float, limit: float, unit: str, digits: int = 0) -> str:
    """ "value unit > limit unit" for an invariant's problem, with one or two more digits while the two would read
    the same (live test B13: "385 min > 385 min")."""
    d = digits
    while d < digits + 2 and round(value, d) == round(limit, d):
        d += 1

    def text(x: float) -> str:
        return f"{x:.{d}f}" if d else str(int(round(x)))

    return f"{text(value)} {unit} > {text(limit)} {unit}"


def _classified(plan: Mapping[str, Any], rules: Mapping[str, Any]) -> List[Tuple[Dict[str, Any], List[str], List[str]]]:
    """merged_invariants' split: (_invariant_problems' entry, its new problems, its history problems)."""
    weeks: List[Week] = plan["_check"]["weeks"]
    ctx: Context = plan["_check"]["ctx"]
    today = ctx.snapshot.today
    cut = [
        dataclasses.replace(w, sessions=[s for s in w.sessions if s.date <= today]) for w in weeks if w.start <= today
    ]
    before = {
        i["id"]: set(i.get("problems") or [])
        for i in _invariant_problems({"_check": {"weeks": cut, "ctx": ctx}}, rules)
    }
    added_quality = {w.number for w in weeks for s in w.sessions if s.date > today and s.role in QUALITY_ROLES}

    def old(rule: str, problem: str) -> bool:
        if problem in before.get(rule, set()):
            return True
        if rule != "easy_share" or not problem.startswith("week ") or ":" not in problem:
            return False
        subject = problem.split(":", 1)[0]
        number = subject.split(" ", 1)[1]
        return (
            number.isdigit()
            and int(number) not in added_quality
            and any(p.split(":", 1)[0] == subject for p in before.get(rule, set()))
        )

    out: List[Tuple[Dict[str, Any], List[str], List[str]]] = []
    for i in _invariant_problems(plan, rules):
        problems = list(i.get("problems") or [])
        history = [p for p in problems if old(i["id"], p)]
        out.append((i, [p for p in problems if p not in history], history))
    return out
