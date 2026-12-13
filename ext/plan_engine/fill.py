"""Placement (plan_engine, rules 6, 7 and 11): the sessions of a week laid on its days (fill_week), the fallbacks and
their warnings, the B-race notes, week 0 and the limits report.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import itertools
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from plan_engine.rules import (
    _floor_m,
    a_an,
    EPS_M,
    km,
    LONG_YIELD_SHARE,
    Meters,
    monday,
    QUALITY_ROLES,
    RULES,
    week1_start,
)
from plan_engine.sessions import hard_seconds, make_session, quality_work, Session, session_key, Step
from plan_engine.planners import long_run_weekday
from plan_engine.inputs import FixedSession
from plan_engine.weeks import (
    b_first_long_day,
    B_KIND_TEXT,
    b_long_limit,
    b_long_reason,
    Context,
    easy_cap,
    late_full_limit,
    late_long_limit,
    long_room,
    long_time_cap,
    max_long_m,
    Week,
)
from plan_engine.calendar import (
    calendar_credit,
    CALENDAR_LONG_GAP_DAYS,
    calendar_long_warning,
    calendar_near_warning,
    CALENDAR_NOUN,
    calendar_quality_left,
    calendar_quality_warning,
    calendar_stand_ins,
    calendar_volume_warning,
    calendar_week,
    near_calendar_long,
)
from plan_engine.model import _planned, EASY_ROLES
from plan_engine.targets import hard_quality, quality_base


def _adjacent_ok(day: dt.date, hard_days: Set[dt.date]) -> bool:
    return (day - dt.timedelta(days=1)) not in hard_days and (day + dt.timedelta(days=1)) not in hard_days


def long_day_options(w: Week, ctx: Context) -> List[dt.date]:
    """Rule 6: the days of week `w` its long run may go on, best first: the long-run day, the day before, the
    day after. When the long-run day is a rest day or not a run day, every run day of the week, nearest to it
    first (the later of two equally near), so a weekend rest never leaves the plan without long runs."""
    i = ctx.inputs
    pref = w.start + dt.timedelta(days=i.long_run_day)
    if long_run_weekday(i) == i.long_run_day:
        return [pref, pref - dt.timedelta(days=1), pref + dt.timedelta(days=1)]
    run_days = set(i.run_days) - set(i.rest_days)
    days = [w.start + dt.timedelta(days=k) for k in sorted(run_days)]
    return sorted(days, key=lambda d: (abs((d - pref).days), -d.toordinal()))


def place_week(w: Week, ctx: Context, hard_before: Set[dt.date]) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
    """(long run day, [(quality role, day)]) for week `w`: no two hard-or-long days touch, counting fixed
    sessions, the races and `hard_before` (the plan's hard days so far). Fallbacks, in order: drop Q2, move the
    long run one day, turn Q1 into strides, drop the long run; each adds a warning with dates. A multisport plan
    (ctx.layout) takes its days from the week layout instead (plan_multi.MultiLayout.place)."""
    if ctx.layout is not None:
        placed_days: Tuple[Optional[dt.date], List[Tuple[str, dt.date]]] = ctx.layout.place(w, ctx)
        return placed_days
    days = [d for d in w.days() if ctx.runnable(d)]
    if not days and any(ctx.open_day(d) for d in w.days()):
        # every run day of the week is blocked: one warning, not the fallbacks of a week that has days
        ctx.warnings.append(
            {
                "id": "no_runs_blocked",
                "dates": [w.start.isoformat(), w.end.isoformat()],
                "detail": "no runs planned this week: every run day is a blocked date",
            }
        )
        return None, []
    gap = int(ctx.rules["last_quality_days_before_race"])
    free = [d for d in days if ctx.window_factor(d) is None and (ctx.inputs.race_date - d).days >= gap]
    taken = set(hard_before) | {
        d for d in w.days() + [w.start - dt.timedelta(days=1), w.end + dt.timedelta(days=1)] if ctx.event_hard(d)
    }
    want_long = w.long_target > 0
    options = long_day_options(w, ctx)
    if want_long and w.kind == "b_race":
        want_long = any(d in free for d in options[:3])
    pref = options[0]
    # D-cal: never within CALENDAR_LONG_GAP_DAYS of another week's long calendar run
    near = {d: near_calendar_long(ctx.fixed, "run", d, w, float(w.long_target)) for d in options} if want_long else {}
    long_opts: List[Optional[dt.date]] = (
        [d for d in options if d in free and w.start <= d <= w.end and near.get(d) is None] if want_long else [None]
    )
    # rules v5 (V2-F10): a day with no hard or long calendar session first (the order is otherwise rule 6's): the
    # long run shares a calendar session's day only when no other day fits
    long_opts.sort(key=lambda d: d is not None and ctx.fixed_hard(d))
    if want_long and not long_opts:
        hit = next(
            (f for d in options if d in free and w.start <= d <= w.end for f in [near.get(d)] if f is not None), None
        )
        if hit is not None:  # the days a long run had are all near a calendar long run: said, not long_dropped
            ctx.warnings.append(calendar_near_warning("run", hit, w))
            want_long, long_opts = False, [None]
    hard_q = [q for q in w.quality if hard_quality(q)]
    soft_q = [q for q in w.quality if q == "strides"]

    def try_place(long_day: Optional[dt.date], qs: Sequence[str]) -> Optional[List[Tuple[str, dt.date]]]:
        if long_day is not None and not _adjacent_ok(long_day, taken):
            return None
        used = set(taken) | ({long_day} if long_day else set())
        cands = [d for d in free if d != long_day and d not in used]
        for combo in itertools.combinations(cands, len(qs)):
            busy = set(used)
            ok = True
            for d in combo:
                if not _adjacent_ok(d, busy) or d in busy:
                    ok = False
                    break
                busy.add(d)
            if ok:
                return list(zip(qs, combo))
        return None

    attempts: List[Tuple[Optional[dt.date], List[str], str]] = []

    def moved(day: Optional[dt.date]) -> str:
        # off the long-run day, whatever the reason (blocked, a rest or non-run day, a B window, hard days)
        return "long_moved_" if day is not None and day != pref else ""

    if long_opts:
        for alt in long_opts:
            attempts.append((alt, hard_q, moved(alt).rstrip("_")))
            if len(hard_q) > 1:
                attempts.append((alt, hard_q[:1], moved(alt) + "q2_dropped"))
        for alt in long_opts:
            attempts.append((alt, [], moved(alt) + "q1_to_strides" if hard_q else moved(alt).rstrip("_")))
    if not want_long or not long_opts:
        attempts.append((None, hard_q, "long_dropped" if want_long else ""))
        if len(hard_q) > 1:
            attempts.append((None, hard_q[:1], "long_dropped_q2_dropped" if want_long else "q2_dropped"))
        attempts.append(
            (
                None,
                [],
                ("long_dropped_" if want_long else "") + "q1_to_strides"
                if hard_q
                else ("long_dropped" if want_long else ""),
            )
        )
    for long_day, qs, why in attempts:
        placed = try_place(long_day, qs)
        if placed is None:
            continue
        if why:
            for part in _why_parts(why):
                ctx.warnings.append(
                    {
                        "id": part,
                        "dates": [w.start.isoformat(), w.end.isoformat()],
                        "detail": _long_moved_text(pref, ctx, near.get(pref), long_day)
                        if part == "long_moved"
                        else _FALLBACK_TEXT[part],
                    }
                )
        if "q1_to_strides" in why or (len(qs) < len(hard_q) and not qs):
            soft_q = ["strides"] + soft_q
        # strides: on any free run day left
        used = set(d for _, d in placed) | ({long_day} if long_day else set())
        for q in soft_q[:1]:
            spot = next(
                (d for d in days if d not in used and (ctx.window_factor(d) is None or d in _mini_days(ctx))), None
            )
            if spot is not None:
                placed.append((q, spot))
        return long_day, placed
    # no attempt fits (every long-run day next to a hard calendar session or race): said, not a week without its
    # long run and quality and no word (long_said; a run plan beside hard calendar rides every day)
    for part in (["long_dropped"] if want_long else []) + (["q1_dropped"] if hard_q else []):
        ctx.warnings.append(
            {"id": part, "dates": [w.start.isoformat(), w.end.isoformat()], "detail": _FALLBACK_TEXT[part]}
        )
    return None, []


def _long_moved_text(
    pref: dt.date, ctx: Context, near: Optional[FixedSession] = None, day: Optional[dt.date] = None
) -> str:
    """long_moved's reason: the long-run day blocked, closed to a run (a rest day, the calendar's run, a B race)
    or in a B race's window, or (D-cal) near another week's long calendar run; else the hard-day spacing (re-review
    of the owner's second live test: a long run that left its blocked Sunday said "to keep hard days apart").
    Rules v5 (V2-F10): a long run that moved onto the day of a hard or long calendar session (`day`) says that it
    shares the day: a runs-only plan beside long calendar rides on Saturdays moved the long run from Sunday to
    the ride's Saturday "to keep hard days apart"."""
    shared = [f for f in ctx.fixed.get(day, ()) if f.hard or f.long] if day is not None else []
    if shared:
        f = shared[0]
        return (
            f"the long run moved off its day ({pref.isoformat()}) to {day.isoformat() if day else ''}, the day "
            f"of the {'long' if f.long else 'hard'} {CALENDAR_NOUN.get(f.sport, 'session')} on the calendar: no "
            f"other day of the week keeps it a day apart from the hard and long sessions around it"
        )
    if near is not None:
        return (
            f"the long run moved off its day: {pref.isoformat()} is within {CALENDAR_LONG_GAP_DAYS} days of the "
            f"long run on the calendar on {near.date.isoformat()}"
        )
    if pref in ctx.inputs.blocked_dates:
        return f"the long run moved off its day: {pref.isoformat()} is blocked"
    if not ctx.open_day(pref):
        return f"the long run moved off its day: {pref.isoformat()} is not open for a run"
    if ctx.window_factor(pref) is not None:
        return f"the long run moved off its day: {pref.isoformat()} is in a B race's window"
    return _FALLBACK_TEXT["long_moved"]


_FALLBACK_TEXT = {
    "q2_dropped": "the second quality session did not fit without two hard days in a row",
    "long_moved": "the long run moved one day to keep hard days apart",
    "q1_to_strides": "the quality session became strides to keep hard days apart",
    "q1_dropped": "the quality session did not fit without two hard days in a row, and no strides run took its place",
    "long_dropped": "no day for the long run without two hard days in a row (or the days are blocked)",
}


def _why_parts(why: str) -> List[str]:
    out = []
    for part in ("long_dropped", "long_moved", "q2_dropped", "q1_to_strides"):
        if part in why:
            out.append(part)
    return out


def _week_less_blocked(
    w: Week,
    dry: Week,
    ctx: Context,
    dry_ctx: Context,
    blocked: Set[dt.date],
    fixed: Sequence[Session],
    hard_before: Set[dt.date],
) -> None:
    """Rule 11 for a week whose blocked dates hold only easy or strides runs (or no run) in the same week
    without them (`dry`, filled on dry_ctx): w is that week less the runs on its blocked dates, with every
    warning it gave. A blocked date that holds no run there changes nothing, one that holds an easy or strides
    run removes that run alone; rule 4 (80% easy) then runs on what is left."""
    for f in dataclasses.fields(Week):
        setattr(w, f.name, getattr(dry, f.name))
    kept = {id(s) for s in fixed}
    n_warn = len(ctx.warnings)
    ctx.warnings.extend(dry_ctx.warnings)
    gone = [s for s in w.sessions if s.date in blocked and id(s) not in kept]
    if gone:
        w.sessions = [s for s in w.sessions if all(s is not g for g in gone)]
        long_run = next((s for s in w.sessions if s.role == "long"), None)
        held = (
            float(long_run.distance)
            if long_run is not None
            and any(x["id"] == "b_race_capped" and x["dates"] == [long_run.date.isoformat()] for x in dry_ctx.warnings)
            else None
        )
        _limit_easy_share(w, w.sessions, ctx, estimate_rest=False, extra=fixed, held_long=held)
    _q1_said(w, ctx, n_warn, kept)
    for s in w.sessions:
        if s.hard_or_long:
            hard_before.add(s.date)


def _q1_said(w: Week, ctx: Context, n_warn: int, carried_ids: Set[int]) -> None:
    """Q1 turned into strides, but no strides run was planned (no free run day for it, rule 11's ceiling on a
    day the week leaves without a run when nothing is blocked, a blocked strides day, or a week too small):
    the week's warnings from n_warn on say so."""
    if any(s.role == "strides" and id(s) not in carried_ids for s in w.sessions):
        return
    for k in range(n_warn, len(ctx.warnings)):
        if ctx.warnings[k]["id"] == "q1_to_strides":
            ctx.warnings[k] = {
                "id": "q1_dropped",
                "dates": ctx.warnings[k]["dates"],
                "detail": _FALLBACK_TEXT["q1_dropped"],
            }


def fill_week(
    w: Week,
    ctx: Context,
    hard_before: Set[dt.date],
    index: Dict[str, int],
    carried: Optional[Sequence[Session]] = None,
    past_m: float = 0.0,
) -> None:
    """Week w's sessions. carried (a rebuilt plan's current week, rule 1): the stored sessions of its days up to
    today, kept as they are; only the days after today are planned (ctx.opens_after is today then), around them:
    their hard days count for the spacing, a long run or quality kind among them is not planned again, and the
    days after today get the week's target less past_m (the km of the days up to today)."""
    r, paces = ctx.rules, ctx.paces
    w.easy_runs_fewer = w.easy_runs_merged = 0
    # rule 11: a blocked date drops its share and no other day runs more than it would without the block (a
    # blocked day can take the long run's spot, and an even split of the whole week then tops the split of
    # what the long run left); the same week filled with no blocked dates gives each day's ceiling (0 on a day
    # it leaves without a run: a blocked date that keeps the long run off its day moves no km to a free one)
    ceiling: Optional[Dict[dt.date, float]] = None
    dry: Optional[Week] = None
    w.blocked_lost, w.blocked_dry, w.blocked_capped, w.blocked_moves = [], None, {}, {}
    if any(d in ctx.inputs.blocked_dates for d in w.days()):
        dry_ctx = dataclasses.replace(ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), warnings=[])
        dry = dataclasses.replace(w, sessions=[])
        fill_week(dry, dry_ctx, set(hard_before), dict(index), carried, past_m)
        ceiling = {s.date: float(s.distance) for s in dry.sessions if s.counts}
        # rules v5 (item 5 of the edge cases): a blocked date that takes only an easy or strides run of the week
        # without it (or no run) keeps that week: the long run, the quality sessions and the other easy runs
        # stay as they are there (_week_less_blocked). Before v5 the days were laid out again without the
        # blocked one, so blocking the day of a quality slot too small for its session (an easy run there) moved
        # the long run to a day the week without the block leaves free. (1.2.2 review: the first v5 build kept
        # the layout only and filled the week again, with the long run cut to the length it has after it
        # yields to an easy run; the fill then saw enough km left and never placed that easy run, so a blocked
        # date holding no run took an easy run off another day.)
        blocked = {d for d in w.days() if d in ctx.inputs.blocked_dates}
        ours = [s for s in dry.sessions if s.date in blocked and all(s is not c for c in carried or ())]
        free = _free_dry(w, ctx, dry, dry_ctx, hard_before, index, carried, past_m)
        lost = [
            (s.date, s.role, float(s.distance))
            for s in free.sessions
            if s.date in blocked and s.role in EASY_ROLES and all(s is not c for c in carried or ())
        ]
        if ctx.layout is None and {s.role for s in ours} <= set(EASY_ROLES):
            kept = list(dry.sessions)
            _week_less_blocked(w, dry, ctx, dry_ctx, blocked, list(carried or ()), hard_before)
            w.blocked_lost, w.blocked_dry = lost, kept
            return
        w.blocked_lost, w.blocked_dry = lost, list(dry.sessions)
    fixed = list(carried or [])
    quality, long_target = w.quality, w.long_target
    if carried is not None:
        w.quality = quality_left(w.quality, fixed)
        if any(s.role == "long" for s in fixed):
            w.long_target = Meters(0.0)
    # D-cal (1.2.0 app test 1.5): the calendar's long run is the week's long run, each hard calendar run one of its
    # quality runs; the long run's share of the week stays off the easy runs (cal_credit)
    cal = calendar_stand_ins(ctx.fixed, "run", w, float(w.long_target))
    cal_credit = 0.0
    long_credit = 0.0
    if cal.long is not None and w.long_target > 0:
        # the long run without rule 3's gap (long_full): a blocked date that lowers it moves no km to the easy runs
        cal_credit = long_credit = float(max(w.long_target, w.long_full))
        w.long_target = Meters(0.0)
        ctx.warnings.append(calendar_long_warning("run", cal.longs, cal_credit))
    # C1: every calendar run of the week counts toward its km (calendar_credit), not only a long one's share
    bound = ctx.opens_after or ctx.snapshot.today
    nominal = [
        d
        for d in w.days()
        if d.weekday() in ctx.inputs.run_days
        and d.weekday() not in ctx.inputs.rest_days
        and bound < d < ctx.inputs.race_date
    ]
    easy_speed = paces.mid("easy") if paces.lt is not None else None
    cal_vol, cal_counted = calendar_credit(
        ctx.fixed,
        "run",
        w,
        bound,
        ctx.inputs.race_date,
        float(long_target),
        float(w.target) / max(1, len(nominal)),
        lambda f: f.minutes * 60.0 * easy_speed if f.minutes and easy_speed else None,
    )
    if cal_vol > cal_credit:
        cal_credit = min(float(w.target), cal_vol)
    if cal.hard:
        w.quality, cal_used = calendar_quality_left(w.quality, cal.hard, hard_quality)
        if cal_used:
            ctx.warnings.append(calendar_quality_warning("run", cal_used))
    w.cal_credit = cal_credit
    w.sessions = list(fixed)
    n_warn = len(ctx.warnings)
    try:
        long_day, placed = place_week(w, ctx, hard_before)
        near = near_calendar_long(ctx.fixed, "run", long_day, w, float(w.long_target)) if long_day is not None else None
        if near is not None:  # a week layout's long-run day next to another week's calendar long run
            ctx.warnings.append(calendar_near_warning("run", near, w))
            long_day = None
    finally:
        w.quality, w.long_target = quality, long_target
    sessions: List[Session] = []
    w.b_cut = 0.0
    b_rest = 0.0  # a long run rule 7 holds under the easy minimum: the km it keeps, for the easy runs
    held_long: Optional[float] = None  # a long run rule 7 holds: no easy run that week is longer (live test A5)
    long_most: Optional[float] = None  # the longest the long run may grow to take an easy run's excess (rules v7)
    easy_max = Meters(_floor_m(easy_cap(paces, r)))
    cal_room = float(w.target) - past_m - cal_credit  # C1: the km the calendar leaves the plan's own runs
    long_gone = False
    if long_day is not None and cal_credit > long_credit and w.long_target > _floor_m(max(0.0, cal_room)):
        # C1: the long run fits in what the calendar leaves, or there is none (calendar_volume says so)
        if _floor_m(max(0.0, cal_room)) < float(r["easy_min_km"]) * 1000.0:
            long_day, long_gone = None, True
    if long_day is not None:
        # rule 3 on the day the long run landed (it may have moved into the last 21 days): capped before the
        # 80% easy check and the easy runs, which then fill the week's km
        long_m = w.long_target
        if cal_credit > long_credit:
            long_m = Meters(min(long_m, _floor_m(max(0.0, cal_room))))
        late_cap = late_long_limit(ctx, long_day)
        if late_cap is not None:
            long_m = _floor_m(min(long_m, late_cap))
        # rule 7 around a B race: the km it takes off stay off (b_cut), the easy runs do not fill them; the cut
        # counts from the long run the week would have without rule 3's gap (long_full), so a blocked date
        # that lowers this long run moves no km to the easy runs
        late_full = late_full_limit(ctx, long_day)
        full_m = Meters(max(long_m, _floor_m(min(w.long_full, late_full)) if late_full is not None else w.long_full))
        b_cap, soon = b_long_limit(ctx, long_day)
        role, new_m, rule7_m = "long", long_m, full_m
        if soon is not None:
            role, new_m, rule7_m = "easy", Meters(min(long_m, easy_max)), Meters(min(full_m, easy_max))
        elif b_cap is not None:
            new_m, rule7_m = Meters(min(long_m, _floor_m(b_cap))), Meters(min(full_m, _floor_m(b_cap)))
        dropped = new_m < float(r["easy_min_km"]) * 1000.0  # under the easy minimum: no run that day
        w.b_cut = float(full_m - rule7_m)
        if new_m < long_m:
            ctx.warnings.append(
                {
                    "id": "b_race_capped",
                    "dates": [long_day.isoformat()],
                    "detail": (
                        f"the long run is an easy run: under {r['b_race']['long_after_min_days'][soon.kind]} days "
                        f"after the B race on {soon.date.isoformat()}"
                    )
                    if soon is not None and not dropped
                    else f"the long run is held at {km(new_m)} km, "
                    f"{b_long_reason(ctx, long_day) or 'around a B race'}; the km are not made up"
                    if not dropped
                    else f"no long run: around the B race it would be under {km(r['easy_min_km'] * 1000.0)} km; "
                    f"the km it loses are not made up",
                }
            )
        elif dropped and w.kind in ("normal", "deload"):  # long_said: rule 3's late limit took it under the minimum
            ctx.warnings.append(
                {
                    "id": "long_run_dropped",
                    "dates": [w.start.isoformat()],
                    "detail": (
                        f"week {w.number}: the long run ({km(new_m)} km) is under the {km(r['easy_min_km'] * 1000.0)} km "
                        f"easy minimum: within {r['late_long_days']} days of the race a long run is at most "
                        f"{float(r['late_long_of_peak']):g} x the peak long run; easy runs instead"
                    ),
                }
            )
        if not dropped:
            sessions.append(make_session(session_key(long_day), long_day, role, new_m, paces, r))
            if role == "long" and new_m < long_m:
                held_long = float(new_m)
            elif role == "long" and ctx.long_share_max is None:  # (no triathlon: _cap_at_long_run)
                long_most = _long_most(
                    w,
                    ctx,
                    [
                        float(c)
                        for c in (max(0.0, cal_room) if cal_credit > long_credit else None, late_cap, b_cap)
                        if c is not None
                    ],
                )
        else:
            b_rest = float(rule7_m)  # what rule 7 kept of the long run without the gap (new_m with no gap)
    elif w.long_target <= 0 < w.long_full and not w.history:
        # a reduced week whose long run a gap week took under the easy minimum (long_full: the one it would have
        # without the gap): rule 7 still cuts what it would have cut, so the blocked date moves no km to the
        # easy runs
        day = w.start + dt.timedelta(days=long_run_weekday(ctx.inputs))
        b_cap, soon = b_long_limit(ctx, day)
        full_m = w.long_full
        rule7_m = (
            Meters(min(full_m, easy_max))
            if soon is not None
            else Meters(min(full_m, _floor_m(b_cap)))
            if b_cap is not None
            else full_m
        )
        w.b_cut = float(full_m - rule7_m)
        if w.b_cut > 0:
            b_rest = float(rule7_m)
    for role, day in placed:
        if role == "strides":
            continue
        short = role.endswith("_short")
        real = quality_base(role)
        work = quality_work(real, w.target, r, short=short)
        if work is None:
            ctx.warnings.append(
                {
                    "id": "quality_too_small",
                    "dates": [day.isoformat()],
                    "detail": f"the week is too small for {a_an(real)} session",
                }
            )
            continue
        sessions.append(make_session(session_key(day), day, real, Meters(0.0), paces, r, work))
    used = {s.date for s in sessions}
    strides_day = next((d for role, d in placed if role == "strides"), None)
    # Easy days: every runnable day left; mini-taper days carry strides ("strides only").
    # A blocked date keeps its share of the week's km and drops it: the other days do not make it up.
    easy_days = [d for d in w.days() if ctx.open_day(d) and d not in used]
    easy_min = float(r["easy_min_km"]) * 1000.0
    if ceiling is not None:
        # rule 11's ceiling is 0 on a day the week without blocked dates leaves without a run: no easy run goes
        # there, so such a day takes no share of the km either (1.2.3: a blocked quality day moved the quality
        # run onto an easy run's day, the easy km were split over days of ceiling 0 and the week's other easy
        # runs went with them)
        easy_days = [d for d in easy_days if ceiling.get(d, 0.0) >= easy_min]
    _limit_easy_share(w, sessions, ctx, extra=fixed, past_m=past_m, held_long=held_long)
    left = w.target - w.b_cut - sum(s.distance for s in sessions) - past_m - cal_credit
    if b_rest > 0 and easy_days and left < easy_min <= left + w.b_cut:
        # a long run rule 7 holds under the easy minimum leaves the week one easy run of the minimum when its
        # target has room for one: rule 7 takes back only what is past it (a week it would empty is no taper)
        w.b_cut -= easy_min - left
        left = Meters(easy_min)
    if easy_days and left >= easy_min:
        k = _easy_run_count(
            w,
            ctx,
            len(easy_days),
            float(left),
            min([easy_max] + [float(s.distance) for s in sessions if s.role == "long"]),
        )
        # Spread the runs: skip days next to hard days first.
        hard = {s.date for s in sessions + fixed if s.hard_or_long} | {d for d in w.days() if ctx.event_hard(d)}
        ranked = _spread_days(
            sorted(easy_days, key=lambda d: (not _adjacent_ok(d, hard), d))[: k + w.easy_runs_fewer], k, strides_day
        )
        # Rule 7 per day: a B window day (mini-taper 0.6, recovery 0.5) gets that share of a full day's easy
        # km in the same week; a window day that would fall under the easy minimum is left out (the latest of
        # the lowest share first) and the others share its km. Without window days: an even split.
        weight = {d: ctx.window_factor(d) or 1.0 for d in ranked}
        while (
            len(ranked) > 1
            and _floor_m(left * min(weight[d] for d in ranked) / sum(weight[d] for d in ranked)) < easy_min
        ):
            ranked.remove(max(ranked, key=lambda d: (-weight[d], d)))
        # rules v7 (1.2.4): the free run days the easy minimum leaves without a run (fewer_run_days names the week)
        w.easy_runs_merged = max(0, len(easy_days) - len(ranked) - w.easy_runs_fewer)
        total_w = sum(weight[d] for d in ranked)
        per_day = {d: _floor_m(left * weight[d] / total_w) for d in ranked}
        _spread_rest(w, per_day, float(left))
        if held_long is None:  # (a long run rule 7 holds: the rule below, which keeps the easy runs' km)
            # (not in a week with a blocked date: rule 11's ceiling below holds its runs, and a blocked date never
            # raises another day, the long run included)
            _cap_at_long_run(ctx, sessions, per_day, long_most if ceiling is None else None)
        # a blocked date's share is dropped whatever its size, so it is never "capped" (owner's second live test:
        # a blocked long-run day took the leftover and the week warned that the easy cap stopped it)
        if any(p > easy_max for d, p in per_day.items() if d not in ctx.inputs.blocked_dates):
            per_day = {d: Meters(min(p, _floor_m(easy_max))) for d, p in per_day.items()}
            ctx.warnings.append(
                {
                    "id": "volume_capped",
                    "dates": [w.start.isoformat()],
                    # app test B (1.2.2): with the cap's km, as the rides' text names its 90 min
                    "detail": f"easy runs stop at the easy cap ({km(easy_max)} km), so the week ends below its target",
                }
            )
        _cap_mini_days(per_day, ctx)
        if ceiling is not None:
            per_day = {d: Meters(min(p, ceiling.get(d, 0.0))) for d, p in per_day.items()}
        if (
            held_long is not None
            and long_day is not None
            and any(p > held_long + EPS_M for d, p in per_day.items() if d not in ctx.inputs.blocked_dates)
        ):
            # rule 7: a session labelled long is never shorter than the week's easy runs (live test A5). The
            # held run is an easy run of its km instead and the easy runs keep theirs (1.2.0 final review: the
            # easy runs stopped at the held long run's km, and a 10K lost several km in each held build week
            # for a bike B race, its load low enough for a new load-cap cut in the B week)
            sessions = [
                make_session(s.key, s.date, "easy", s.distance, paces, r)
                if s.date == long_day and s.role == "long"
                else s
                for s in sessions
            ]
            for x in ctx.warnings[n_warn:]:
                if x["id"] == "b_race_capped" and x["dates"] == [long_day.isoformat()]:
                    x["detail"] = (
                        f"the long run is an easy run of {km(held_long)} km, "
                        f"{b_long_reason(ctx, long_day) or 'around a B race'} (no longer than the "
                        f"week's easy runs); the km are not made up"
                    )
            held_long = None
        for day in sorted(ranked):
            if day in ctx.inputs.blocked_dates or per_day[day] <= 0:
                continue
            role = (
                "strides"
                if (day == strides_day or (ctx.window_factor(day) is not None and day in _mini_days(ctx)))
                else "easy"
            )
            sessions.append(make_session(session_key(day), day, role, per_day[day], paces, r))
    for d in w.days():
        if carried is not None and d <= ctx.snapshot.today:
            continue  # the days up to today are the stored version's, races included
        b = ctx.b_race_on(d)
        if b is not None:
            sessions.append(Session(session_key(d, "b"), d, "b_race", Meters(0.0), (), b.kind))
        if d == ctx.inputs.race_date:
            dist = ctx.inputs.race_m
            sessions.append(
                Session(session_key(d, "race"), d, "race", dist, (Step("interval", "distance", float(dist), "mp"),))
            )
    sessions = fixed + sessions
    sessions.sort(key=lambda s: (s.date, s.key))
    w.sessions = sessions
    if sum(s.distance for s in sessions if s.counts) > w.target - (cal_credit - long_credit) + EPS_M:
        # a small week: the fixed parts of the sessions add up past its target (never a carried day); C1: past
        # what the calendar's runs leave of it
        _cap_week(w, Meters(max(0.0, float(w.target) - (cal_credit - long_credit))), ctx, frozen=fixed, keep_long=True)
    if cal_credit > long_credit:
        ctx.warnings.append(calendar_volume_warning("run", cal_counted, cal_vol, float(w.target), long_gone))
    _limit_easy_share(w, w.sessions, ctx, estimate_rest=False, extra=fixed, held_long=held_long)
    _easy_run_on_spare_day(w, ctx, Meters(min(easy_max, held_long)) if held_long is not None else easy_max)
    if ceiling is not None:
        # rule 11 for every easy run, also one a quality slot became (quality_dropped_easy_share): a blocked date
        # that moves the slot to another day moves no km there (a day the week without it leaves free gets none)
        # rule 4 runs again after a cut (a shorter easy run can take the week under 80% easy), and its own easy
        # runs are capped in turn; each pass only shortens or drops sessions, so it ends
        kept_ids = {id(s) for s in fixed}
        for _ in range(10):
            capped: List[Session] = []
            cut = False
            for s in w.sessions:
                top = ceiling.get(s.date, 0.0)
                if id(s) not in kept_ids and s.role in EASY_ROLES and s.distance > top + EPS_M:
                    cut = True
                    if _floor_m(top) < easy_min:
                        continue
                    s = make_session(s.key, s.date, s.role, Meters(_floor_m(top)), paces, r)
                capped.append(s)
            w.sessions = capped
            if not cut:
                break
            _limit_easy_share(w, w.sessions, ctx, estimate_rest=False, extra=fixed, held_long=held_long)
    if held_long is None and b_rest == 0 and past_m == 0:
        _long_run_yields(w, ctx, easy_max)
    if b_rest > 0:
        # rule 7 took that long run whole: what of it no easy run took is its cut too, not a shortfall (the
        # weeks after it do not grow from a week a B race emptied)
        w.b_cut += min(b_rest, max(0.0, float(w.target) - w.b_cut - _planned(w)))
    _q1_said(w, ctx, n_warn, {id(s) for s in fixed})
    if dry is not None:
        w.blocked_lost = (
            w.blocked_lost
            + _runs_displaced(w, free, fixed, set(ctx.inputs.blocked_dates))
            + _quality_displaced(w, free, fixed, ctx.warnings[n_warn:])
        )
        w.blocked_moves = _quality_moves(w, free, fixed)
    for s in w.sessions:
        if s.hard_or_long:
            hard_before.add(s.date)


