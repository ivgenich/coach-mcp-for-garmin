"""Placement's parts (plan_engine, rules 6, 7 and 11): displaced runs and quality, the long run's and the easy
runs' helpers, the B-race notes, the easy share's limit, week 0 and the quality left.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from plan_engine.rules import _floor_m, EPS_M, km, LONG_YIELD_SHARE, Meters, monday, QUALITY_ROLES, RULES, week1_start
from plan_engine.sessions import hard_seconds, make_session, Session, session_key
from plan_engine.weeks import (
    b_first_long_day,
    B_KIND_TEXT,
    Context,
    easy_cap,
    long_room,
    long_time_cap,
    max_long_m,
    Week,
)
from plan_engine.calendar import calendar_week
from plan_engine.model import _planned, EASY_ROLES
from plan_engine.targets import hard_quality, quality_base


def _adjacent_ok(day: dt.date, hard_days: Set[dt.date]) -> bool:
    return (day - dt.timedelta(days=1)) not in hard_days and (day + dt.timedelta(days=1)) not in hard_days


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
