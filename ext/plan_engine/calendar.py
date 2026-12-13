"""Calendar stand-ins (plan_engine; 1.2.0 app test 1.5, owner decision D-cal): sessions already on the calendar
that stand in for the plan's own, and their warnings.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from plan_engine.rules import b_race_blocks, monday, WEEKDAYS
from plan_engine.sessions import Session
from plan_engine.inputs import FixedSession, PlanInputs
from plan_engine.weeks import B_KIND_TEXT, b_long_limit, BWindow, Context, Week


# --- calendar stand-ins (1.2.0 app test 1.5, owner decision D-cal) --------------------------------------------
# A long calendar session of a sport is the week's long session of that sport, and a hard one one of its quality
# sessions: the planners (the run's fill_week, plan_ride.fill_week for the rides, plan_swim.fill_week) place no
# other long session of the sport that week nor within CALENDAR_LONG_GAP_DAYS of it, and one quality session fewer
# per hard calendar session, each said in a warning that names the calendar date (calendar_long, calendar_quality).
# The long session's share of the week stays off the easy sessions (the calendar one stands in for it). Before, a
# 10K placed its long run on the Sunday of a week whose calendar already held three long runs, and no word.
CALENDAR_LONG_OF_TARGET = 0.8  # a calendar session this big (x the week's long target, in its unit) is long too
CALENDAR_LONG_GAP_DAYS = 2  # no plan long session of the sport this near a calendar one (another week's)
CALENDAR_NOUN = {"run": "run", "bike": "ride", "swim": "swim"}


def calendar_volume(f: FixedSession, sport: str) -> Optional[float]:
    """A calendar session's volume in `sport`'s unit (plan_sports: metres for a run or swim, seconds for a ride);
    None when the calendar gives none."""
    if sport == "bike":
        return f.minutes * 60.0 if f.minutes else None
    return f.km * 1000.0 if f.km else None


def calendar_credit(
    fixed: Mapping[dt.date, Sequence[FixedSession]],
    sport: str,
    w: "Week",
    after: dt.date,
    before: dt.date,
    long_target: float,
    day_share: float,
    estimate: Optional[Callable[[FixedSession], Optional[float]]] = None,
) -> Tuple[float, List[FixedSession]]:
    """C1 (1.2.0 coach review of D-cal, "a calendar session counts toward the week"): the volume week w's calendar
    sessions of `sport` (days after `after`, before `before`) count toward its target, in the sport's unit, and
    those sessions. Each one's own volume (calendar_volume), else estimate(f) (a run's minutes at the easy
    pace), else the week's long target for a long one, else one day's share of the week (day_share). The planner
    sizes its own sessions of the week from the target less this (never under 0), so the calendar's km, minutes
    or metres are no longer added on top of a full week (a 10K's week of 42.9 km held 65 km of calendar runs and
    16.8 km of the plan's)."""
    total = 0.0
    used: List[FixedSession] = []
    for d in w.days():
        if not after < d < before:
            continue
        for f in fixed.get(d, ()):
            if f.own or f.sport != sport:
                continue
            v = calendar_volume(f, sport)
            if v is None and estimate is not None:
                v = estimate(f)
            if v is None:
                v = long_target if calendar_long(f, sport, long_target) else day_share
            total += max(0.0, float(v))
            used.append(f)
    return total, used


def acwr_calendar_clause(fixed: Iterable[FixedSession], days: Iterable[dt.date], acute_days: int) -> str:
    """C1: acwr_floor's clause naming the Garmin calendar's sessions in the acute days ending on the held `days`
    (they count in the planned load and the plan never cuts them); "" when there are none."""
    held = sorted(set(days))
    if not held:
        return ""
    lo, hi = held[0] - dt.timedelta(days=acute_days - 1), held[-1]
    cal = sorted(
        {
            f.date
            for f in fixed
            if not f.own
            and lo <= f.date <= hi
            and any(d - dt.timedelta(days=acute_days - 1) <= f.date <= d for d in held)
        }
    )
    if not cal:
        return ""
    on = [d.isoformat() for d in cal]
    named = on[0] if len(on) == 1 else ", ".join(on[:-1]) + f" and {on[-1]}"
    return (
        f"; the Garmin calendar's session{'' if len(on) == 1 else 's'} on {named} count"
        f"{'s' if len(on) == 1 else ''} in that load and the plan never cuts "
        f"{'it' if len(on) == 1 else 'them'}"
    )


def calendar_volume_warning(
    sport: str, used: Sequence[FixedSession], counted: float, target: float, long_gone: bool
) -> Dict[str, Any]:
    """calendar_volume (C1): the calendar sessions of `sport` that count toward the week, what they count
    (`counted`, in the sport's unit), the week's target and what they leave of it to the plan's own sessions (a
    target, so a later cut of those sessions, said in its own warning, leaves the text true)."""
    noun = CALENDAR_NOUN.get(sport, sport)
    left = target - counted
    days = [f.date.isoformat() for f in used]
    on = days[0] if len(days) == 1 else ", ".join(days[:-1]) + f" and {days[-1]}"
    text = (
        f"the {noun}{'' if len(days) == 1 else 's'} on the calendar on {on} count"
        f"{'s' if len(days) == 1 else ''} toward this week's {calendar_volume_text(sport, target)} "
        f"({calendar_volume_text(sport, counted)}): "
        + (
            f"they leave {calendar_volume_text(sport, left)} of it to the plan's own {noun}s"
            if left > 0
            else f"they leave nothing of it, so the plan places no {noun} of its own this week"
        )
    )
    if long_gone:
        text += f"; no long {noun} of the plan this week, the {noun}s left are too small for one"
    return {"id": "calendar_volume", "dates": days, "detail": text}


def calendar_long(f: FixedSession, sport: str, long_target: float) -> bool:
    """f is a long calendar session of `sport`: classified long (get_daily_status's rule), or at least
    CALENDAR_LONG_OF_TARGET x the week's long target (long_target, in the sport's unit). Never the plan's own."""
    if f.own or f.sport != sport:
        return False
    if f.long:
        return True
    v = calendar_volume(f, sport)
    return v is not None and long_target > 0 and v >= CALENDAR_LONG_OF_TARGET * long_target


@dataclasses.dataclass(frozen=True)
class CalendarStandIns:
    """What week w's calendar holds of a sport: its long sessions (long: the first) and its hard sessions."""

    long: Optional[FixedSession]
    hard: Tuple[FixedSession, ...]
    longs: Tuple[FixedSession, ...] = ()


def calendar_stand_ins(
    fixed: Mapping[dt.date, Sequence[FixedSession]], sport: str, w: "Week", long_target: float
) -> CalendarStandIns:
    inweek = [f for d in w.days() for f in fixed.get(d, ()) if not f.own and f.sport == sport]
    longs = tuple(f for f in inweek if calendar_long(f, sport, long_target))
    return CalendarStandIns(longs[0] if longs else None, tuple(f for f in inweek if f.hard), longs)


def near_calendar_long(
    fixed: Mapping[dt.date, Sequence[FixedSession]], sport: str, day: dt.date, w: "Week", long_target: float
) -> Optional[FixedSession]:
    """A long calendar session of `sport` outside week w within CALENDAR_LONG_GAP_DAYS of `day` (a long session of
    the plan may not go on `day`), or None."""
    for k in range(-CALENDAR_LONG_GAP_DAYS, CALENDAR_LONG_GAP_DAYS + 1):
        d = day + dt.timedelta(days=k)
        if w.start <= d <= w.end:
            continue
        hit = next((f for f in fixed.get(d, ()) if calendar_long(f, sport, long_target)), None)
        if hit is not None:
            return hit
    return None


def calendar_quality_left(
    quality: Sequence[str], hard: Sequence[FixedSession], is_hard: Callable[[str], bool]
) -> Tuple[Tuple[str, ...], List[FixedSession]]:
    """(the week's quality kinds less one hard kind, the last first, per hard calendar session; the calendar
    sessions that took one)."""
    kinds = list(quality)
    used: List[FixedSession] = []
    for f in hard:
        k = next((i for i in range(len(kinds) - 1, -1, -1) if is_hard(kinds[i])), None)
        if k is None:
            break
        del kinds[k]
        used.append(f)
    return tuple(kinds), used


def calendar_volume_text(sport: str, v: float) -> str:
    """A volume in `sport`'s unit as the plan says it: km for a run, min for a ride, m for a swim."""
    if sport == "bike":
        return f"{int(round(v / 60.0))} min"
    if sport == "swim":
        return f"{int(round(v))} m"
    return f"{round(v / 1000.0, 1)} km"


def calendar_long_warning(sport: str, longs: Sequence[FixedSession], credit: float = 0.0) -> Dict[str, Any]:
    """calendar_long for the week of the long calendar sessions `longs` (every one of the week, by date);
    credit: the week's long target they stand in for (in the sport's unit), which the plan's other sessions of
    the sport do not take."""
    noun = CALENDAR_NOUN.get(sport, sport)
    share = (
        f" (the {calendar_volume_text(sport, credit)} of the week's long-{noun} target stay off its other {noun}s)"
        if credit > 0
        else ""
    )
    days = [f.date.isoformat() for f in longs]
    said = (
        f"the long {noun} on the calendar on {days[0]} is"
        if len(days) == 1
        else f"the long {noun}s on the calendar on {', '.join(days[:-1])} and {days[-1]} stand in for"
    )
    return {
        "id": "calendar_long",
        "dates": days,
        "detail": f"{said} this week's long {noun}: the plan places no other long {noun} this week{share}",
    }


def calendar_near_warning(sport: str, f: FixedSession, w: "Week") -> Dict[str, Any]:
    noun = CALENDAR_NOUN.get(sport, sport)
    return {
        "id": "calendar_long",
        "dates": [w.start.isoformat(), w.end.isoformat()],
        "detail": f"no long {noun} this week: its days for one are within {CALENDAR_LONG_GAP_DAYS} days of the "
        f"long {noun} on the calendar on {f.date.isoformat()}",
    }


def calendar_quality_warning(sport: str, used: Sequence[FixedSession]) -> Dict[str, Any]:
    noun = CALENDAR_NOUN.get(sport, sport)
    days = ", ".join(f.date.isoformat() for f in used)
    n = len(used)
    return {
        "id": "calendar_quality",
        "dates": [f.date.isoformat() for f in used],
        "detail": (
            f"the hard {noun} on the calendar on {days} counts as one of this week's quality sessions: "
            f"the plan places one fewer"
            if n == 1
            else f"the hard {noun}s on the calendar on {days} count as {n} of this week's quality sessions: "
            f"the plan places {n} fewer"
        ),
    }


def calendar_race_warnings(
    fixed: Iterable[FixedSession],
    weeks: Sequence["Week"],
    inputs: PlanInputs,
    windows: Sequence["BWindow"],
    today: dt.date,
) -> List[Dict[str, Any]]:
    """Rules v5 (V2-F6): the long and hard calendar sessions (not the plan's own) in the A race's taper and race
    weeks (calendar_in_taper) and on a B race's mini-taper or recovery days, of a sport that race shapes
    (calendar_in_b_window). The plan keeps calendar sessions as they are and shapes only its own sessions there,
    so an 18 km calendar run on the Wednesday of race week, or a long calendar run two days after a B race,
    stood in a tapered week with no word."""
    kind_of = {w.start: w.kind for w in weeks}
    late: List[FixedSession] = []
    near: Dict[dt.date, List[FixedSession]] = {}
    for f in sorted(fixed, key=lambda x: (x.date, x.sport)):
        if f.own or not (f.long or f.hard) or not today < f.date < inputs.race_date:
            continue
        if kind_of.get(monday(f.date)) in ("taper", "race"):
            late.append(f)
            continue
        bw = next(
            (x for x in windows if (f.date in x.mini or f.date in x.recovery) and b_race_blocks(x.race.kind, f.sport)),
            None,
        )
        if bw is not None:
            near.setdefault(bw.race.date, []).append(f)

    def items(fs: Sequence[FixedSession]) -> str:
        parts = [
            f"the {'long' if f.long else 'hard'} {CALENDAR_NOUN.get(f.sport, 'session')} on {f.date.isoformat()}"
            for f in fs
        ]
        return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]

    out: List[Dict[str, Any]] = []
    if late:
        first = min(late, key=lambda f: f.date)
        out.append(
            {
                "id": "calendar_in_taper",
                "dates": [f.date.isoformat() for f in late],
                "detail": (
                    f"on the calendar, {items(late)} {'is' if len(late) == 1 else 'are'} in the taper before the race (from "
                    f"{(inputs.race_date - first.date).days} days before it): the plan tapers its own sessions and keeps "
                    f"the calendar's as they are, so shorten or move {'it' if len(late) == 1 else 'them'} yourself to "
                    f"reach the race rested"
                ),
            }
        )
    for bw in windows:
        fs = near.get(bw.race.date)
        if not fs:
            continue
        before = [f for f in fs if f.date < bw.race.date]
        where = (
            "mini-taper days before"
            if len(before) == len(fs)
            else "recovery days after"
            if not before
            else "mini-taper and recovery days around"
        )
        out.append(
            {
                "id": "calendar_in_b_window",
                "dates": [f.date.isoformat() for f in fs],
                "detail": (
                    f"on the calendar, {items(fs)} {'is' if len(fs) == 1 else 'are'} on the {where} the "
                    f"{B_KIND_TEXT.get(bw.race.kind, bw.race.kind)} B race on {bw.race.date.isoformat()}: the plan keeps "
                    f"its own sessions easy on those days (rule 7) and the calendar's as they are, so shorten or move "
                    f"{'it' if len(fs) == 1 else 'them'} yourself"
                ),
            }
        )
    return out


