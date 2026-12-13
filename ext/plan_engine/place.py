"""The long run's and the quality sessions' days (plan_engine, rules 6 and 7): place_week, its fallbacks and
their texts.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import datetime as dt
import itertools
from typing import List, Optional, Sequence, Set, Tuple

from plan_engine.planners import long_run_weekday
from plan_engine.inputs import FixedSession
from plan_engine.weeks import Context, Week
from plan_engine.calendar import CALENDAR_LONG_GAP_DAYS, calendar_near_warning, CALENDAR_NOUN, near_calendar_long
from plan_engine.targets import hard_quality
from plan_engine.fill_parts import _adjacent_ok, _mini_days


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
