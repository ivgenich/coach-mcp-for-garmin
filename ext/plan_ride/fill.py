"""The ride planner's fill: place_week and fill_week lay out one week's rides."""

from __future__ import annotations

import datetime as dt
import itertools
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe

from plan_ride.state import (
    BikePlan,
    DELOAD_LEFTOVER_SAID_S,
    EPS_S,
    RIDE_RULES,
    _FALLBACK_TEXT,
    long_ride_day,
    long_ride_weekday,
    ride_days,
    sw,
)
from plan_ride.targets import count_given, late_long_limit
from plan_ride.fill_easy import (
    _adjacent_ok,
    _easy_rides,
    _event_long_yields,
    _free_ride_day,
    b_long_capped,
    calendar_share,
    tri_leg_need_s,
    week_credit,
)


# --- placement and filling -------------------------------------------------------------------------------------


def long_day_options(bp: BikePlan, w: pe.Week) -> List[dt.date]:
    i = bp.inputs
    pref = w.start + dt.timedelta(days=long_ride_day(i))
    if long_ride_weekday(i) == long_ride_day(i):
        return [pref, pref - dt.timedelta(days=1), pref + dt.timedelta(days=1)]
    days = [w.start + dt.timedelta(days=k) for k in sorted(ride_days(i))]
    return sorted(days, key=lambda d: (abs((d - pref).days), -d.toordinal()))


def place_week(
    bp: BikePlan, w: pe.Week, hard_before: Set[dt.date], quality: Sequence[str], want_long: bool
) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
    """(long-ride day, [(quality kind, day)]): no two hard-or-long days touch (the race, fixed hard land sessions
    and the plan's hard days so far count). Fallbacks, each with a warning: drop Q2, move the long ride one day,
    make Q1 an easy ride, drop the long ride. A multisport plan takes the days of its week layout instead."""
    if bp.ctx.layout is not None:
        laid: Tuple[Optional[dt.date], List[Tuple[str, dt.date]]] = bp.ctx.layout.place_bike(bp, w, quality, want_long)
        return laid
    days = [d for d in w.days() if bp.rideable(d)]
    if not days:
        if any(bp.open_day(d) for d in w.days()):
            bp.ctx.warnings.append(
                {
                    "id": "no_rides_blocked",
                    "dates": [w.start.isoformat(), w.end.isoformat()],
                    "detail": "no rides planned this week: every ride day is a blocked date",
                }
            )
        return None, []
    gap = int(pb.RULES["last_quality_days_before_race"])
    free = [
        d for d in days if (bp.inputs.race_date - d).days >= gap and bp.ctx.window_factor(d) is None
    ]  # v4 (step E): no long or quality ride in a B window
    taken = set(hard_before) | {
        d for d in w.days() + [w.start - dt.timedelta(days=1), w.end + dt.timedelta(days=1)] if bp.event_hard(d)
    }
    options = long_day_options(bp, w)
    pref = options[0]
    # D-cal (1.2.0 app test 1.5): never within CALENDAR_LONG_GAP_DAYS of another week's long calendar ride
    near = (
        {d: pe.near_calendar_long(bp.ctx.fixed, pb.SPORT, d, w, float(sw(w).long_target)) for d in options}
        if want_long
        else {}
    )
    long_opts: List[Optional[dt.date]] = (
        [d for d in options if d in free and w.start <= d <= w.end and near.get(d) is None] if want_long else [None]
    )
    if want_long and not long_opts:
        hit = next(
            (f for d in options if d in free and w.start <= d <= w.end for f in [near.get(d)] if f is not None), None
        )
        if hit is not None:  # every day a long ride had is near a calendar long ride: said, not long_dropped
            bp.ctx.warnings.append(pe.calendar_near_warning(pb.SPORT, hit, w))
            want_long, long_opts = False, [None]
    qs = list(quality)

    def try_place(long_day: Optional[dt.date], kinds: Sequence[str]) -> Optional[List[Tuple[str, dt.date]]]:
        if long_day is not None and not _adjacent_ok(long_day, taken):
            return None
        used = set(taken) | ({long_day} if long_day else set())
        cands = [d for d in free if d != long_day and d not in used]
        for combo in itertools.combinations(cands, len(kinds)):
            busy = set(used)
            ok = True
            for d in combo:
                if not _adjacent_ok(d, busy) or d in busy:
                    ok = False
                    break
                busy.add(d)
            if ok:
                return list(zip(kinds, combo))
        return None

    def moved(day: Optional[dt.date]) -> List[str]:
        return ["long_moved"] if day is not None and day != pref else []

    attempts: List[Tuple[Optional[dt.date], List[str], List[str]]] = []
    if long_opts:
        for alt in long_opts:
            attempts.append((alt, qs, moved(alt)))
            if len(qs) > 1:
                attempts.append((alt, qs[:1], moved(alt) + ["q2_dropped"]))
        for alt in long_opts:
            attempts.append((alt, [], moved(alt) + (["q1_dropped"] if qs else [])))
    # without the long ride (a week without one: long_opts is [None] above): when no long day was open, and
    # (release review RL-5) when every open one failed the spacing too, so a long ride that has no day is always
    # said (before, it fell through to no long or quality ride and no word)
    if want_long:
        attempts.append((None, qs, ["long_dropped"]))
        if len(qs) > 1:
            attempts.append((None, qs[:1], ["long_dropped", "q2_dropped"]))
        if qs:
            attempts.append((None, [], ["long_dropped", "q1_dropped"]))
    for long_day, kinds, why in attempts:
        placed = try_place(long_day, kinds)
        if placed is None:
            continue
        for part in why:
            bp.ctx.warnings.append(
                {
                    "id": part,
                    "dates": [w.start.isoformat(), w.end.isoformat()],
                    "detail": _long_moved_text(bp, pref, long_day, gap, near.get(pref))
                    if part == "long_moved"
                    else _FALLBACK_TEXT[part],
                }
            )
        return long_day, placed
    return None, []


