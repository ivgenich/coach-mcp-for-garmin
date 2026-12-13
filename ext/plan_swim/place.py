"""The swim planner's placement: swim days, the long day, the kinds of each week and the long and week caps."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, TYPE_CHECKING, Tuple

import plan_engine as pe

from plan_swim.rules import EPS, QUALITY_SWIMS, SPORT, swim_rules
from plan_swim.sessions import race_session

if TYPE_CHECKING:
    from plan_swim.weeks import _Start


# --- placement --------------------------------------------------------------------------------------------------


def _fixed_swim(ctx: pe.Context, day: dt.date) -> bool:
    return any(f.sport == SPORT for f in ctx.fixed.get(day, ()))


def calendar_swims_text(ctx: pe.Context, w: pe.Week) -> str:
    """For a dropped swim's warning: the week's swim days that hold a swim on the Garmin calendar (a fixed session
    the plan keeps and plans around), or "". 1.2.0 app test: week 1's Tuesday and Thursday swims were dropped
    because the club's swims were on the calendar those days, and the warning did not say so."""
    days = [d for d in w.days() if d.weekday() in ctx.inputs.swim_days and _fixed_swim(ctx, d)]
    if not days:
        return ""
    return (
        "; swims on the calendar on " + ", ".join(d.isoformat() for d in days) + " take those days (kept as they are)"
    )


# what a week layout's slot holds, in words (layout_long_text): (slot, kind) as plan_tri.WeekLayout.sessions gives it
_LAYOUT_WORDS = {
    ("run", "long"): "the long run",
    ("bike", "long"): "the long ride",
    ("run", "quality"): "a run quality session",
    ("bike", "quality"): "a quality ride",
    ("bike", "brick_ride"): "the brick ride",
    ("brick", "brick"): "the brick run",
}


def layout_long_text(w: pe.Week, ctx: pe.Context) -> str:
    """long_swim_dropped's reason in a plan of several sports whose week layout gives week w no long-swim day: the
    layout's (owner's second live test F9: a 5K with swims, the rest days not given, so tue, thu and sat, left the
    swims Sunday only, which held the long run; the warning blamed a hard swim, a blocked date or a B window, none
    of which the week had, and nothing said the swims had one day or which argument gives them more)."""
    i = ctx.inputs
    swim_wd = sorted(set(i.swim_days) - set(i.rest_days))
    names = ", ".join(pe.WEEKDAYS[d] for d in swim_wd)
    layout = getattr(ctx.layout, "layouts", {}).get(w.start)
    held = [
        f"{_LAYOUT_WORDS[(slot, kind)]} on {pe.WEEKDAYS[d]}"
        for d, slot, kind in (layout.sessions() if layout is not None else ())
        if d in swim_wd and (slot, kind) in _LAYOUT_WORDS
    ]
    if len(swim_wd) == 1:
        rest = ", ".join(pe.WEEKDAYS[d] for d in sorted(set(i.rest_days))) or "none"
        given = ", ".join(pe.WEEKDAYS[d] for d in sorted(set(i.swim_days)))
        default = tuple(i.swim_days) == pe.PlanInputs(race_date=i.race_date).swim_days
        return (
            f"no day for the long swim: the swims have one day a week ({names}), the swim days ({given}"
            f"{', the default' if default else ''}) less the rest days ({rest}), and the week layout gives it to "
            f"{', '.join(held) or 'another session'} (one hard session a day); give swim_days with more days, "
            f"or other rest_days, for a long swim"
        )
    return (
        f"no day for the long swim: the week layout fits it on none of the swim days ({names})"
        + (f": they hold {', '.join(held)}" if held else "")
        + " (one hard session a day and the hard-day spacing)"
    )


def open_day(ctx: pe.Context, day: dt.date, after: Optional[dt.date] = None) -> bool:
    """A swim day of the plan, blocked or not: a swim day that is not a rest day, the race day, a B race day or a
    day with a fixed swim or with two fixed sessions (at most two sessions a day), after `after` (default today)
    and before the race."""
    i = ctx.inputs
    return (
        day.weekday() in i.swim_days
        and day.weekday() not in i.rest_days
        and not _fixed_swim(ctx, day)
        and len(ctx.fixed.get(day, ())) < 2
        and day != i.race_date
        and ctx.b_race_on(day) is None
        and (after or ctx.opens_after or ctx.snapshot.today) < day < i.race_date
        and (ctx.layout is None or ctx.layout.easy_ok(SPORT, day))
    )