def _free_dry(
    w: Week,
    ctx: Context,
    dry: Week,
    dry_ctx: Context,
    hard_before: Set[dt.date],
    index: Dict[str, int],
    carried: Optional[Sequence[Session]],
    past_m: float,
) -> Week:
    """blocked_run_dropped's week without blocked dates: `dry` in a plan of runs; in a plan of several sports
    the same week filled on the week's layout searched with no blocked dates (plan_multi.MultiLayout.
    without_blocked). 1.2.3 review (E4): `dry` keeps the layout laid out around the blocked dates, so the
    warning named the blocked date itself and missed the run the moved session took. Only the warning reads
    it; rule 11's ceiling stays `dry`'s."""
    hook = getattr(ctx.layout, "without_blocked", None)
    if hook is None:
        return dry
    free = dataclasses.replace(w, sessions=[])
    with hook(w):
        fill_week(free, dataclasses.replace(dry_ctx, warnings=[]), set(hard_before), dict(index), carried, past_m)
    return free


def _runs_displaced(
    w: Week, dry: Week, fixed: Sequence[Session], blocked: Set[dt.date]
) -> List[Tuple[dt.date, str, float]]:
    """Rule 11 said, for a week laid out again around a blocked date (1.2.3): the easy and strides runs of the
    same week without blocked dates (`dry`) that week w no longer has, on a day that is not blocked: the long
    run or a quality run that left its blocked day took the day (role "<role>_moved"), another session of the
    new layout took it ("<role>_taken"), or the week's km no longer reach it. Less one for each easy run w has
    on a day that holds none in `dry` (the run is kept elsewhere): a day a moved session took is named first,
    then one another session took. A session counts as moved when `dry` has its role or key on a blocked date
    (1.2.3 review: a threshold run moved from an open Tuesday to the day after was said to come off the blocked
    long-run day). (date, role, metres) for blocked_run_warning."""
    carried = {id(s) for s in fixed}
    easy_was = {s.date: s for s in dry.sessions if s.role in EASY_ROLES and id(s) not in carried}
    easy_now = {s.date for s in w.sessions if s.role in EASY_ROLES and id(s) not in carried}
    off = [s for s in dry.sessions if s.date in blocked and s.counts and s.role not in EASY_ROLES]
    hard_now = [s for s in w.sessions if s.counts and s.role not in EASY_ROLES and id(s) not in carried]
    taken = {s.date for s in hard_now}
    moved = {s.date for s in hard_now if any(s.role == o.role or s.key == o.key for o in off)}

    def tag(d: dt.date) -> str:
        return "_moved" if d in moved else "_taken" if d in taken else ""

    gone = sorted(
        (s for d, s in easy_was.items() if d not in easy_now and d not in blocked),
        key=lambda s: (s.date in moved, s.date in taken, s.date),
    )
    return sorted((s.date, s.role + tag(s.date), float(s.distance)) for s in gone[len(easy_now - set(easy_was)) :])