def _long_moved_text(
    bp: BikePlan, pref: dt.date, day: Optional[dt.date], gap: int, near: Optional[pe.FixedSession] = None
) -> str:
    """long_moved's reason in a bike plan, as the run's (plan_engine._long_moved_text): the long-ride day blocked,
    closed to a ride (not a ride day, a rest day, a calendar ride, a B race day), in a B race's window or too near
    the race for a long ride; else the hard-day spacing. Owner's second live test (final5 open 2): every move said
    "moved one day to keep hard days apart", also off a blocked Saturday, and two days when it went that far."""
    where = f"to {day.isoformat()}" if day is not None else ""
    if near is not None:  # D-cal: near another week's long calendar ride
        why = (
            f"{pref.isoformat()} is within {pe.CALENDAR_LONG_GAP_DAYS} days of the long ride on the calendar on "
            f"{near.date.isoformat()}"
        )
    elif pref in bp.inputs.blocked_dates:
        why = f"{pref.isoformat()} is blocked"
    elif not bp.rideable(pref):
        why = f"{pref.isoformat()} is not open for a ride"
    elif bp.ctx.window_factor(pref) is not None:
        why = f"{pref.isoformat()} is in a B race's window"
    elif (bp.inputs.race_date - pref).days < gap:
        why = f"{pref.isoformat()} is under {gap} days before the race"
    else:
        return f"the long ride moved off its day ({pref.isoformat()}) {where} to keep hard days apart"
    return f"the long ride moved off its day {where}: {why}"


def ride_hard_share(sessions: Sequence[pe.Session]) -> Tuple[float, float]:
    """(quality seconds, all seconds) of the rides among `sessions` (the races left out)."""
    rides = [s for s in sessions if s.counts and s.sport == pb.SPORT]
    return sum(pb.quality_seconds(s) for s in rides), sum(pb.ride_seconds(s) for s in rides)


def _hard_share_ok(sessions: Sequence[pe.Session]) -> bool:
    hard, total = ride_hard_share(sessions)
    return not pe.easy_share_over(hard, total, float(pb.RULES["easy_share_min"]))