def swimmable(ctx: pe.Context, day: dt.date) -> bool:
    return open_day(ctx, day) and day not in ctx.inputs.blocked_dates


def swim_day_refusal(ctx: pe.Context, day: dt.date) -> Optional[Tuple[str, Any, Any]]:
    """Why an override may not put a swim on `day` by the swim's own day rules, or None (the edits'
    plan_sport_overrides day check). Live test B10: open_day also folds in the other sports' sessions of a plan of
    several sports (fixed own sessions and the layout's free days), and a move refused for those read as
    not_a_swim_day on a swim day; they are left to the plan-wide rules (one_hard_per_day, max_sessions_per_day),
    which name them. The calendar's own sessions still count: at most two sessions a day."""
    i = ctx.inputs
    if (
        day.weekday() not in i.swim_days
        or day.weekday() in i.rest_days
        or day in i.blocked_dates
        or _fixed_swim(ctx, day)
        or day == i.race_date
        or ctx.b_race_on(day) is not None
        or not (ctx.opens_after or ctx.snapshot.today) < day < i.race_date
    ):
        return (
            "not_a_swim_day",
            day.isoformat(),
            "a swim day that is not a rest day, a blocked date, a race day or a day with a fixed swim",
        )
    if sum(1 for f in ctx.fixed.get(day, ()) if not f.own) >= 2:
        return ("max_sessions_per_day", day.isoformat(), "at most two sessions a day: the calendar holds two")
    return None


def fixed_hard_swim(ctx: pe.Context, day: dt.date) -> bool:
    return any(f.sport == SPORT and (f.hard or f.long) for f in ctx.fixed.get(day, ()))


def hard_days(weeks: Sequence[pe.Week], ctx: pe.Context) -> Set[dt.date]:
    """D5: the days with a hard or long swim (the plan's, a fixed calendar swim) and the A race day."""
    days = {s.date for w in weeks for s in w.sessions if s.sport == SPORT and s.hard_or_long and s.role != "b_race"}
    days |= {d for d in ctx.fixed if fixed_hard_swim(ctx, d)}
    days.add(ctx.inputs.race_date)
    return days


def long_day_options(w: pe.Week, ctx: pe.Context) -> List[dt.date]:
    """The long swim's days, best first: the long-swim day, then the other swim days nearest to it (the later of
    two equally near)."""
    pref = w.start + dt.timedelta(days=ctx.inputs.long_swim_day)
    days = [w.start + dt.timedelta(days=k) for k in sorted(set(ctx.inputs.swim_days) - set(ctx.inputs.rest_days))]
    return sorted(days, key=lambda d: (abs((d - pref).days), -d.toordinal()))


def free_long_day(
    w: pe.Week, ctx: pe.Context, hard: Set[dt.date], carried: Sequence[pe.Session] = (), near_ok: bool = False
) -> Optional[dt.date]:
    """The day fill_week puts week w's long swim on without a week layout: the first of long_day_options that is
    open, not blocked, not taken by a carried session, outside a B window, not next to a hard swim and (D-cal,
    unless near_ok) not within CALENDAR_LONG_GAP_DAYS of another week's long calendar swim."""
    used = {s.date for s in carried}
    sw = w.volumes.get(SPORT)
    long_m = float(sw.long_target) if sw is not None else 0.0
    return next(
        (
            d
            for d in long_day_options(w, ctx)
            if open_day(ctx, d)
            and d not in used
            and d not in ctx.inputs.blocked_dates
            and not _window(ctx, d)
            and pe._adjacent_ok(d, hard)
            and (near_ok or pe.near_calendar_long(ctx.fixed, SPORT, d, w, long_m) is None)
        ),
        None,
    )