def _quality_displaced(
    w: Week, dry: Week, fixed: Sequence[Session], said: Sequence[Mapping[str, Any]]
) -> List[Tuple[dt.date, str, float]]:
    """Rule 11 said for a quality run (1.2.3 app test): a blocked date that moves a quality run can leave the
    week's second one no day without two hard days in a row. q2_dropped said only that, and blocked_run_dropped
    nothing (an easy run on the day the moved session left offset the easy run it took), so a half marathon week
    lost its 13.0 km mp run and 11 km with no word of the blocked date. When the week's own warnings (`said`)
    have q2_dropped, the quality runs of the same week without blocked dates (`dry`) whose role week w no longer
    has: (date, role + "_q2", metres) for blocked_run_warning. A week without blocked dates that drops its second
    quality run too has none of them to name."""
    if not any(x.get("id") == "q2_dropped" for x in said):
        return []
    carried = {id(s) for s in fixed}
    have = {s.role for s in w.sessions if id(s) not in carried}
    return [
        (s.date, s.role + "_q2", float(s.distance))
        for s in dry.sessions
        if hard_quality(s.role) and s.role not in have and id(s) not in carried
    ]


_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _quality_moves(w: Week, dry: Week, fixed: Sequence[Session]) -> Dict[dt.date, str]:
    """Rule 11 said for a quality run (1.2.3 live rerun): blocked_run_dropped named the mp run a blocked date
    left no day for (_quality_displaced), but not the rest of the week's new layout: the threshold run moved off
    the blocked Tuesday to Wednesday, taking that day's easy run, and Thursday held an easy run in place of the
    mp run, the week 11 km under its target. By the date of each such lost quality run of week w: the quality
    runs of w on another day than in the same week without blocked dates (`dry`) and that day's easy run there
    they took (or the lost run's day), and the easy run w has on the lost run's day (no entry: nothing to say)."""
    carried = {id(s) for s in fixed}
    now = [s for s in w.sessions if s.counts and id(s) not in carried]
    was = [s for s in dry.sessions if s.counts and id(s) not in carried]
    named = {d for d, _role, _m in w.blocked_lost}
    moves: List[Tuple[dt.date, str]] = []
    for s in now:
        before = next((o for o in was if o.role == s.role), None)
        if not hard_quality(s.role) or before is None or before.date == s.date:
            continue
        took = next((o for o in was if o.date == s.date and o.role in EASY_ROLES and o.date not in named), None)
        moves.append(
            (
                s.date,
                f"the {s.role} run moves to {_DAY_NAMES[s.date.weekday()]} {s.date.isoformat()}"
                + (f", taking that day's {km(float(took.distance))} km easy run" if took else ""),
            )
        )
    out: Dict[dt.date, str] = {}
    for d, role, _m in w.blocked_lost:
        if not role.endswith("_q2"):
            continue
        lost = role[: -len("_q2")]
        held = next((s for s in now if s.date == d and s.role in EASY_ROLES), None)
        said = [text + (f", the {lost} run's day" if day == d else "") for day, text in moves] + (
            [f"{_DAY_NAMES[d.weekday()]} holds an easy run of {km(float(held.distance))} km in place of the {lost} run"]
            if held
            else []
        )
        if said:
            out[d] = " (" + ", and ".join(said) + ")"
    return out