def fill_week(bp: BikePlan, w: pe.Week, hard_before: Set[dt.date]) -> None:
    """Week w's rides: the long ride, the quality rides, then easy rides on the ride days left (spread away from
    hard days, 45-90 min each); the race on its day. A rebuilt plan's carried rides (up to today) stay; only the
    days after today are planned, for the week's target less what they planned."""
    br = pb.RULES
    v = sw(w)
    carried = [s for s in w.sessions if s.history]
    target = v.target - sum(pb.ride_seconds(s) for s in carried if s.counts)
    quality = list(w.quality)
    for s in carried:  # a quality kind or the long ride already ridden this week is not planned again
        kind = next((q for q in quality if q.split("_short")[0] == s.role), None)
        if kind is not None:
            quality.remove(kind)
    want_long = v.long_target >= float(br["easy_min_s"]) and not any(s.role == "long" for s in carried)
    if (
        w.kind == "deload"
        and not want_long
        and v.long_ref >= float(br["easy_min_s"]) - EPS_S
        and not any(s.role == "long" for s in carried)
    ):
        # long_said (5.6's sibling): the deload factor took the long ride under the shortest ride the plan
        # plans; said, not a deload without its long ride and no word
        bp.ctx.warnings.append(
            {
                "id": "long_ride_dropped",
                "dates": [w.start.isoformat()],
                "detail": (
                    f"week {w.number}: the deload's long ride ({pb.minutes(v.long_target)} min) is under the "
                    f"{pb.minutes(float(br['easy_min_s']))}-minute minimum of a ride: easy rides instead"
                ),
            }
        )
    if want_long and w.kind == "b_race":  # v4 (step E): a B week's long ride only on a day outside the window
        want_long = any(bp.ctx.window_factor(d) is None for d in long_day_options(bp, w)[:3] if w.start <= d <= w.end)
    # D-cal (1.2.0 app test 1.5): the calendar's long ride is the week's long ride (its share of the week stays off
    # the easy rides), each hard calendar ride one of its quality rides
    cal = pe.calendar_stand_ins(bp.ctx.fixed, pb.SPORT, w, float(v.long_target))
    cal_credit = 0.0
    if cal.long is not None and want_long:
        cal_credit = min(float(v.long_target), max(0.0, target))
        target -= cal_credit
        want_long = False
        bp.ctx.warnings.append(pe.calendar_long_warning(pb.SPORT, cal.longs, cal_credit))
    long_credit = cal_credit
    # C1: every calendar ride of the week counts toward its ride time (pe.calendar_credit), not only a long one's
    # share: the plan's own rides take what is left (a day without a duration: its share of the ride days)
    i = bp.inputs
    nominal = [d for d in w.days() if d.weekday() in ride_days(i) and d < i.race_date and bp.ctx.b_race_on(d) is None]
    cal_vol, cal_counted = pe.calendar_credit(
        bp.ctx.fixed,
        pb.SPORT,
        w,
        bp.ctx.opens_after or bp.today,
        i.race_date,
        float(v.long_target),
        float(v.target) / max(1, len(nominal)),
    )
    if cal_vol > cal_credit:
        extra = min(max(0.0, target), cal_vol - cal_credit)
        target -= extra
        cal_credit += extra
    v.cal_credit = cal_credit
    if cal.hard:
        cal_kinds, cal_used = pe.calendar_quality_left(quality, cal.hard, lambda q: True)
        quality = list(cal_kinds)
        if cal_used:
            bp.ctx.warnings.append(pe.calendar_quality_warning(pb.SPORT, cal_used))
    long_day, placed = place_week(bp, w, hard_before, quality, want_long)
    near = (
        pe.near_calendar_long(bp.ctx.fixed, pb.SPORT, long_day, w, float(v.long_target))
        if long_day is not None
        else None
    )
    if near is not None:  # a week layout's long-ride day next to another week's calendar long ride
        bp.ctx.warnings.append(pe.calendar_near_warning(pb.SPORT, near, w))
        long_day = None
    rides: List[pe.Session] = []
    if long_day is not None:
        long_s = v.long_target
        late = late_long_limit(bp, long_day, bp.ctx.all_weeks)
        if late is not None:
            long_s = pb.floor_s(min(long_s, late))
        capped_s = b_long_capped(bp, long_day, long_s)
        if capped_s >= float(br["easy_min_s"]):
            rides.append(pb.make_ride(pe.session_key(long_day, "bike"), long_day, "long", capped_s))
        elif w.kind in ("normal", "deload") and capped_s == long_s:  # long_said: a B race's limit says it itself
            bp.ctx.warnings.append(
                {
                    "id": "long_ride_dropped",
                    "dates": [w.start.isoformat()],
                    "detail": (
                        f"week {w.number}: the long ride ({pb.minutes(long_s)} min) is under the "
                        f"{pb.minutes(float(br['easy_min_s']))}-minute minimum of a ride"
                        + (
                            f": within {br['late_long_days']} days of the race a long ride is at most "
                            f"{float(br['late_long_of_peak']):g} x the peak long ride"
                            if late is not None
                            else ""
                        )
                        + "; easy rides instead"
                    ),
                }
            )
        long_s = capped_s
    shortened: Dict[dt.date, Dict[str, Any]] = {}  # quality_shortened, said for the rides the week keeps
    for kind, day in placed:
        short = kind.endswith("_short")
        role = kind[: -len("_short")] if short else kind
        work = pb.quality_work(role, v.target, short=short)
        if work is None and not short:
            # 1.2.0 app test: a week too small for the full set (a 2 x 15 min threshold ride needs 333 min a week
            # under its 9% cap) gets the role's short set instead of no quality ride at all
            work = pb.quality_work(role, v.target, short=True)
            if work is not None:
                shortened[day] = {
                    "id": "quality_shortened",
                    "dates": [day.isoformat()],
                    "detail": (
                        f"the week is too small for a full {role} ride: its short set ({work[0]} x "
                        f"{int(work[1] // 60)} min) instead"
                    ),
                }
        if work is None:
            bp.ctx.warnings.append(
                {
                    "id": "quality_too_small",
                    "dates": [day.isoformat()],
                    "detail": f"the week is too small for {pe.a_an(role)} ride",
                }
            )
            continue
        rides.append(pb.make_ride(pe.session_key(day, "bike"), day, role, work=work))
    # the fixed parts past the week's target (a small week): quality rides off from the last, then the long ride
    while sum(pb.ride_seconds(s) for s in rides) > target + EPS_S and any(s.role in pb.QUALITY_ROLES for s in rides):
        drop = [s for s in rides if s.role in pb.QUALITY_ROLES][-1]
        rides.remove(drop)
        shortened.pop(drop.date, None)
        # 1.2.0 app test: said, as rule 2's run cut is (a week of only its long ride had no quality and no word)
        bp.ctx.warnings.append(
            {
                "id": "quality_too_small",
                "dates": [drop.date.isoformat()],
                "detail": (f"the week is too small for its long ride and {pe.a_an(drop.role)} ride"),
            }
        )
    bp.ctx.warnings.extend(shortened[d] for d in sorted(shortened))
    for s in [s for s in rides if s.role == "long"]:
        if pb.ride_seconds(s) > target + EPS_S:
            rides.remove(s)
            if pb.floor_s(target) >= float(br["easy_min_s"]):
                rides.append(pb.make_ride(s.key, s.date, "long", pb.floor_s(target)))
    easy = _easy_rides(bp, w, rides, carried, target)
    while not _hard_share_ok(rides + carried + easy) and any(s.role in pb.QUALITY_ROLES for s in rides):
        drop = [s for s in rides if s.role in pb.QUALITY_ROLES][-1]
        rides.remove(drop)
        bp.ctx.warnings.append(
            {
                "id": "quality_dropped",
                "dates": [drop.date.isoformat()],
                "detail": "a quality ride would take the week under 80% of its time easy",
            }
        )
        easy = _easy_rides(bp, w, rides, carried, target)
    easy = _event_long_yields(bp, w, rides, carried, target, easy)
    rides += easy
    v.credit = week_credit(bp, w, target, rides, carried) + cal_credit  # D-cal: the calendar's long ride counts
    _say_small_leftover(bp, w, target, rides, easy)
    if cal_credit > long_credit + EPS_S:
        gone = want_long and not any(s.role == "long" for s in rides)
        bp.ctx.warnings.append(pe.calendar_volume_warning(pb.SPORT, cal_counted, cal_vol, float(v.target), gone))
    for d in w.days():
        b = bp.ctx.b_race_on(d)  # v4 (step E): the B race on its day
        if b is not None and d > bp.today and not any(s.role == "b_race" and s.date == d for s in carried):
            rides.append(pe.Session(pe.session_key(d, "b"), d, "b_race", pe.Meters(0.0), (), b.kind, sport=pb.SPORT))
        if d == bp.inputs.race_date and not any(s.role == "race" for s in carried):
            steps = (pe.Step("interval", "time", float(bp.event_s), None),) if bp.event_s else ()
            rides.append(pe.Session(pe.session_key(d, "race"), d, "race", pe.Meters(0.0), steps, sport=pb.SPORT))
    w.sessions = sorted(carried + rides, key=lambda s: (s.date, s.key))
    for s in w.sessions:
        if s.hard_or_long:
            hard_before.add(s.date)