def planned_long_day(
    w: pe.Week, ctx: pe.Context, hard: Optional[Set[dt.date]] = None, carried: Sequence[pe.Session] = ()
) -> dt.date:
    """The day week w's long swim is planned on, which decides whether it is late (within late_long_days of the
    race): a multisport plan's layout day (fill_week places it there), else the day fill_week picks
    (free_long_day, with the hard days so far), else the first of long_day_options. With the preferred day in
    its place, a 70.3 first-timer's long swim laid on a Tuesday 17 days out did not count as the peak (its Sunday
    was 12 days out), and the next week's 1500 m long swim 10 days out was not held to 0.80 x that peak:
    swim.peak_long_timing failed and the plan got no token (review 1.2.0 F7). A swim plan's long swim moved off
    its preferred day by a blocked day or a hard swim next to it failed the same way (both directions: judged
    late on a day 13 days out, swum 14 days out and the peak; or judged on time, swum 13 days out)."""
    laid: Optional[dt.date] = ctx.layout.swim_days(w)[0] if ctx.layout is not None else None
    if laid is not None:
        return laid
    free = free_long_day(w, ctx, hard, carried) if hard is not None and ctx.layout is None else None
    return free if free is not None else long_day_options(w, ctx)[0]


def quality_kinds(weeks: Sequence[pe.Week], ctx: pe.Context) -> None:
    """Each week's quality kinds (SWIM_RULES quality_mix, as the run's assign_quality)."""
    layout = ctx.layout
    turns = getattr(layout, "week_quality", None)

    def slots(w: pe.Week) -> int:  # the week layout's quality swims (a plan of one sport: 1)
        return int(turns.get(w.start, {}).get(SPORT, 1)) if isinstance(turns, Mapping) else 1

    for w, q in zip(weeks, kinds_by_week(weeks, ctx.rules, ctx.inputs.swim_quality, slots)):
        w.quality = q


def kinds_by_week(
    weeks: Sequence[pe.Week],
    rules: Mapping[str, Any],
    swim_quality: int,
    slots: Optional[Callable[[pe.Week], int]] = None,
) -> List[Tuple[str, ...]]:
    """quality_kinds' kinds per week, in order, without setting them (plan_multi reads which weeks' quality swim
    is a technique swim only).

    One quality swim a week (swim_quality 1, a triathlon's default): a normal build or peak week takes the phase's
    threshold and interval kinds in turn, as a plan of several sports rotates its one quality run (owner's second
    live test N6: every build and peak week of a triathlon swam the same threshold set). The turn moves on only in
    a week whose layout holds a quality swim (`slots`, default 1), so a swim that takes turns with the run week by
    week still rotates. Base weeks keep technique; deloads, taper and race week their first kind."""
    mix = swim_rules(rules)["quality_mix"]
    seen = {"base": 0, "build": 0, "peak": 0}
    turn = 0
    out: List[Tuple[str, ...]] = []
    for w in weeks:
        q: Tuple[str, ...] = ()
        if w.phase in seen:
            entries = mix[w.phase]
            q = tuple(entries[seen[w.phase] % len(entries)])
            seen[w.phase] += 1
            kinds = list(dict.fromkeys(k for group in entries for k in group if k in QUALITY_SWIMS))
            if swim_quality == 1 and w.phase != "base" and w.kind == "normal" and len(kinds) > 1:
                q = (kinds[turn % len(kinds)],)
                turn += int((slots(w) if slots is not None else 1) > 0)
        elif w.kind in ("taper", "race"):
            q = tuple(mix[w.kind][0])
        if w.kind == "deload":
            q = q[:1]
        if w.kind == "b_race":
            q = ()
        out.append(q[: max(0, swim_quality)])
    return out


def _window(ctx: pe.Context, day: dt.date) -> bool:
    return ctx.window_factor(day) is not None