def _capped_text(left: Optional[float]) -> str:
    """blocked_run_dropped: what the load cap would leave of a lost run in the week without blocked dates."""
    if left is None:
        return ""
    return (
        f" (the load cap would hold it at {km(left)} km without the blocked date)"
        if left > 0
        else " (the load cap would drop it without the blocked date)"
    )


BLOCKED_RUNS_NAMED = 6  # blocked_run_dropped names up to this many weeks, then counts the rest
# blocked_run_dropped: what took a lost run's day (_runs_displaced's role suffix)
_LOST_HOW = {
    "_moved": ", whose day a session moved off a blocked date takes",
    "_taken": ", whose day the week's new layout gives to another session",
    "_q2": ", the week's second quality run: around the blocked date no day holds it without two hard days in a row",
}


def _lost_role(role: str, w: Week) -> str:
    """blocked_run_dropped: the kind a lost run is named by ("strides " for the week's only strides run, "mp "
    for a quality run, nothing for an easy run)."""
    if role.endswith("_q2"):
        return role[: -len("_q2")] + " "
    return "strides " if role.startswith("strides") and not any(s.role == "strides" for s in w.sessions) else ""


def blocked_run_warning(weeks: Sequence[Week]) -> List[Dict[str, Any]]:
    """Rule 11 said (1.2.2 review): blocked_run_dropped, one warning for the plan, names each week a blocked
    date took an easy or strides run off, with the run's km as the same week without blocked dates has it
    (Week.blocked_lost). No other day makes the km up, so such a week ends under its target; before, only a
    lower planned_km showed it, and a blocked strides day lost the week's strides with no word ("strides run"
    when the week has no strides run left)."""
    hit = [w for w in weeks if w.blocked_lost and not w.history]
    if not hit:
        return []
    said = [
        f"week {w.number}: the {km(m)} km "
        f"{_lost_role(role, w)}"
        f"run on {d.isoformat()}"
        f"{next((text for tag, text in _LOST_HOW.items() if role.endswith(tag)), '')}"
        f"{w.blocked_moves.get(d, '') if role.endswith('_q2') else ''}"
        f"{_capped_text(w.blocked_capped.get(d))}"
        for w in hit[:BLOCKED_RUNS_NAMED]
        for d, role, m in w.blocked_lost
    ]
    more = len(hit) - BLOCKED_RUNS_NAMED
    return [
        {
            "id": "blocked_run_dropped",
            "dates": [d.isoformat() for w in hit for d, _r, _m in w.blocked_lost],
            "detail": (
                f"{len(hit)} week(s) lose a run to a blocked date ({'; '.join(said)}"
                + (f"; and {more} more week(s)" if more > 0 else "")
                + "): a blocked date drops the run of its day and no other day makes up its km"
            ),
        }
    ]