CALENDAR_REST_NAMED = 4  # calendar_on_rest_day names up to this many sessions, then counts the rest


def calendar_rest_day_warnings(
    fixed: Iterable[FixedSession], weeks: Sequence["Week"], inputs: PlanInputs, today: dt.date
) -> List[Dict[str, Any]]:
    """Rules v5 (owner's decision 3): calendar_on_rest_day, one warning for the calendar sessions (not the plan's
    own) of a sport the plan schedules that are on one of the plan's rest days (rest_days, which every planned
    sport's week layout keeps free of its own sessions). The plan keeps calendar sessions as they are, so that
    week the day is no rest day, and nothing said so. Report only: no session changes. The text has no race
    term, so a fitness plan says it as it is."""
    starts = {w.start for w in weeks}
    on = [
        f
        for f in sorted(fixed, key=lambda x: (x.date, x.sport))
        if not f.own
        and f.sport in inputs.sports
        and f.date.weekday() in inputs.rest_days
        and today < f.date < inputs.race_date
        and monday(f.date) in starts
    ]
    if not on:
        return []
    parts = [
        f"the {CALENDAR_NOUN.get(f.sport, 'session')} on {f.date.isoformat()} ({WEEKDAYS[f.date.weekday()]})"
        for f in on
    ]
    more = len(parts) - (CALENDAR_REST_NAMED - 1) if len(parts) > CALENDAR_REST_NAMED else 0
    if more:
        parts = parts[: CALENDAR_REST_NAMED - 1] + [f"{more} more calendar sessions"]
    one = len(on) == 1
    named = parts[0] if one else ", ".join(parts[:-1]) + " and " + parts[-1]
    return [
        {
            "id": "calendar_on_rest_day",
            "dates": [f.date.isoformat() for f in on],
            "detail": (
                f"on the calendar, {named} {'is on a rest day' if one else 'are on rest days'} of the plan: the plan places "
                f"no session of its own there and keeps the calendar's as {'it is' if one else 'they are'}, so it does not "
                f"count on {'that day' if one else 'those days'} as rest; move {'it' if one else 'them'} to another day to "
                f"keep the rest {'day' if one else 'days'}"
            ),
        }
    ]


