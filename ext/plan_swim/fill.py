"""The swim planner's fill: fill_week lays out one week's swims."""

from __future__ import annotations

import datetime as dt
import math
from typing import Dict, List, Optional, Sequence, Set, Tuple

import plan_engine as pe

from plan_swim.rules import EPS, QUALITY_SWIMS, SPORT, swim_rules
from plan_swim.pool import setup_of_ctx
from plan_swim.sessions import _m, _units, build_session
from plan_swim.place import (
    _fixed_swim,
    _race_sessions,
    _window,
    calendar_swims_text,
    deload_long_m,
    easy_cap_m,
    free_long_day,
    layout_long_text,
    long_day_options,
    open_day,
    week_cap_m,
)
from plan_swim.week_notes import (
    _check_short_week,
    _keep_easy_share,
    _say_days_taken,
    _window_sizes,
    blocked_share,
    calendar_share,
    last_long_m,
    window_shares,
)


def fill_week(
    w: pe.Week, ctx: pe.Context, hard: Set[dt.date], carried: Sequence[pe.Session] = (), longest: float = 0.0
) -> Tuple[float, int, float]:
    """Places week w's swims (its SportWeek's target and long target): the long swim on the first of its days that
    is open, outside a B window and not next to another hard swim; the quality swims on open days, earliest first,
    not next to a hard swim and at least last_quality_days_before_race before the race; easy swims on the other
    days. The week's volume is split evenly over its swims (the long one at its target; an easy swim on a B window
    day takes its window share, _window_sizes), each at least
    session_min_m (fewer swims in a small week: the easy ones go first) and at most week_cap_m(ctx, long target,
    longest) (the rest is not placed: warning volume_capped when the week ends short of its target). The race week
    places its swims latest first, each at least race_week_session_min_m (short openers, the last one or two days
    before the race; live test A9). (volume counted as placed
    with the blocked days' share, sessions, long swim metres) for assign_targets_for."""
    sr = swim_rules(ctx.rules)
    sw = w.volumes[SPORT]
    w.sessions = sorted(list(carried), key=lambda s: (s.date, s.key))
    used = {s.date for s in w.sessions}
    taken = math.fsum(float(s.distance) for s in w.sessions if s.counts)
    _race_sessions(w, ctx, carried)
    nominal = [d for d in w.days() if open_day(ctx, d) and d not in used]
    days = [d for d in nominal if d not in ctx.inputs.blocked_dates]
    target = float(sw.target) - taken
    # D-cal (1.2.0 app test 1.5): the calendar's long swim is the week's long swim (its share of the week stays off
    # the other swims and counts as placed: cal_credit), each hard calendar swim one of its quality swims
    cal = pe.calendar_stand_ins(ctx.fixed, SPORT, w, float(sw.long_target))
    laid_long: Optional[dt.date] = None
    laid_q: Optional[List[dt.date]] = None  # a multisport plan's week layout: the hard swims' days
    if ctx.layout is not None:
        laid_long, laid_q = ctx.layout.swim_days(w)
    # fuzz cluster R1: a rebuild on or after the long swim's day carries it (swum or due today); the rest of the
    # week plans no second one (it did: two long swims, the week over its growth cap), as the bike and run planners
    done_long = next((float(s.distance) for s in carried if s.role == "long" and s.sport == SPORT), None)
    # 5.6's deload long swim only in a week without a long calendar swim: a deload's long target under long_min_m
    # (its long_ref at least that) has the calendar's long swim stand in for it, as a normal week's (the merged
    # 5.6 and D-cal placed a 1500 m long swim beside the calendar's: calendar_counted, synthetic fuzz)
    long_m = (
        deload_long_m(w, ctx, float(sw.long_target), done_long is not None, laid_q is not None and laid_long is None)
        if cal.long is None
        else float(sw.long_target)
    )
    sized = float(sw.long_target) >= float(sr["long_min_m"]) or (
        w.kind == "deload" and float(sw.long_ref) >= float(sr["long_min_m"]) - EPS
    )
    cal_credit = 0.0
    if cal.long is not None and sized and not any(s.role == "long" and s.sport == SPORT for s in carried):
        cal_credit = min(float(sw.long_target), max(0.0, target))
        target -= cal_credit
        ctx.warnings.append(pe.calendar_long_warning(SPORT, cal.longs, cal_credit))
    long_credit = cal_credit
    # C1: every calendar swim of the week counts toward its metres (pe.calendar_credit), not only a long one's
    # share: the plan's own swims take what is left (a swim without metres: its share of the swim days)
    i = ctx.inputs
    bound = ctx.opens_after or ctx.snapshot.today
    swim_days_now = [
        d
        for d in w.days()
        if d.weekday() in i.swim_days
        and d.weekday() not in i.rest_days
        and bound < d < i.race_date
        and ctx.b_race_on(d) is None
    ]
    cal_vol, cal_counted = pe.calendar_credit(
        ctx.fixed, SPORT, w, bound, i.race_date, float(sw.long_target), float(sw.target) / max(1, len(swim_days_now))
    )
    if cal_vol > cal_credit:
        cal_extra = min(max(0.0, target), cal_vol - cal_credit)
        target -= cal_extra
        cal_credit += cal_extra
    sw.cal_credit = cal_credit
    if (
        not nominal
        and target > 0
        and w.kind == "normal"
        and ctx.layout is not None
        and any(
            d.weekday() in ctx.inputs.swim_days
            and d.weekday() not in ctx.inputs.rest_days
            and (ctx.opens_after or ctx.snapshot.today) < d < ctx.inputs.race_date
            and not _fixed_swim(ctx, d)
            for d in w.days()
        )
    ):
        # 1.2.0 app test: the week layout gave every swim day to another sport (a brick week's long ride on the
        # one swim day): said, not a week without swims and no word
        ctx.warnings.append(
            {
                "id": "volume_capped",
                "dates": [w.start.isoformat()],
                "detail": (
                    f"week {w.number}: no swim this week: the week's other sessions take its swim days (one session "
                    f"of each kind a day, the hard-day spacing); another swim day leaves room"
                ),
            }
        )
    long_day: Optional[dt.date] = None
    long_gone = False
    if cal_credit > long_credit and not long_credit and long_m > target - EPS:
        # C1: the long swim fits in what the calendar's swims leave, or there is none (calendar_volume says so)
        if target < float(sr["long_min_m"]) - EPS:
            long_gone = long_m >= float(sr["long_min_m"])
            long_m = 0.0
        else:
            long_m = math.floor(target / 100.0 + 1e-9) * 100.0
    if long_m >= float(sr["long_min_m"]) and done_long is None and not long_credit:
        long_day = (
            free_long_day(w, ctx, hard, carried) if laid_q is None else (laid_long if laid_long in days else None)
        )
        near = pe.near_calendar_long(ctx.fixed, SPORT, long_day, w, long_m) if long_day is not None else None
        if near is None and long_day is None and laid_q is None:
            # D-cal: the long swim's free days are all near another week's long calendar swim
            near = next(
                (
                    f
                    for f in (
                        pe.near_calendar_long(ctx.fixed, SPORT, d, w, long_m)
                        for d in long_day_options(w, ctx)
                        if d in days
                    )
                    if f is not None
                ),
                None,
            )
            if near is not None and free_long_day(w, ctx, hard, carried, near_ok=True) is None:
                near = None  # no day for it even without the calendar's long swim: long_swim_dropped says why
        if near is not None:  # said: calendar_long, not long_swim_dropped
            ctx.warnings.append(pe.calendar_near_warning(SPORT, near, w))
            long_day = None
        elif long_day is None and days:
            why = (
                layout_long_text(w, ctx)
                if laid_q is not None and laid_long is None
                else "no open swim day for the long swim (next to another hard swim, blocked or in a B window)"
                if pe.has_race(ctx.rules)
                else "no open swim day for the long swim (next to another hard swim or blocked)"
            )
            ctx.warnings.append(
                {
                    "id": "long_swim_dropped",
                    "dates": [w.start.isoformat()],
                    "detail": f"week {w.number}: {why}" + calendar_swims_text(ctx, w),
                }
            )
    plan: Dict[dt.date, str] = {}
    if long_day is not None:
        plan[long_day] = "long"
        hard.add(long_day)
    lost = blocked_share(target, long_m if long_day is not None else 0.0, len(nominal), len(days))
    room = target - lost
    race_gap = int(sr["last_quality_days_before_race"])
    # live test A9: the race week's swims go on the days nearest the race (latest first), each at least the race
    # week's shorter minimum, so a 2000 m race week holds two openers, the last one or two days before the race,
    # not one swim on its Tuesday and nothing for four days
    race_week = w.kind == "race"
    session_min = float(sr["race_week_session_min_m" if race_week else "session_min_m"])
    quality = list(w.quality)
    if cal.hard:  # D-cal: each hard calendar swim takes one of the week's hard quality swims
        cal_kinds, cal_used = pe.calendar_quality_left(
            quality, cal.hard, lambda q: (q[: -len("_short")] if q.endswith("_short") else q) in QUALITY_SWIMS
        )
        quality = list(cal_kinds)
        if cal_used:
            ctx.warnings.append(pe.calendar_quality_warning(SPORT, cal_used))
    for c in carried:  # a rebuild in the week: a kind swum already (up to today) is not planned again
        done = next((q for q in quality if c.role in (q, q[: -len("_short")] if q.endswith("_short") else q)), None)
        if (
            done is None
            and c.sport == SPORT
            and c.role == "threshold"
            and "intervals" in quality
            and "threshold" not in quality
        ):
            done = "intervals"  # N6: the week's interval turn, swum as the threshold set its dose cap held
        if done is not None:
            quality.remove(done)
    if laid_q is not None:  # the layout's hard swims: the first of the week's hard kinds, as many as it has days
        slots = len(laid_q)
        kept: List[str] = []
        for q in quality:
            if (q[: -len("_short")] if q.endswith("_short") else q) in QUALITY_SWIMS:
                if slots <= 0:
                    continue
                slots -= 1
            kept.append(q)
        quality = kept
    for q in quality:
        role = q[: -len("_short")] if q.endswith("_short") else q
        is_hard = role in QUALITY_SWIMS
        pool = days if laid_q is None or not is_hard else [d for d in laid_q if d in days]
        if laid_q is not None and not is_hard:
            pool = [d for d in days if d not in laid_q]
        day = next(
            (
                d
                for d in (pool[::-1] if race_week else pool)
                if d not in plan
                and not _window(ctx, d)
                and (
                    not is_hard
                    or (pe._adjacent_ok(d, hard) and d not in hard and (ctx.inputs.race_date - d).days >= race_gap)
                )
            ),
            None,
        )
        if day is None:
            ctx.warnings.append(
                {
                    "id": "swim_quality_dropped",
                    "dates": [w.start.isoformat()],
                    "detail": f"week {w.number}: no open swim day for the {role} swim (next to a hard "
                    + (
                        "swim, blocked, in a B window or too close to the race)"
                        if pe.has_race(ctx.rules)
                        else "swim or blocked)"
                    )
                    + calendar_swims_text(ctx, w),
                }
            )
            continue
        plan[day] = q
        if is_hard:
            hard.add(day)
    rest = [d for d in days if d not in plan][:: -1 if race_week else 1]
    others = room - (long_m if long_day is not None else 0.0)
    keep = sorted(plan.items())
    n_max = max(0, int(others // session_min))
    # rule 2 (1.2.0 app test): a leftover under the shortest swim, with a swim day still free, is no shortfall
    slack = others if n_max == 0 and 0 < others and rest else 0.0
    extra = [k for k in keep if k[1] != "long"]
    while len(extra) > n_max and extra:  # too small a week for every quality swim: the last ones go
        drop = extra.pop()
        del plan[drop[0]]
        hard.discard(drop[0])
        dropped = drop[1][: -len("_short")] if drop[1].endswith("_short") else drop[1]
        if dropped in QUALITY_SWIMS:  # release review F1: said, not a week without a quality swim and no word
            ctx.warnings.append(
                {
                    "id": "swim_quality_dropped",
                    "dates": [w.start.isoformat()],
                    "detail": (
                        f"week {w.number}: too small a week for the {dropped} swim beside the long swim (every swim at "
                        f"least {int(float(sr['session_min_m']))} m)"
                    ),
                }
            )
    n_easy = max(0, min(len(rest), n_max - len(extra)))
    for d in rest[:n_easy]:
        plan[d] = "easy"
    share = window_shares(plan, ctx)
    size = _window_sizes(share, others, session_min)
    each = max(size.values(), default=0.0)  # a full day's swim: the quality swims' (never on a window day)
    # Few swim days: no swim longer than the plan's long swim may be (easy_cap_m) nor, in a week with a long swim,
    # than that long swim (week_cap_m, rule 1 of the swims: the long swim caps every swim of its week); the rest is
    # not placed (reported by volume_capped, never moved to another day), and the quality swims' dose caps are
    # shares of the metres the week can hold instead of its target. What only the week's long
    # swim holds back (`withheld`) counts as placed for the chain, as a blocked day's share does: the long swim's
    # step limits the other swims, not the weeks after (else a week of two swim days shrank every week after it).
    wide = easy_cap_m(ctx, longest)
    # rule 1 in a week with no long swim (a deload, a taper week, a week whose long swim found no day; not the race
    # week's openers): the last long swim, at this week's share of that week's target
    # D-cal: a week whose long swim is the calendar's keeps rule 1 at its long-swim target (else its other swims
    # took the long swim's metres and one easy swim could pass the daily report's long-swim time: cross_engine)
    last = None if long_day is not None or long_credit or done_long is not None or race_week else last_long_m(w, ctx)
    top = (
        week_cap_m(ctx, long_m, longest)
        if long_day is not None or long_credit
        else week_cap_m(ctx, done_long, longest)
        if done_long is not None
        else week_cap_m(ctx, last, longest)
        if last is not None
        else wide
    )
    dose_of = float(sw.target)
    capped = each > top + EPS
    withheld = 0.0
    windowed: List[str] = []  # the window days' swims held to their share of the capped full day's
    spill = 0.0  # the metres the cap holds back (said by volume_capped)
    free_left = False  # a swim day of the week left free
    if capped:  # a window day's swim keeps its share of the capped full day's (never under the shortest swim)
        held = {d: min(m, max(top * share[d], min(session_min, m))) for d, m in size.items()}
        withheld = math.fsum(max(0.0, min(m, wide) - held[d]) for d, m in size.items())
        windowed = [d.isoformat() for d in sorted(held) if held[d] < min(size[d], top) - EPS]
        # rule 1 of the swims (owner decision for 1.2.0): the metres the week's long swim holds back would go to
        # another easy swim on a free swim day. The split above already gives a swim to every free swim day the
        # week's metres allow at session_min each (n_max), so a week that leaves a swim day free holds back less
        # than one more swim (every held swim is at least session_min, top at least long_min_m): those metres
        # are not placed, and volume_capped says so with their numbers, as when no swim day is free
        spill = math.fsum(m - held[d] for d, m in size.items())
        free_left = any(x not in plan for x in days)
        if free_left:
            # 1.2.2 review: those metres are a leftover under the shortest swim with a swim day still free, so
            # no shortfall for the chain either (rule 2, as `slack` above when no swim fits beside the long
            # one). They were: a swimmer of 2000-2299 m a week (under two swims of session_min) was planned
            # one swim cut at the cap (1500 m), the next week grew from that cut swim, never reached two
            # swims, and the whole block stayed at one 1500 m swim a week
            slack += max(0.0, spill - withheld)
        # the dose caps are shares of the metres the week's swims hold under the few-swim-days cap (easy_cap_m),
        # before rule 1's hold (what the long swim holds back still counts as placed for the chain), but never so
        # large that the week's quality work at its caps leaves under easy_share_min of the metres it swims easy
        # (_keep_easy_share would then take a quality swim out; a yard pool's swims round down to whole 100 yd).
        # Verifier of final6: a share of the held metres
        # alone (two swims of at most a 1600 m long swim, 18% of 3200 m = 576 m) took the smallest threshold set
        # (6 x 100) and interval set (8 x 50) out of every two-swim week, so a triathlon block lost its quality
        # swims to technique swims
        setup = setup_of_ctx(ctx)  # the metres the swims will hold, rounded down to whole 100 pool units
        swum = math.fsum(
            _m(_units(x, setup), setup) for x in ([long_m] if long_day is not None else []) + list(held.values())
        )
        kinds = {q[: -len("_short")] if q.endswith("_short") else q for q in plan.values()} & set(QUALITY_SWIMS)
        caps_q = dict(sr["dose_caps"])
        if "threshold" not in kinds:  # N6: an interval set the cap cannot hold is swum as the threshold set
            caps_q["intervals"] = max(float(caps_q.get("intervals", 0.0)), float(caps_q.get("threshold", 0.0)))
        share_q = math.fsum(float(caps_q.get(k, 0.0)) for k in kinds)
        room = swum * (1.0 - float(sr["easy_share_min"])) / share_q if share_q > 0.0 else math.inf
        before = (long_m if long_day is not None else 0.0) + math.fsum(min(m, wide) for m in size.values())
        dose_of = min(dose_of, max(swum, min(before, room)))
        each, size = top, held
    placed_long = done_long or 0.0
    for d in sorted(plan):
        q = plan[d]
        role = q[: -len("_short")] if q.endswith("_short") else q
        if role == "long":
            s = build_session(d, "long", long_m, ctx)
        else:
            s = build_session(
                d,
                role,
                size[d],
                ctx,
                cap_m=dose_of * float(sr["dose_caps"].get(role, 0.0)),
                short=q.endswith("_short"),
                small=race_week,
            )
            if s is None and q == "intervals" and "threshold" not in plan.values():
                # N6: a build or peak week whose interval set its dose cap cannot hold (10%) swims the threshold set
                # (18%) instead of a technique swim, as before the quality swim took the two kinds in turn
                s = build_session(d, "threshold", size[d], ctx, cap_m=dose_of * float(sr["dose_caps"]["threshold"]))
            if s is None and role in QUALITY_SWIMS:  # too small for the set: technique, else easy
                hard.discard(d)
                s = build_session(d, "technique", size[d], ctx) or build_session(
                    d, "easy", size[d], ctx, small=race_week
                )
                ctx.warnings.append(
                    {
                        "id": "swim_quality_downgraded",
                        "dates": [d.isoformat()],
                        "detail": (
                            f"week {w.number}: the week is too small for the smallest {role} set (its dose cap "
                            f"{int(float(sr['dose_caps'][role]) * 100)}% of {int(dose_of)} m, or the swim's "
                            f"{int(size[d])} m): " + (f"{pe.a_an(s.role)} swim instead" if s is not None else "no swim")
                        ),
                    }
                )
            elif s is None:
                s = build_session(d, "easy", size[d], ctx, small=race_week)
        if s is None:
            continue
        if s.role == "long":
            placed_long = float(s.distance)
        w.sessions.append(s)
    _keep_easy_share(w, ctx, hard, each, carried)
    w.sessions.sort(key=lambda s: (s.date, s.key))
    got = math.fsum(float(s.distance) for s in w.sessions if s.counts and s.sport == SPORT) + lost + cal_credit
    n_got = sum(1 for s in w.sessions if s.counts and s.sport == SPORT)
    held_by_long = long_day is not None or done_long is not None or last is not None or bool(long_credit)
    # short of the target beyond the rounding, or (rule 1) metres the week's long swim holds back that no free
    # swim day took, a 100 m step or more: said with their numbers even within the rounding slack
    if capped and (got < float(sw.target) - 100.0 * max(1, n_got) or (held_by_long and spill >= 100.0 - EPS)):
        why = (
            "the week's long swim is its longest swim"
            if long_day is not None or done_long is not None
            # C14 (1.2.2): "the week has no long swim: the last one, at this week's share of its week, is its
            # longest swim" could not be read
            else "the week has no long swim of its own, so its swims stop at the last long swim before it, scaled "
            "to this week's metres"
            if last is not None
            else "the long-swim cap or the longest recent swim"
        )
        # app test 6a: the numbers of the swims as built. A yard pool builds whole yard sets, so a 1600 m cap
        # swims 1554 m (1700 yd): G12 said "no swim is longer than 1600 m" and "the other 200 m are not placed"
        # (the cap's arithmetic) beside 1554 m swims and 337 m not placed
        top_built = max((float(s.distance) for s in w.sessions if s.counts and s.sport == SPORT), default=top)
        unplaced = float(sw.target) - got
        rest_why = ""
        if held_by_long and spill > EPS and unplaced >= 0.5:  # rule 1: the metres no swim took, with their numbers
            # verifier of final6 (F5): a swim day the athlete gave that the week's other sessions, a calendar swim
            # or a B race took is named, not "no free swim day" as if they had given none
            i = ctx.inputs
            gone = [
                d.isoformat()
                for d in w.days()
                if d.weekday() in i.swim_days
                and d.weekday() not in i.rest_days
                and d not in i.blocked_dates
                and (ctx.opens_after or ctx.snapshot.today) < d < i.race_date
                and d not in days
                and d not in used
            ]
            rest_why = f"; the other {int(round(unplaced))} m are not placed: " + (
                f"under the shortest swim ({int(session_min)} m)"
                if free_left
                else "no other swim day is open for another easy swim (the week's other sessions"
                + (", a calendar swim or a B race take " if pe.has_race(ctx.rules) else " or a calendar swim take ")
                + f"{', '.join(gone)})"
                if gone
                else "no free swim day for another easy swim"
            )
        # owner's second live test F3: the metres the week swims, not with the blocked dates' share (`got`, which
        # the volume chain counts as placed, so a week said it ended at more metres than it swims); that share is
        # said on its own
        blocked = sorted(d.isoformat() for d in w.days() if d in ctx.inputs.blocked_dates and d in nominal)
        ctx.warnings.append(
            {
                "id": "volume_capped",
                "dates": [w.start.isoformat()],
                "detail": f"week {w.number}: no swim is longer than {int(round(top_built))} m "
                f"({why}), so the week ends at {int(round(got - lost - cal_credit))} of "
                f"{int(round(float(sw.target)))} m ({n_got} swim{'' if n_got == 1 else 's'})"
                + (
                    f"; the blocked date(s) {', '.join(blocked)} take their share ({int(round(lost))} m)"
                    if lost > EPS and blocked
                    else ""
                )
                + (
                    f"; the easy swim(s) on {', '.join(windowed)}, in a B race's window, "
                    f"take their share of a full day's swim"
                    if windowed
                    else ""
                )
                # D-cal: the calendar's share before the metres not placed, which are
                # the target less the swims and that share
                + (
                    f"; the long swim on the calendar on {cal.long.date.isoformat()} "
                    f"stands in for the week's long swim ({int(round(long_credit))} m)"
                    if cal.long is not None and long_credit
                    else ""
                )
                + (
                    f"; the other swims on the calendar take {int(round(cal_credit - long_credit))} m"
                    if cal_credit > long_credit
                    else ""
                )
                + rest_why,
            }
        )
    sw.credit = float(max(0.0, min(float(sw.target) - got - withheld, target * calendar_share(w, ctx) + slack)))
    if (
        ctx.layout is not None
        and w.kind == "normal"
        and not capped
        and nominal
        and got + withheld + sw.credit < float(sw.target) - 100.0 * max(1, n_got)
    ):
        _say_days_taken(w, ctx, nominal)
    _check_short_week(
        w, ctx, (lost, [d for d in nominal if d not in days]), slack, others, (len(days), len(plan)), got, cal_credit
    )
    if cal_credit > long_credit + EPS:
        ctx.warnings.append(pe.calendar_volume_warning(SPORT, cal_counted, cal_vol, float(sw.target), long_gone))
    _close_week(sw, blocked_share(target, 0.0, len(nominal), len(days)) - lost, got, withheld)
    return got + withheld + sw.credit, n_got, placed_long


def _close_week(sw: pe.SportWeek, more: float, got: float, withheld: float) -> None:
    """fill_week's last step: SportWeek.withheld, and SportWeek.credit with the blocked days counted at an even
    share of the target (`more`: that share less blocked_share's), the metres the week would have swum there,
    up to its target. The smaller share beside a long swim sizes this week's other swims only, so the weeks
    after grow as before (1.2.3: counted at the smaller share, a blocked week whose swims stayed as they were
    lowered the next ones, and a week after it lost a swim it held)."""
    sw.credit += float(max(0.0, min(more, float(sw.target) - got - withheld - sw.credit)))
    sw.withheld = float(withheld)