def deload_long_m(w: pe.Week, ctx: pe.Context, long_m: float, done: bool, no_day: bool = False) -> float:
    """The long swim of deload week w (5.6, owner's Claude-app test): the deload factor can take the long swim
    under long_min_m (a supporting swim's 1600 m long swim x 0.75 is 1200 m), and the week then planned no long
    swim and no word. When the plan's normal weeks hold a long swim (the reduced week scales one, long_ref, of at
    least long_min_m) the deload's long swim is long_min_m if the week's metres allow it (its target at least
    twice that: the long swim at most half the week); else it is dropped with the true reason
    (long_swim_dropped). Other weeks and a week whose long swim is already swum (a rebuild, `done`) keep
    `long_m`; a week the layout gives no long-swim day (`no_day`) gets long_min_m, so fill_week's own
    long_swim_dropped names the layout's reason."""
    sr = swim_rules(ctx.rules)
    low = float(sr["long_min_m"])
    sw = w.volumes[SPORT]
    if w.kind != "deload" or done or long_m >= low or float(sw.long_ref) < low - EPS:
        return long_m
    if no_day:
        return low
    late = (ctx.inputs.race_date - w.end).days < int(sr["late_long_days"])
    if float(sw.target) >= 2.0 * low - EPS and not late:
        sw.long_target = pe.Meters(low)
        return low
    why = (
        f"within {sr['late_long_days']} days of the race a long swim is at most {sr['late_long_of_peak']:g} x "
        f"the peak long swim"
        if late
        else f"the week's {int(sw.target)} m are under twice that"
    )
    ctx.warnings.append(
        {
            "id": "long_swim_dropped",
            "dates": [w.start.isoformat()],
            "detail": (
                f"week {w.number}: the deload's long swim ({int(long_m)} m) is under the {int(low)} m long-swim minimum, "
                f"and {why}: easy swims instead"
            ),
        }
    )
    return long_m


def _race_sessions(w: pe.Week, ctx: pe.Context, carried: Sequence[pe.Session]) -> None:
    """The week's race sessions, for fill_week: the A race in the race week and each B race on its day."""
    if w.kind == "race":
        w.sessions.append(race_session(ctx.inputs))
    for d in w.days():
        b = ctx.b_race_on(d)
        if b is not None and not any(s.role == "b_race" and s.date == d for s in carried):  # a rebuild after it
            w.sessions.append(pe.Session(pe.session_key(d, "b"), d, "b_race", pe.Meters(0.0), (), b.kind))


def goal_limit(race_m: float, rules: Mapping[str, Any]) -> float:
    """The fastest goal speed goal_vs_threshold accepts, as a share of the threshold speed (by the race's length)."""
    table = swim_rules(rules)["feasibility"]["max_goal_of_threshold"]
    return next(float(v) for at, v in table if race_m <= float(at) + 1e-6)


def corrected_goal_s(inputs: pe.PlanInputs, threshold_mps: Optional[float], rules: Mapping[str, Any]) -> Optional[int]:
    """The corrected goal (s) for a goal goal_vs_threshold rejects: the race at the fastest speed it accepts, up to
    the whole minute (1.2.0 live test A11); None for a goal it accepts, no goal or no threshold."""
    if not inputs.goal_time_s or not threshold_mps:
        return None
    race = float(inputs.race_m)
    limit = goal_limit(race, rules)
    if round((race / inputs.goal_time_s) / threshold_mps, 3) <= limit:
        return None
    return int(math.ceil(race / (limit * threshold_mps) / 60.0) * 60)


def long_limit(ctx: pe.Context, start: _Start) -> Callable[[pe.Week, float, float], float]:
    sr = swim_rules(ctx.rules)
    cap = long_cap_m(ctx)

    def limit(w: pe.Week, target: float, step_ref: float) -> float:
        ref = max(step_ref, float(sr["long_min_m"]) - float(sr["long_step_m"]))
        return min(max(float(sr["long_share"]) * target, start.longest), ref + float(sr["long_step_m"]), cap)

    return limit