def calendar_warnings(
    fixed: Iterable[FixedSession],
    weeks: Sequence["Week"],
    inputs: PlanInputs,
    windows: Sequence["BWindow"],
    today: dt.date,
) -> List[Dict[str, Any]]:
    """The report-only warnings about the calendar's own sessions that every plan builder adds once its weeks
    are final: calendar_in_taper and calendar_in_b_window (calendar_race_warnings), then calendar_on_rest_day."""
    fixed = list(fixed)
    return calendar_race_warnings(fixed, weeks, inputs, windows, today) + calendar_rest_day_warnings(
        fixed, weeks, inputs, today
    )


def calendar_counted_problems(
    weeks: Sequence["Week"], fixed: Iterable[FixedSession], long_target: Optional[Callable[["Week", str], float]] = None
) -> List[str]:
    """The invariant calendar_counted: no long session of the plan in a week whose calendar holds a long session of
    its sport, nor within CALENDAR_LONG_GAP_DAYS of one. long_target(week, sport): the week's long target in the
    sport's unit, for the size rule (None: only sessions classified long count)."""
    cal = [f for f in fixed if not f.own]
    out: List[str] = []
    for w in weeks:
        for s in w.sessions:
            if s.role != "long" or s.history:
                continue
            sport = s.sport
            lt = long_target(w, sport) if long_target is not None else 0.0
            hit = next(
                (
                    f
                    for f in cal
                    if (w.start <= f.date <= w.end or abs((f.date - s.date).days) <= CALENDAR_LONG_GAP_DAYS)
                    and calendar_long(f, sport, lt)
                ),
                None,
            )
            if hit is not None:
                noun = CALENDAR_NOUN.get(sport, sport)
                out.append(
                    f"week {w.number}: a long {noun} on {s.date.isoformat()} beside the long {noun} on the "
                    f"calendar on {hit.date.isoformat()}"
                )
    return out