def _say_small_leftover(
    bp: BikePlan, w: pe.Week, target: float, rides: Sequence[pe.Session], easy: Sequence[pe.Session]
) -> None:
    """volume_capped for a normal week whose long and quality rides leave a leftover under one easy ride
    (easy_min_s) that is over cut_long_yield_share of the week (1.2.0 final review V1): rule 2 counts such a
    leftover as ridden, so the week said nothing, while a triathlon's ramped build weeks rode up to 14% under
    their target week after week (only the quality and long rides fit, the long ride at the preset's longest
    ride). A week a few minutes short says nothing, as before. A deload too (1.2.3 app test: a fitness deload whose
    long ride took the week, no day left for an easy ride, ended under its target with no word). A deload says
    a leftover from DELOAD_LEFTOVER_SAID_S (15 min) even under a tenth of the week, and one whose ride days its
    long and quality rides all take says that (owner's 1.2.3 rerun); a week of a given bike_quality that leaves a
    ride day empty says any leftover past the rides' rounding (round_s)."""
    if w.kind not in ("normal", "deload") or w.history or easy:
        return
    br = pb.RULES
    planned = sum(pb.ride_seconds(s) for s in rides if s.counts)
    left = target - planned - target * calendar_share(bp, w)
    deload = w.kind == "deload"
    # owner's 1.2.3 rerun (C): a week of a given bike_quality with a ride day left empty says it too, a few
    # minutes short or more (a gran fondo's base weeks ended 12 and 27 min short, Thursday empty, with no word)
    given = count_given(bp) and _free_ride_day(bp, w, rides)
    low = float(RIDE_RULES["cut_long_yield_share"]) * target
    if deload:
        low = min(low, DELOAD_LEFTOVER_SAID_S)
    if given:
        low = float(br["round_s"])
    full = deload and left >= float(br["easy_min_s"]) - EPS_S and not _free_ride_day(bp, w, rides)
    if not (low < left < float(br["easy_min_s"]) or full):
        return
    longs = [pb.ride_seconds(s) for s in rides if s.role == "long"]
    quality = [pb.ride_seconds(s) for s in rides if s.role in pb.QUALITY_ROLES]
    kept = ""
    need = tri_leg_need_s(bp)
    if (
        longs
        and bp.tri_need_s is not None
        and not quality
        and max(longs) >= pb.floor_s(bp.longest) - EPS_S
        and max(longs) - (float(br["easy_min_s"]) - left) < need - EPS_S
    ):
        # owner's second live test (N2): a long ride at the longest recent ride that does not give way to an easy
        # ride, as the race's bike leg needs it (_event_long_yields); one already under that need is held by the
        # longest recent ride (_event_long_yields' floor, min(need, longest)), and says so (re-review of N2: "an
        # easy ride beside it would take it under the 200 min" of a 60-minute ride)
        kept = (
            f", kept: an easy ride beside it would take it under the {pb.minutes(need)} min the race's bike leg needs"
            if max(longs) >= need - EPS_S
            else f", kept: your longest ride of the last {pb.RULES['history_weeks']} weeks "
            f"({pb.minutes(bp.longest)} min), under the {pb.minutes(need)} min the race's bike leg needs"
        )
    held = (f"the long ride ({pb.minutes(max(longs))} min{kept})" if longs else "no long ride") + (
        f" and {len(quality)} quality ride{'s' if len(quality) > 1 else ''} ({pb.minutes(sum(quality))} min)"
        if quality
        else ""
    )
    why = (
        "take every ride day"
        if full
        else f"leave {pb.minutes(left)} min, under one {pb.minutes(float(br['easy_min_s']))}-minute easy ride"
    )
    bp.ctx.warnings.append(
        {
            "id": "volume_capped",
            "dates": [w.start.isoformat()],
            "detail": (
                f"week {w.number}: the rides stop at {pb.minutes(planned)} of {pb.minutes(target)} min: {held} {why}, so "
                f"the {'deload' if deload else 'week'} has no easy ride"
            ),
        }
    )