def _cap_at_long_run(
    ctx: Context, sessions: List[Session], per_day: Dict[dt.date, Meters], long_most: Optional[float] = None
) -> None:
    """No easy or strides run of the week's split is longer than its long run. A triathlon's run
    (ctx.long_share_max), as the fewer, longer runs of _easy_run_count already are (1.2.2 review: a small week with
    one free run day put what the long run left on it, so a deload ran 5.8 km of strides beside a 5.6 km long
    run): the 100 to 300 m over it are not placed. Every other run, a plan of runs and a run on a week layout that
    is no triathlon's (a fitness plan's, a run beside another sport's race) (rules v7, 1.2.4: G2's base deload
    ran a 7.6 km strides run beside a 7.5 km long run, G17's deload 6.6 km beside 6.4 km): the long run takes the
    excess, 100 m at a time from the longest such run, up to long_most (its own caps, _long_most), so the week
    keeps its km; what it cannot take stays on the easy runs, and easy_longer_than_long says so (a marathon's
    early weeks would lose 1-3 km each if the easy runs were cut to the long run instead). Not on a blocked date
    (its share is dropped whole)."""
    long_s = next((s for s in sessions if s.role == "long"), None)
    if long_s is None:
        return
    long_m = float(long_s.distance)
    blocked = ctx.inputs.blocked_dates
    if ctx.long_share_max is not None:
        for d, m in per_day.items():
            if d not in blocked and float(m) > long_m:
                per_day[d] = Meters(long_m)
        return
    if long_most is None:
        return
    new = long_m
    while True:
        open_days = [d for d in per_day if d not in blocked]
        top = max(open_days, key=lambda d: (float(per_day[d]), d), default=None)
        if top is None or float(per_day[top]) <= new + EPS_M or new + EASY_STEP_M > long_most + EPS_M:
            break
        per_day[top] = Meters(float(per_day[top]) - EASY_STEP_M)
        new += EASY_STEP_M
    if new > long_m + EPS_M:
        sessions[sessions.index(long_s)] = make_session(
            long_s.key, long_s.date, "long", Meters(new), ctx.paces, ctx.rules
        )