def closed_days(w: Week, ctx: Context) -> bool:
    """A week with a run day on or before the day the plan opens (today, or a rebuilt plan's opens_after): the
    plan puts no run on it, and like a blocked date what the week loses to it is not a shortfall (rule 2)."""
    bound = ctx.opens_after or ctx.snapshot.today
    run_days = set(ctx.inputs.run_days) - set(ctx.inputs.rest_days)
    return w.start <= bound and any(d <= bound and d.weekday() in run_days for d in w.days())


def step_counts(ctx: Context, s: Session, weeks: Sequence[Week]) -> bool:
    """Rule 3: a normal week's long run (21+ days out) the next +2 km step counts from, unless rule 7 limits
    it (5-13 days before a B race, or the first after one)."""
    return b_long_limit(ctx, s.date, weeks, skip=s)[0] is None


def long_gap(w: Week, ctx: Context) -> bool:
    """Rule 3's gap: a normal or deload week with no long run in the plan that has a blocked run day or no run
    at all (travel, a week off); a blocked run day is none when the week's long run is the calendar's (D-cal) on
    a day not blocked.
    The first normal week's long run after it returns to the last normal week's long run before the gap, with no
    +2 km step (deloads and B-race holds between them change nothing); the step resumes the week after."""
    if w.kind not in ("normal", "deload") or any(s.role == "long" for s in w.sessions):
        return False
    i = ctx.inputs
    run_days = set(i.run_days) - set(i.rest_days)
    if not any(s.counts for s in w.sessions):
        return True
    if not any(d in i.blocked_dates and d.weekday() in run_days for d in w.days()):
        return False
    # a blocked run day leaves no gap when the calendar's long run, on a day not blocked, is the week's (D-cal)
    return not (
        w.cal_credit > 0
        and any(
            f.date not in i.blocked_dates for f in calendar_stand_ins(ctx.fixed, "run", w, float(w.long_target)).longs
        )
    )


def base_floor(ctx: Context) -> float:
    """Rule 2's floor: the km a normal week's successors grow from are never under base_floor_of_km0 x km0
    (at most the week's own target, and at most what a clean week of its run days places at that size)."""
    return float(ctx.rules.get("base_floor_of_km0", 0.0)) * float(ctx.km0)


def calendar_week(w: Week, ctx: Context) -> bool:
    """A week with a blocked date or a fixed calendar session, or (D-cal, 1.2.0 app test 1.5) a day within
    CALENDAR_LONG_GAP_DAYS of another week's long calendar run (its long run may have no day): what it loses to
    them is not a cap."""
    return any(d in ctx.inputs.blocked_dates or d in ctx.fixed for d in w.days()) or any(
        near_calendar_long(ctx.fixed, "run", d, w, float(w.long_target)) is not None
        for d in (w.start, w.start + dt.timedelta(days=1), w.end - dt.timedelta(days=1), w.end)
    )