def long_held(ctx: pe.Context, start: _Start, weeks: Sequence[pe.Week]) -> Optional[Dict[str, Any]]:
    """The swims' long_held (pe.long_held, D-long): the long swim's cap and the longest recent swim."""
    cap = long_cap_m(ctx)
    limits: List[Tuple[Optional[float], str]] = [
        (cap, f"the long swim's cap ({int(round(cap))} m: {long_cap_terms(ctx)})"),
        (
            float(start.longest),
            f"your longest swim of the last 8 weeks ({int(round(start.longest))} m): a long "
            f"swim is never shorter than it while the week allows it",
        ),
    ]
    return pe.long_held(
        [w for w in weeks if not w.history],
        SPORT,
        "swim metres",
        lambda v: f"{int(round(v))} m",
        lambda x: float(x.distance),
        lambda w: float(w.volumes[SPORT].target),
        limits,
        int(pe.RULES["long_held_weeks"]),
        100.0,
    )


def supporting(ctx: pe.Context) -> bool:
    """The swims of a run or bike race's plan (plan_sports holds swim): no swim race of their own."""
    main = getattr(ctx.layout, "inputs", None)
    # 1.2.2: every swim of a fitness plan (no race at all), a plan of swims alone too
    return main is not None and (main.sport not in (SPORT, "tri") or main.goal != "race")


def support_long_cap_m(rules: Mapping[str, Any], longest: float, max_long_swim_m: float) -> float:
    """L2 (1.2.0 decision, best practice): a supporting swim's long-swim cap comes from the athlete's history, not
    a fixed race: 1.1 x the longest swim of the last 8 weeks, at most 4200 m, never under the 1500 m long-swim
    minimum (a swimmer with no long swim recently still gets one of 1500 m), then at most max_long_swim_m. It
    replaces the 1500 m "race" (MULTI_RULES support_swim_m) that capped every supporting long swim at 1650 m, so
    a swimmer of 2000 m swims planned 1600 m long swims; the weekly ceiling still uses that 1500 m."""
    sr = swim_rules(rules)
    cap = max(float(sr["long_min_m"]), min(float(sr["long_of_race"]) * float(longest), float(sr["long_max_m"])))
    return min(cap, float(max_long_swim_m))


def long_cap_m(ctx: pe.Context) -> float:
    sr = swim_rules(ctx.rules)
    if supporting(ctx):
        return support_long_cap_m(ctx.rules, float(ctx.longest), float(ctx.inputs.max_long_swim_m))
    return min(
        float(ctx.inputs.race_m) * float(sr["long_of_race"]), float(sr["long_max_m"]), float(ctx.inputs.max_long_swim_m)
    )


def long_cap_terms(ctx: pe.Context) -> str:
    """The terms of long_cap_m, for the warnings that name the cap."""
    if supporting(ctx):
        return (
            f"1.1 x your longest swim of the last 8 weeks ({int(round(float(ctx.longest)))} m), at least 1500 m, "
            f"at most 4200 m and max_long_swim_m"
        )
    return "1.1 x the race, at most 4200 m and max_long_swim_m"


def easy_cap_m(ctx: pe.Context, longest: float = 0.0) -> float:
    """The longest easy, technique or quality swim of a planned week, as the run's easy runs stop at easy_max: the
    long-swim cap (long_cap_m) or the longest recent swim (`longest`, the basis's longest_m), whichever is longer,
    and at least long_min_m. Without it a week with few swim days put its metres into one easy swim longer than
    any recent swim and up to three times the long swim (review 1.2.0 F2)."""
    return max(long_cap_m(ctx), float(longest), float(swim_rules(ctx.rules)["long_min_m"]))


def week_cap_m(ctx: pe.Context, long_m: float, longest: float = 0.0) -> float:
    """The longest easy, technique or quality swim of a week whose long swim's target is `long_m`: easy_cap_m, but
    no longer than the week's long swim (at least long_min_m), so the long swim is the week's longest swim and its
    steps (long_step_m a week) hold for every swim (review 1.2.0 MS-5: a novice full-distance triathlete got a
    4100 m threshold swim beside a 2800 m long swim). Owner decision for 1.2.0 (rule 1 of the swims): a strong
    swimmer whose recent swims were longer no longer keeps swims longer than the long swim (a fictional 1.5 km
    plan: 2400 m technique and threshold swims beside a 1600 m long swim); fill_week reports what that holds
    back (volume_capped), it does not move it."""
    floor = max(float(long_m), float(swim_rules(ctx.rules)["long_min_m"]))
    return min(easy_cap_m(ctx, longest), floor)