def _long_most(w: Week, ctx: Context, more: Sequence[float]) -> float:
    """The longest a long run that is no triathlon's may grow to take an easy run's excess (_cap_at_long_run): rule 3's
    caps of its week (a normal week: its long target, which has them all; a reduced week: the share of the week,
    the distance's longest long run, the time cap and the long run it scales) and `more` (the calendar's room,
    rule 3's late limit, rule 7's B-race limit on its day), in whole 100 m."""
    if w.kind == "normal":
        caps = [float(w.long_target)]
    else:
        caps = [long_room(ctx, w.target), float(max_long_m(ctx)), float(w.long_ref)]
        t = long_time_cap(ctx.paces, ctx.rules, ctx.inputs.easy_band_slowdown)
        if t is not None:
            caps.append(float(t))
    return float(_floor_m(min(caps + list(more))))


def _easy_run_count(w: Week, ctx: Context, days: int, left: float, most: float) -> int:
    """How many easy runs share the `left` metres of week w over its `days` free run days: as many as reach the
    easy minimum (rule 4, easy_min_km). Rules v5 (owner's decision 4), a triathlon's run (ctx.long_share_max) in
    a normal or deload week: when that split gives runs under tri_easy_min_km, the fewest runs of that length or
    more whose even split stays within `most` (the easy cap, and the week's long run: no easy run is longer
    than it), at least one, so the week's km do not drop (base weeks of four or five 4 km runs beside the rides
    and swims; now two or three longer ones, on fewer run days). When no smaller count fits, the week keeps its
    runs; so does a week the coordinator found the load cap cutting (rules "tri_easy_keep",
    plan_multi.build_combined). w.easy_runs_fewer: the runs fewer."""
    k = min(days, int(left // (float(ctx.rules["easy_min_km"]) * 1000.0)))
    want = float(ctx.rules["tri_easy_min_km"]) * 1000.0
    kept = ctx.rules.get("tri_easy_keep") or ()  # the weeks the coordinator found the load cap cutting
    if (
        ctx.long_share_max is None
        or w.kind not in ctx.rules["tri_easy_weeks"]
        or w.start in kept
        or "all" in kept
        or _floor_m(left / max(1, k)) >= want
    ):
        return k
    for n in range(max(1, int(left // want)), k):
        each = _floor_m(left / n)
        if each + (EASY_STEP_M if each * n < _floor_m(left) else 0.0) <= most:  # with _spread_rest's 100 m
            w.easy_runs_fewer = k - n
            return n
    return k


def _spread_days(days: List[dt.date], n: int, strides_day: Optional[dt.date]) -> List[dt.date]:
    """The n days of `days` (the days the shorter runs would take) a week's fewer, longer easy runs go on
    (_easy_run_count): spread over them in date order (2 of 3: the first and the last; 1 of 2: the second), the
    same way every week, so a 7-day window holds no more of them than it held shorter runs; the strides run's
    day is one of them (it takes the place of the nearest). Every day when n is their number."""
    if n >= len(days):
        return days
    by_date = sorted(days)
    picked = [by_date[(2 * j + 1) * len(by_date) // (2 * n)] for j in range(n)]
    if strides_day in by_date and strides_day not in picked:
        picked.remove(min(picked, key=lambda d: (abs((d - strides_day).days), d)))
        picked.append(strides_day)
    return picked


EASY_STEP_M = 100.0  # an easy run's km step (_floor_m)


def _spread_rest(w: Week, per_day: Dict[dt.date, Meters], left: float) -> None:
    """A week of fewer, longer easy runs (_easy_run_count): the 100 m steps an even split of `left` rounds away
    go to its first runs, one each, so the week places every whole 100 m of `left` and never less than the
    shorter runs did (3 x 5.5 km became 2 x 8.2 km, 100 m less; now 8.3 and 8.2 km)."""
    if not w.easy_runs_fewer:
        return
    rest = float(_floor_m(left)) - sum(float(m) for m in per_day.values())
    for d in sorted(per_day):
        if rest < EASY_STEP_M - EPS_M:
            break
        per_day[d] = Meters(float(per_day[d]) + EASY_STEP_M)
        rest -= EASY_STEP_M


def _easy_run_on_spare_day(w: Week, ctx: Context, easy_max: float) -> None:
    """Rule 4: a week with a quality session or a long run but no easy run (rule 4 dropped the quality session
    whose km kept the easy runs out) gets one on a free run day (one not next to a hard day first) from the
    km left of its target, when they reach the easy minimum. Not in a week with a blocked date or a fixed
    session (their km are dropped, not moved to another day)."""
    r = ctx.rules
    if (
        any(s.role in EASY_ROLES for s in w.sessions)
        or calendar_week(w, ctx)
        or not any(s.role in QUALITY_ROLES + ("long",) for s in w.sessions)
    ):
        return
    used = {s.date for s in w.sessions}
    free = [d for d in w.days() if ctx.runnable(d) and d not in used and ctx.window_factor(d) is None]
    left = _floor_m(min(float(w.target) - w.b_cut - _planned(w), easy_max))
    if not free or left < float(r["easy_min_km"]) * 1000.0:
        return
    hard = {s.date for s in w.sessions if s.hard_or_long} | {d for d in w.days() if ctx.event_hard(d)}
    day = sorted(free, key=lambda d: (not _adjacent_ok(d, hard), d))[0]
    w.sessions.append(make_session(session_key(day), day, "easy", left, ctx.paces, r))
    w.sessions.sort(key=lambda s: (s.date, s.key))


def _long_run_yields(w: Week, ctx: Context, easy_max: float) -> None:
    """A normal or deload week whose long run leaves the rest of its target under one easy run (and over
    LONG_YIELD_SHARE of the week: a week a few hundred metres short keeps its long run, as the rides do) with a
    free run day, once every other fill had its turn (rule 4's easy runs, the 80%-easy check): the long run is
    shorter by what one easy run of the minimum needs, else none, and an easy run takes the free day
    (long_run_dropped says so). Before this a half's deload on three run days ended 22% under its target with no
    word, and a run beside other sports with a 7 km week had a 4 km long run and nothing else, so it planned 4 of
    7 km and, each week growing from what was planned, fell to a third of its volume. Not in a week with a
    calendar session, nor on a B window's day. A blocked date is judged as the week without it (a day it holds
    counts as free): the long run yields as it would there, and an easy run that would go on the blocked date
    is not placed (its km are the date's share, dropped, not moved). Before, a blocked date kept the long run
    from yielding at all, so blocking the day of a week's easy run made its long run longer (a 4.6 km long run
    and a 4.0 km easy run became a 4.7 km long run: test_properties_plan_engine, a blocked date never raises
    another day)."""
    r = ctx.rules
    long_run = next((s for s in w.sessions if s.role == "long"), None)
    easy_min = float(r["easy_min_km"]) * 1000.0
    left = float(w.target) - w.b_cut - _planned(w)
    if (
        long_run is None
        or w.kind not in ("normal", "deload")
        or any(d in ctx.fixed for d in w.days())
        or not LONG_YIELD_SHARE * float(w.target) < left < easy_min - EPS_M
    ):
        return
    used = {s.date for s in w.sessions}
    blocked = set(ctx.inputs.blocked_dates)
    free = [d for d in w.days() if ctx.open_day(d) and d not in used and ctx.window_factor(d) is None]
    if not free:
        return
    cut = _floor_m(float(long_run.distance) - (easy_min - left))
    w.sessions.remove(long_run)
    if cut >= easy_min - EPS_M:
        w.sessions.append(make_session(long_run.key, long_run.date, "long", cut, ctx.paces, r))
        run_m = _floor_m(min(float(w.target) - w.b_cut - _planned(w), easy_max))
    else:
        ctx.warnings.append(
            {
                "id": "long_run_dropped",
                "dates": [w.start.isoformat()],
                "detail": (
                    f"week {w.number}: the long run ({km(long_run.distance)} km) leaves {km(max(0.0, left))} km of the "
                    f"week's {km(w.target)} km, under one {km(easy_min)} km easy run, and shorter by that it would be "
                    f"under the easy minimum: easy runs instead"
                ),
            }
        )
        free.append(long_run.date)
        run_m = _floor_m(min(float(w.target) - w.b_cut - _planned(w), easy_max))
    hard = {s.date for s in w.sessions if s.hard_or_long} | {d for d in w.days() if ctx.event_hard(d)}
    ranked = sorted(free, key=lambda d: (not _adjacent_ok(d, hard), d))
    if cut < easy_min - EPS_M and run_m >= 2 * easy_min and len(ranked) > 1:
        each = _floor_m((float(w.target) - w.b_cut - _planned(w)) / 2.0)
        for day in ranked[:2]:
            if day not in blocked:
                w.sessions.append(
                    make_session(session_key(day), day, "easy", Meters(min(each, easy_max)), ctx.paces, r)
                )
    elif run_m >= easy_min - EPS_M and ranked[0] not in blocked:
        day = ranked[0]
        w.sessions.append(make_session(session_key(day), day, "easy", run_m, ctx.paces, r))
    w.sessions.sort(key=lambda s: (s.date, s.key))


NOTE_SORE = "Skip it if you're still sore."
NOTE_FIRST_LONG = (
    "Run up to {cap} km only if your legs feel normal and your HRV is back in its usual range; "
    "otherwise run {alt} km easy."
)


def b_notes(weeks: Sequence[Week], ctx: Context) -> None:
    """Rule 7's fixed notes after a half-distance triathlon (long_after_of_last), set on the finished plan
    (after the overrides, so they name the distances as planned): the first run after the race "skip it if
    you're still sore"; the first long run after it (rule 7's, by dates) "up to <its km> only if legs and HRV
    are back, otherwise <0.65-0.75 x its km, whole km> easy". Server text only; the athlete's words never
    reach it."""
    for w in weeks:
        for s in w.sessions:
            s.advice = ""
    of_last = ctx.rules["b_race"].get("long_after_of_last") or {}
    runs = sorted(
        (s for w in weeks for s in w.sessions if s.is_run and s.role not in ("race", "b_race")),
        key=lambda s: (s.date, s.key),
    )
    for bw in ctx.windows:
        if bw.race.kind not in of_last:
            continue
        after = [s for s in runs if s.date > bw.race.date]
        first = next(iter(after), None)
        if first is not None and first.role in ("easy", "strides") and not first.advice:
            first.advice = NOTE_SORE
        # the first long run goes by dates (rule 7, b_long_limit): the one of the first long-run day after the
        # recovery days (or the day after it); none when no long run is planned there
        last = b_first_long_day(ctx, bw) + dt.timedelta(days=1)
        long_s = next((s for s in after if s.role == "long" and s.date <= last), None)
        if long_s is not None:
            long_s.advice = first_long_note(long_s.distance, ctx.rules)


def first_long_note(distance: float, rules: Mapping[str, Any] = RULES) -> str:
    """The note of the first long run after a half-distance triathlon of `distance` metres (b_notes; the weekly
    review writes it again when it changes that run's km)."""
    lo_f, hi_f = (float(x) for x in rules["b_race"].get("long_after_fallback_of_cap", (0.65, 0.75)))
    cap = km(distance)
    lo, hi = (int(math.floor(f * cap + 0.5)) for f in (lo_f, hi_f))
    return NOTE_FIRST_LONG.format(cap=cap, alt=f"{lo}-{hi}" if hi > lo else f"{lo}")


def _mini_days(ctx: Context) -> Set[dt.date]:
    return {d for w in ctx.windows for d in w.mini}


def _cap_mini_days(per_day: Dict[dt.date, Meters], ctx: Context) -> None:
    """Rule 7: a run on a B mini-taper day is at most 8 km (only lowered; the km are not made up)."""
    cap = _floor_m(float(ctx.rules["b_race"]["mini_taper_max_km"]) * 1000.0)
    mini = _mini_days(ctx)
    capped = sorted(d for d, m in per_day.items() if d in mini and m > cap)
    for d in capped:
        per_day[d] = cap
    for bw in ctx.windows:
        days = [d for d in capped if d in bw.mini]
        if days:
            # app test 6d: "at most" -- a strides run on such a day (its easy part on the 100 m step, the strides
            # and their jogs on top) lands under the cap, and the text said the runs were held at it
            # C14 (1.2.2): the days it holds, by their race: "race-week runs before a B race" read as every run
            # of the week, beside a longer run four days before a bike B race (3 mini-taper days)
            ctx.warnings.append(
                {
                    "id": "b_race_capped",
                    "dates": [d.isoformat() for d in days],
                    "detail": (
                        f"runs on the {len(bw.mini)} mini-taper days of the {B_KIND_TEXT.get(bw.race.kind, bw.race.kind)} "
                        f"B race on {bw.race.date.isoformat()} ({bw.mini[0].isoformat()} to {bw.mini[-1].isoformat()}) are "
                        f"held to at most {km(cap)} km; the km are not made up"
                    ),
                }
            )


def _limit_easy_share(
    w: Week,
    sessions: List[Session],
    ctx: Context,
    estimate_rest: bool = True,
    extra: Sequence[Session] = (),
    past_m: float = 0.0,
    held_long: Optional[float] = None,
) -> None:
    """Shrink marathon-pace work (then drop the last quality session) until the quality work of the week's
    planned sessions is at most 20% of the week's estimated time. Counted as the invariant easy_share counts
    them: the races are not (Session.counts). The dropped session becomes an easy run of its km on its day (in
    the race week a strides run, the race-week mix of a half or marathon), at most the easy cap, a long run rule 7
    holds (held_long) and a mini-taper day's cap; under the easy minimum it is removed. After the easy runs
    (estimate_rest False) in a week that has none, that easy run also takes the week's leftover, up to the same
    caps (not in a week with a blocked date or a fixed session, nor on a B window day).
    extra: a rebuilt week's carried sessions (in `sessions` or not): counted, never changed; past_m: the km of
    its days up to today."""
    r, paces = ctx.rules, ctx.paces
    limit = 1.0 - float(r["easy_share_min"])
    frozen = {id(s) for s in extra}
    for _ in range(40):
        qual = [s for s in sessions if s.role in QUALITY_ROLES and id(s) not in frozen]
        if not qual:
            return
        pool = [s for s in sessions if id(s) not in frozen and s.counts] + [s for s in extra if s.counts]
        hard = sum(hard_seconds(s, paces)[0] for s in pool if s.role in QUALITY_ROLES)
        total_q = sum(hard_seconds(s, paces)[1] for s in pool)
        # the easy runs are not placed yet: estimate them from the rest of the week's target
        rest = (
            max(
                0.0,
                w.target - w.b_cut - past_m - w.cal_credit - sum(s.distance for s in sessions if id(s) not in frozen),
            )
            if estimate_rest
            else 0.0
        )
        speed = paces.mid("easy")
        total = total_q + (rest / speed if speed and paces.lt is not None else rest)
        if total <= 0 or hard / total <= limit:
            return
        mp = next((s for s in qual if s.role == "mp"), None)
        if mp is not None:
            work = next(st for st in mp.steps if st.kind == "interval")
            if work.value - 1000 >= float(r["mp_min_km"]) * 1000:
                i = sessions.index(mp)
                sessions[i] = make_session(
                    mp.key, mp.date, "mp", Meters(0.0), paces, r, (Meters(work.value - 1000), Meters(work.value - 1000))
                )
                continue
        q = qual[-1]
        cap_m = float(easy_cap(paces, r))
        if held_long is not None and w.kind != "race":
            # rule 7 (live test A5): no easy run longer than a long run it holds; any other week's easy runs may
            # pass a short long run, as fill_week's and _easy_run_on_spare_day's do (re-review of the owner's
            # second live test: capped at every week's long run, a marathon's early weeks lost 1-3 km each)
            cap_m = min(cap_m, held_long)
        if q.date in _mini_days(ctx):
            cap_m = min(cap_m, float(ctx.rules["b_race"]["mini_taper_max_km"]) * 1000.0)
        strides_m = _floor_m(min(float(q.distance), cap_m))
        if strides_m >= float(r["easy_min_km"]) * 1000.0:
            # the race week's session becomes strides, any other an easy run of its km on its day (capped at the
            # easy cap): dropped, it emptied its day, and a week where no other day could take its km (a blocked
            # date) ended far under its target (owner's second live test: a 10K build week planned about half its
            # target, its Thursday empty); one that was the week's only run left the week empty
            role = "strides" if w.kind == "race" else "easy"
            if (
                not estimate_rest
                and w.kind != "race"
                and ctx.window_factor(q.date) is None
                and not calendar_week(w, ctx)
                and not any(s.role in EASY_ROLES for s in sessions)
            ):
                # after the easy runs, in a week that has none: this easy run is the week's easy run, so it takes
                # the week's leftover too, as _easy_run_on_spare_day gives a free day (which now returns): kept at
                # its own km, the leftover was lost and the weeks after grew from the smaller week (re-review of
                # the owner's second live test). Not in a week with a blocked date or a fixed session (rule 11:
                # their share is dropped) or on a B window day.
                others = sum(float(s.distance) for s in sessions if s.counts and s is not q)
                strides_m = _floor_m(max(strides_m, min(cap_m, float(w.target) - w.b_cut - others)))
            sessions[sessions.index(q)] = make_session(q.key, q.date, role, strides_m, paces, r)
            ctx.warnings.append(
                {
                    "id": "quality_dropped_easy_share",
                    "dates": [q.date.isoformat()],
                    "detail": f"the quality session became {'strides' if w.kind == 'race' else 'an easy run'}"
                    " to keep 80% of the week's time easy",
                }
            )
            continue
        sessions.remove(q)
        ctx.warnings.append(
            {
                "id": "quality_dropped_easy_share",
                "dates": [q.date.isoformat()],
                "detail": "a quality session was dropped to keep 80% of the week's time easy",
            }
        )


def week0(ctx: Context) -> Optional[Week]:
    today = ctx.snapshot.today
    if today.weekday() == 6 or week1_start(today) == today:
        return None
    w = Week(0, monday(today), "base", "week0")
    days = [d for d in w.days() if ctx.runnable(d)]
    if not days:
        return w
    per_day = ctx.km0 / max(1, len(set(ctx.inputs.run_days) - set(ctx.inputs.rest_days)))
    easy_max = float(ctx.rules["easy_max_km"]) * 1000.0
    mid = ctx.paces.mid("easy")
    if mid is not None:
        easy_max = min(easy_max, mid * float(ctx.rules["easy_max_min"]) * 60.0)
    per = _floor_m(min(per_day, easy_max))
    if per >= float(ctx.rules["easy_min_km"]) * 1000:
        each = {d: per for d in days}
        _cap_mini_days(each, ctx)  # rule 7: a B race early in week 1 has its mini-taper here
        w.sessions = [make_session(session_key(d), d, "easy", each[d], ctx.paces, ctx.rules) for d in days]
    w.target = Meters(sum(s.distance for s in w.sessions))
    return w


def quality_left(quality: Sequence[str], carried: Sequence[Session]) -> Tuple[str, ...]:
    """The week's quality kinds not yet taken by its carried sessions (a carried kind is not planned again; a
    carried quality session of another kind takes the first hard one, carried strides the strides)."""
    left = list(quality)
    for s in carried:
        if s.role in QUALITY_ROLES:
            same = [q for q in left if quality_base(q) == s.role]
            hard = [q for q in left if hard_quality(q)]
            if same or hard:
                left.remove((same or hard)[0])
        elif s.role == "strides" and "strides" in left:
            left.remove("strides")
    return tuple(left)


def _cap_week(w: Week, limit: Meters, ctx: Context, frozen: Sequence[Session] = (), keep_long: bool = False) -> None:
    """Cut the week to `limit` metres: easy runs first (shortest dropped below the easy minimum), then the long
    run (not below the longest run of 8 weeks... unless needed), then the quality sessions from the last. The
    `frozen` sessions (a rebuilt week's days up to today) count but are never cut. keep_long (a small week as
    built, fill_week): when cutting would drop the long run whole while a quality session is left, the last
    quality session goes first (warning quality_too_small): a lone quality session, with no long or easy run
    beside it, is all hard time and rule 4 drops it next, which left the week empty and the weeks after it
    growing from 0. The cap_week_km override and plan_review's cap keep the plain order, which plan_review's
    own cap of a stored week follows."""
    paces, r = ctx.paces, ctx.rules
    keep = {id(s) for s in frozen} | {id(s) for s in w.sessions if s.history}

    def total() -> float:
        return sum(s.distance for s in w.sessions if s.counts)

    easy_min = float(r["easy_min_km"]) * 1000.0
    while total() > limit + EPS_M:
        excess = total() - limit
        easies = [s for s in w.sessions if s.role in ("easy", "strides") and id(s) not in keep]
        if easies:
            s = max(easies, key=lambda x: (x.distance, x.key))
            new_d = _floor_m(s.distance - excess)
            if new_d < easy_min:
                w.sessions.remove(s)
            else:
                w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, s.role, new_d, paces, r)
            continue
        long_s = next((s for s in w.sessions if s.role == "long" and id(s) not in keep), None)
        if long_s is not None:
            new_d = _floor_m(long_s.distance - excess)
            qual = [s for s in w.sessions if s.role in QUALITY_ROLES and id(s) not in keep]
            if new_d < easy_min and keep_long and qual:
                w.sessions.remove(qual[-1])
                ctx.warnings.append(
                    {
                        "id": "quality_too_small",
                        "dates": [qual[-1].date.isoformat()],
                        "detail": "the week is too small for this quality session beside the long run",
                    }
                )
                continue
            if new_d < easy_min:
                w.sessions.remove(long_s)
            else:
                w.sessions[w.sessions.index(long_s)] = make_session(long_s.key, long_s.date, "long", new_d, paces, r)
            continue
        qual = [s for s in w.sessions if s.role in QUALITY_ROLES and id(s) not in keep]
        if not qual:
            return
        w.sessions.remove(qual[-1])
