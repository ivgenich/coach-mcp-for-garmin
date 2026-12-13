"""Each week's targets (plan_engine, rules 2-4): weekly volume, the long run and the quality sessions.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from plan_engine.rules import _floor_m, EPS_M, km, Meters, QUALITY_ROLES
from plan_engine.planners import by_distance, long_run_weekday
from plan_engine.weeks import (
    Context,
    easy_cap,
    late_full_limit,
    late_long_limit,
    long_cap,
    long_step_start,
    plan_ceiling,
    Week,
)
from plan_engine.calendar import base_floor, calendar_week, closed_days, long_gap, step_counts
from plan_engine.model import _planned, acwr_taken
from plan_engine.cap import _lost_after_cap, enforce_acwr
from plan_engine.history import _derived_base


# warnings that say why a normal week is held under the start (stalled_weeks): the cap on one session, the load
# cap, a dropped long session, blocked days, a calendar long session standing in for the plan's (D-cal)
HOLD_WARNINGS = frozenset(
    {
        "volume_capped",
        "acwr_cut",
        "acwr_floor",
        "acwr_cap",
        "long_dropped",
        "long_swim_dropped",
        "no_runs_blocked",
        "no_rides_blocked",
        "no_swims_blocked",
        "calendar_long",
        "calendar_volume",
    }
)


def stalled_weeks(
    normals: Sequence[Tuple["Week", float, bool]],
    v0: float,
    ceiling: float,
    warnings: Sequence[Mapping[str, Any]],
    unit: str,
    exempt: Callable[["Week"], bool],
) -> List[str]:
    """growth_cap's build-up check (1.2.0 app test): normals are (week, placed, short of its target beyond the
    rounding). A plan of 4 normal weeks or more whose normal weeks all place under 0.9 x the start (never above
    the ceiling) fails, unless each such week that is short of its target is a calendar week (exempt) or carries
    a warning that says why (HOLD_WARNINGS, dated in the week). A plan that never grows from a start below its
    history (a collapsed week 1 every week after followed) cannot pass silently."""
    if len(normals) < 4:
        return []
    need = 0.9 * min(v0, ceiling)
    if max(v for _w, v, _s in normals) >= need - 1e-6:
        return []
    said = {(str(x.get("id")), str(d)) for x in warnings for d in x.get("dates") or []}

    def explained(w: "Week") -> bool:
        days = {d.isoformat() for d in w.days()}
        return exempt(w) or any((h, d) in said for h in HOLD_WARNINGS for d in days)

    silent = [w for w, _v, short in normals if short and not explained(w)]
    if not silent:
        return []
    return [
        f"the normal weeks never reach the start: the biggest places {round(max(v for _w, v, _s in normals))} "
        f"{unit} < 0.9 x {round(min(v0, ceiling))} {unit}, with no warning in week(s) "
        + ", ".join(str(w.number) for w in silent[:5])
    ]


def week_base(target: float, placed: float, n_sessions: int, capacity: Optional[float]) -> Meters:
    """The km the weeks after a normal week grow from: min(target, what the plan placed), where a week with
    calendar items counts what it would have placed without them, and the 100 m rounding of each session is
    not a shortfall."""
    got = placed if capacity is None else max(placed, capacity)
    if got >= target - 100.0 * max(1, n_sessions):
        return Meters(target)
    return Meters(min(target, got))


def quality_credit(w: Week, ctx: Context, got: float) -> float:
    """Release review RL-4: the metres a normal week of a multisport plan (ctx.layout) ends short because its
    quality runs are shorter than the easy runs their days would hold. The layout leaves the run few days beside
    the rides, swims and brick, so its easy runs stop at the easy cap and a quality run (a threshold or interval
    session, shorter than that cap) leaves the week short: without this the weeks after grew from the short week
    and a sprint's targets fell under the start for the rest of the plan. Credited like the swim's and ride's
    SportWeek.credit: the sum of (easy cap - quality run) over the week's quality runs, at most the shortfall
    (target - got), and only when every easy run is at the cap (a week with room on its easy runs was short for
    another reason). 0 outside a multisport plan, in a week the plan does not build (history) or of another kind."""
    if ctx.layout is None or w.kind != "normal" or w.history:
        return 0.0
    cap = float(_floor_m(easy_cap(ctx.paces, ctx.rules)))
    counted = [s for s in w.sessions if s.counts]
    if any(s.role == "easy" and float(s.distance) < cap - 100.0 for s in counted):
        return 0.0
    short = sum(max(0.0, cap - float(s.distance)) for s in counted if s.role in QUALITY_ROLES)
    return max(0.0, min(short, float(w.target) - got))


def assign_targets(
    weeks: List[Week],
    ctx: Context,
    place: Callable[[Week], None],
    capacity: Optional[Callable[[Week], Tuple[float, int]]] = None,
    clean: Optional[Callable[[Week], Callable[[Meters, Meters], float]]] = None,
) -> None:
    """Each week's km and long-run target, then place(week) fills it; the step and the peak long run follow
    the long runs actually placed (a long run that did not fit does not move the step). Weekly km grow from
    what was placed (week_base), so a week the easy-run cap holds below its target does not lift the weeks
    after it. capacity(week) gives (km, sessions) the week would get without its calendar items. clean(week),
    taken before the week is placed, gives the km a clean week of its run days would place at a target and
    long-run target: rule 2's floor (base_floor) is never above it, so the floor lifts a shortfall a fallback
    caused, never one the easy-run cap or the run days repeat every week. Deload, B-race, taper and race weeks
    scale the normal weeks as placed (never the floor above them), and a taper is never above the last normal
    week as placed. A rebuilt plan's past weeks (Week.history) come first: they keep their stored sessions
    (place() only counts them), are never cut, and the chain goes on from them (their stored base when the
    plan carries one)."""
    r = ctx.rules
    ceiling, biggest = plan_ceiling(ctx)
    capped_warned = False
    held: Optional[Dict[str, Any]] = None  # the peak_capped warning that says the ceiling holds the start
    last_normal = ctx.km0
    # the normal weeks as placed (their base before rule 2's floor): what the reduced weeks scale
    last_placed = ctx.km0
    peak_placed = Meters(0.0)
    last_long = long_step_start(ctx)
    gap = False  # a gap week (long_gap) since the last normal week's long run: the next one gets no step
    peak_long = Meters(0.0)
    peak_full = Meters(0.0)  # peak_long as it would be without rule 3's gap: what a reduced week's long_full scales
    prev_week: Optional[Week] = None  # L1: the week before (a deload stays under it, if it was normal)
    for w in weeks:
        if w.kind != "week0" and prev_week is not None and prev_week.kind == "week0":
            prev_week = None
        step_ref = last_long
        w.long_ref = step_ref
        # Reduced weeks scale the longest long run placed so far (before one is placed: what a normal week
        # would allow now), never the longest run of the history, which the caps may have cut.
        ref_long = peak_long if peak_long > 0 else long_cap(ctx, last_normal, step_ref)
        if w.kind != "normal":
            w.long_ref = ref_long
        long_day = w.start + dt.timedelta(days=long_run_weekday(ctx.inputs))
        late = (ctx.inputs.race_date - long_day).days < int(r["late_long_days"])
        late_cap = late_long_limit(ctx, long_day)
        late_full = late_full_limit(ctx, long_day)
        if w.kind == "normal":
            w.target = Meters(last_normal * (1 + float(r["growth_max"])))
            over = w.target > ceiling
            if over:
                w.target = ceiling
            # 1.2.0 live test B4: a triathlon's ramp from the start to the peak (MultiLayout.week_ceiling)
            ramp = getattr(ctx.layout, "week_ceiling", None)
            if ramp is not None and not w.history:
                w.target = Meters(
                    min(float(w.target), max(float(last_normal), float(ramp("run", w, float(ctx.km0), float(ceiling)))))
                )
            # 1.2.0 final review V2-3: peak_capped is dated at the first week the ceiling holds after the ramp
            # (before, the first week growth alone passed it, which the ramp could hold far under it)
            if over and w.target >= ceiling - EPS_M:
                if not capped_warned and ctx.ceiling_note is not None:
                    capped_warned = True
                    ctx.warnings.append(
                        {
                            "id": "peak_capped",
                            "dates": [w.start.isoformat()],
                            "detail": f"weekly km held at {km(ceiling)} km: {ctx.ceiling_note}"
                            + (f", never under the start {km(ctx.km0)} km" if ceiling <= ctx.km0 + EPS_M else "")
                            + "; deloads still apply",
                        }
                    )
                    if ceiling <= ctx.km0 + EPS_M:
                        held = ctx.warnings[-1]
                if not capped_warned:
                    capped_warned = True
                    pc = by_distance(r, ctx.inputs.rules_distance, "peak_ceiling")
                    ctx.warnings.append(
                        {
                            "id": "peak_capped",
                            "dates": [w.start.isoformat()],
                            "detail": f"weekly km held at {km(ceiling)} km, the larger of {pc['of_max_week']} x the "
                            f"biggest week of the last {r['history_weeks']} ({km(biggest)} km) and the start "
                            f"{km(ctx.km0)} km + {pc['over_km0_km']} km; deloads still apply",
                        }
                    )
            long_m = long_cap(ctx, w.target, step_ref, 0.0 if gap else None)
            full_m = long_cap(ctx, w.target, step_ref) if gap else long_m
            if late_cap is not None:
                long_m = Meters(min(long_m, late_cap))
            if late_full is not None:
                full_m = Meters(min(full_m, late_full))
            w.long_target = _floor_m(long_m)
            w.long_full = _floor_m(min(full_m, w.target))
        elif w.kind == "deload":
            w.factor = float(r["deload_factor"])
            w.target = Meters(last_placed * w.factor)
            if (
                prev_week is not None
                and prev_week.kind == "normal"
                and not w.history
                and not any(d in ctx.inputs.blocked_dates for d in prev_week.days())
            ):
                # L1 (1.2.0 decision): under the normal week before it as placed before the load cap's cut
                # (the cap cuts the deload on its own), with what its calendar and rule 7 count
                w.target = Meters(
                    min(
                        float(w.target),
                        max(
                            0.0,
                            _planned(prev_week)
                            + acwr_taken(prev_week)
                            + prev_week.cal_credit
                            + prev_week.b_cut
                            - 100.0,
                        ),
                    )
                )
            w.long_target = _floor_m(ref_long * w.factor)
        elif w.kind == "b_race":
            factors = [ctx.window_factor(d) for d in w.days()]
            w.factor = sum(1.0 if f is None else f for f in factors) / 7.0
            w.target = Meters(last_placed * w.factor)
            w.long_target = _floor_m(ref_long * w.factor)
        elif w.kind == "taper":
            w.factor = float(r["taper_factor"])
            w.target = Meters(min((peak_placed or last_placed) * w.factor, last_placed))
            w.long_target = _floor_m(ref_long * w.factor)
        else:  # race week: no long run
            w.factor = float(r["race_week_factor"])
            # pro rata to the days before the race: no run after it
            w.target = Meters((peak_placed or last_placed) * w.factor * (ctx.inputs.race_date - w.start).days / 7.0)
            w.long_target = Meters(0.0)
        w.long_target = _floor_m(min(w.long_target, w.target))  # never more than the whole week
        if late_cap is not None and w.kind != "normal":
            w.long_target = _floor_m(min(w.long_target, late_cap))
        if w.long_target < float(r["easy_min_km"]) * 1000.0:
            if (
                w.kind == "deload"
                and not w.history
                and w.long_target > 0
                and w.long_ref >= float(r["easy_min_km"]) * 1000.0 - EPS_M
            ):
                # long_said (5.6's sibling, owner's Claude-app test): a deload whose long run the factor takes
                # under the easy minimum says so (the plan's sessions are unchanged)
                ctx.warnings.append(
                    {
                        "id": "long_run_dropped",
                        "dates": [w.start.isoformat()],
                        "detail": (
                            f"week {w.number}: the deload's long run ({km(w.long_target)} km) is under the "
                            f"{km(float(r['easy_min_km']) * 1000.0)} km easy minimum: easy runs instead"
                        ),
                    }
                )
            w.long_target = Meters(0.0)  # no long run under the easy minimum: the easy runs take the week
        if w.kind != "normal":
            w.long_full = w.long_target
            if peak_full > peak_long + EPS_M and w.kind != "race":
                # a gap week lowered the peak long run this week scales: rule 7 cuts from the long run it would
                # scale without the gap (a reduced week left with no long run under the easy minimum included)
                full = Meters(min(peak_full * w.factor, w.target))
                if late_full is not None:
                    full = Meters(min(full, late_full))
                full = _floor_m(full)
                if full >= float(r["easy_min_km"]) * 1000.0:
                    w.long_full = Meters(max(w.long_target, full))
        cap_km: Optional[float] = None
        cap_n = 0
        if (
            w.kind == "normal"
            and capacity is not None
            and not w.history
            and (calendar_week(w, ctx) or closed_days(w, ctx))
        ):
            cap_km, cap_n = capacity(w)
        dry_clean = clean(w) if clean is not None and w.kind == "normal" and not w.history else None
        place(w)
        if not w.history:
            _lost_after_cap(w, ctx)
            enforce_acwr(w, ctx)  # item 12: run km cut (never raised) while the planned ratio passes 1.3
        longs = [s for s in w.sessions if s.role == "long"]
        placed = max((s.distance for s in longs), default=0.0)
        if longs:  # the long run may have moved a day: "late" is decided on the day it is on (fill_week caps it)
            late = (ctx.inputs.race_date - longs[0].date).days < int(r["late_long_days"])
        if w.kind == "normal":
            counted = [s for s in w.sessions if s.counts]
            # an ACWR cut is not a shortfall either (the next week is checked again): the km before it count
            got, n_got = float(sum(s.distance for s in counted)), len(counted)
            if w.acwr_from[0] > got:
                got, n_got = w.acwr_from
            got += w.b_cut  # nor is what rule 7 took off a long run before or after a B race
            # plan_review's cut of a rebuilt week does count: the week grows the next ones at its cut size
            # (review_cut is added back for week_base's rounding allowance, then taken off)
            if not (w.history and w.base_known):
                # (the capacity's own sessions each round down 100 m too: the larger count is the allowance)
                w.base = week_base(w.target, got + w.review_cut, max(n_got, cap_n), cap_km)
                raw = w.base  # the base before the floor: what the reduced weeks scale
                # release review RL-4: a quality run shorter than the easy run its day would hold is no
                # shortfall the weeks after grow from (the base_placed rule: the reduced weeks still scale raw)
                w.q_credit = quality_credit(w, ctx, got) if not w.history else 0.0
                if w.q_credit > 0:
                    w.base = Meters(
                        max(
                            float(w.base),
                            week_base(w.target, got + w.q_credit + w.review_cut, max(n_got, cap_n), cap_km),
                        )
                    )
                floor = min(float(w.target), base_floor(ctx))
                if w.base < floor - EPS_M and dry_clean is not None:
                    # rule 2's floor, at most what a clean week of these run days places at its size: a
                    # shortfall the easy-run cap or the run days would repeat every week is no fallback, and
                    # the weeks after it grow from the km it got
                    long_m = long_cap(ctx, Meters(floor), step_ref, 0.0 if gap else None)
                    if late_cap is not None:
                        long_m = Meters(min(long_m, late_cap))
                    long_m = _floor_m(min(long_m, w.long_target, floor))
                    if long_m < float(r["easy_min_km"]) * 1000.0:
                        long_m = Meters(0.0)
                    floor = min(floor, dry_clean(Meters(floor), long_m))
                w.base = Meters(max(float(w.base), floor))
                if w.review_cut > 0:  # at most what the week has after the cut
                    w.base = Meters(max(0.0, min(w.base - w.review_cut, got)))
                    raw = Meters(max(0.0, min(raw - w.review_cut, got)))
                if w.history and ctx.stored_targets and (ctx.derive_until is None or w.start < ctx.derive_until):
                    w.base = _derived_base(w, ctx, ceiling)
                if not w.history:
                    w.base_placed = Meters(raw) if raw < w.base - EPS_M else None
            # (a stored week keeps the one plan_basis stored with it)
            last_placed = w.base if w.base_placed is None else Meters(min(w.base_placed, w.base))
            last_normal = w.base
            peak_placed = Meters(max(peak_placed, last_placed))
        prev_week = w
        if longs and w.kind == "normal":
            gap = False  # the return week is placed: the +2 km step resumes from it
        elif not longs and long_gap(w, ctx):
            gap = True
        if w.kind == "normal" and not late and longs:
            # the step counts from the last normal week's long run as placed (a cut one included), not the
            # longest so far; one rule 7 holds around a B race is a planned hold, like a reduced week's
            if step_counts(ctx, longs[0], ctx.all_weeks):
                last_long = Meters(placed)
            peak_long = Meters(max(peak_long, placed))
            ctx.peak_long = peak_long
            peak_full = Meters(max(peak_full, placed + max(0.0, float(w.long_full) - float(w.long_target))))
            ctx.peak_full = peak_full
    if held is not None:
        _held_under(held, weeks, ceiling)


def _held_under(held: Dict[str, Any], weeks: Sequence[Week], ceiling: float) -> None:
    """The peak_capped warning of a ceiling held at the start (a triathlon's split under the history) says
    "never under the start", which reads as the weekly km never going under it. When later normal weeks target
    less, following earlier weeks that ended short of their target (volume_capped: the week layout or the run
    days keep them under it, and the weeks after grow from what they placed), the warning names those weeks
    (release review RL-4: a sprint's brick weeks placed less than their target, the later targets fell under the
    start, and the warning still said "held at the start, never under the start"). A quality run shorter than the easy run its day
    would hold is no such shortfall (quality_credit): what is left is the run days the layout leaves, every easy
    run on them at the easy cap."""
    after = held["dates"][0]
    under = [
        w
        for w in weeks
        if w.kind == "normal" and not w.history and w.start.isoformat() > after and w.target < ceiling - 100.0
    ]
    if not under:
        return
    held["detail"] = (
        str(held["detail"]).replace("; deloads still apply", "")
        + f" as a ceiling; {len(under)} normal week(s) from {under[0].start.isoformat()} target less "
        f"(down to {km(min(w.target for w in under))} km): they grow from the weeks before them "
        f"as placed, which ended short of their target with every easy run at the easy cap on the run days "
        f"the week layout leaves (volume_capped; a quality run shorter than an easy run counts as "
        f"placed); deloads still apply"
    )


def quality_base(q: str) -> str:
    """The session role of a quality kind: "<role>_short" -> role."""
    return q[: -len("_short")] if q.endswith("_short") else q


def hard_quality(q: str) -> bool:
    """A quality kind that is a hard session (threshold, intervals, marathon pace, or a short one of them)."""
    return quality_base(q) in QUALITY_ROLES


def assign_quality(weeks: List[Week], ctx: Context) -> None:
    """Each week's quality kinds from the distance's quality_mix (rules v4; the marathon and half table is the
    v3 one): base weeks the first entry for the first half of them, then the second; build and peak weeks the
    entries in turn; taper and race weeks the first. A deload keeps the first kind, a B week none, and
    quality_per_week takes the first ones (race week: its hard kinds; with 0, strides instead).

    A base deload runs the kind of the normal base week before it (the first entry before any; rules v7, the
    owner's 1.2.3 app test, card 3.4): the deload counts in the first half, so with three normal weeks and a
    deload in a base of five or six the change to threshold fell on the deload, the plan's first threshold run in a
    reduced week after three weeks of strides. The normal weeks keep their kinds.

    rotate_one_quality (1.2.0 live test B4, a plan of several sports: plan_multi._run_rules): with one quality
    run a week, a build or peak week takes the phase's threshold and interval kinds in turn (marathon pace stays
    out: a triathlon's run is not run at a standalone race's pace) instead of the first kind every week; before,
    a 70.3's run did the same threshold session every week of its build and peak."""
    mix = ctx.rules["quality_mix"]
    rotate = bool(ctx.rules.get("rotate_one_quality")) and ctx.inputs.quality_per_week == 1
    base_n = sum(1 for w in weeks if w.phase == "base")
    seen = {"base": 0, "build": 0, "peak": 0}
    turn = 0  # the normal build and peak weeks with a quality run so far (rotate_one_quality)
    base_ran: Optional[Tuple[str, ...]] = None  # the kinds of the last normal base week (rules v7)
    for w in weeks:
        q: Tuple[str, ...] = ()
        if w.phase in seen:
            entries = mix[w.phase]
            i = seen[w.phase]
            if w.phase == "base":
                q = tuple(entries[0] if i < (base_n + 1) // 2 or len(entries) < 2 else entries[1])
                if w.kind == "normal":
                    base_ran = q
                elif w.kind == "deload":
                    q = base_ran if base_ran is not None else tuple(entries[0])
            else:
                q = tuple(entries[i % len(entries)])
                kinds = list(dict.fromkeys(k for group in entries for k in group if k in ("threshold", "intervals")))
                if rotate and w.kind == "normal" and len(kinds) > 1:
                    q = (kinds[turn % len(kinds)],)
                    # the turn moves on only in a week whose layout holds a quality run, so a run that takes
                    # turns with the swim week by week still rotates
                    turn += int(getattr(ctx.layout, "week_quality", {}).get(w.start, {}).get("run", 1) > 0)
            seen[w.phase] += 1
        elif w.kind in ("taper", "race"):
            q = tuple(mix[w.kind][0])
        if w.kind == "deload":
            q = q[:1]
        if w.kind == "b_race":
            q = ()
        if w.kind != "race":
            q = q[: max(0, ctx.inputs.quality_per_week)]
        elif any(hard_quality(x) for x in q):
            hard = [x for x in q if hard_quality(x)][: max(0, ctx.inputs.quality_per_week)]
            q = tuple(hard) or ("strides",)
        w.quality = q
