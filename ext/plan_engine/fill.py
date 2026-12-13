"""Placement (plan_engine, rules 6, 7 and 11): the sessions of a week laid on its days (fill_week), the dry fill
(_free_dry) and a week cut to a limit (_cap_week). The long run's and the quality days are in place, the helpers
(displaced runs, the long and easy runs, B-race notes, week 0) in fill_parts.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Dict, List, Optional, Sequence, Set

from plan_engine.rules import _floor_m, a_an, EPS_M, km, Meters, QUALITY_ROLES
from plan_engine.sessions import make_session, quality_work, Session, session_key, Step
from plan_engine.planners import long_run_weekday
from plan_engine.weeks import b_long_limit, b_long_reason, Context, easy_cap, late_full_limit, late_long_limit, Week
from plan_engine.calendar import (
    calendar_credit,
    calendar_long_warning,
    calendar_near_warning,
    calendar_quality_left,
    calendar_quality_warning,
    calendar_stand_ins,
    calendar_volume_warning,
    near_calendar_long,
)
from plan_engine.model import _planned, EASY_ROLES
from plan_engine.targets import hard_quality, quality_base
from plan_engine.fill_parts import (
    _adjacent_ok,
    _cap_at_long_run,
    _cap_mini_days,
    _easy_run_count,
    _easy_run_on_spare_day,
    _limit_easy_share,
    _long_most,
    _long_run_yields,
    _mini_days,
    _quality_displaced,
    _quality_moves,
    _runs_displaced,
    _spread_days,
    _spread_rest,
    quality_left,
)
from plan_engine.place import _FALLBACK_TEXT, place_week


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
