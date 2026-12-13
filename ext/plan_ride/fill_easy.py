"""The ride planner's easy rides: free days, the event's long ride, the easy rides, week 0 and the B-race caps."""

from __future__ import annotations

import datetime as dt
import math
from typing import Dict, List, Optional, Sequence, Set

import plan_bike as pb
import plan_engine as pe

from plan_ride.state import BikePlan, EPS_S, RIDE_RULES, planned_s, ride_days, sw
from plan_ride.targets import history_floor


def _adjacent_ok(day: dt.date, hard: Set[dt.date]) -> bool:
    return (day - dt.timedelta(days=1)) not in hard and (day + dt.timedelta(days=1)) not in hard


def _free_ride_day(bp: BikePlan, w: pe.Week, rides: Sequence[pe.Session]) -> bool:
    """Whether week w has a ride day its rides (and the rides carried into it) leave free."""
    used = {s.date for s in rides} | {s.date for s in w.sessions if s.history}
    return any(bp.rideable(d) and d not in used for d in w.days())


def tri_leg_need_s(bp: BikePlan) -> float:
    """What a triathlon's bike leg needs of the long ride: its estimated duration, at most the preset's longest
    ride (bp.cap there; long_short_of_race reads the same); 0 without the leg's duration."""
    return min(float(bp.event_s), float(bp.cap)) if bp.event_s else 0.0


def _event_long_yields(
    bp: BikePlan,
    w: pe.Week,
    rides: List[pe.Session],
    carried: Sequence[pe.Session],
    target: float,
    easy: List[pe.Session],
) -> List[pe.Session]:
    """The easy rides of week w once the long ride gives up what keeps one easy ride out (release review F2).
    The event's part of the long ride (long_room: up to long_event_share x the week) can leave a small week a
    leftover under one easy ride (easy_min_s) beside its long and quality rides; with a ride day still free the
    week then held its long ride only, short of its target by up to 44 min that rule 2's credit counted as ridden
    (a 1 h/week rider's normal weeks 30-45% under target, the deloads bigger than the weeks around them). Then the
    long ride is shortened so that one easy ride fits, never under its room without the event's part (long_share
    x the week, the longest recent ride); when that room is under one easy ride (no long ride without the
    event's part) or the week is a reduced one (deload, taper, race week), the long ride goes and easy rides fill
    the week (a reduced week's long ride follows its factor, so the event's part is what kept it). A normal week's
    long ride the event's part did not raise keeps rule 2's credit as before. `rides` changes in place."""
    br = pb.RULES
    easy_min = float(br["easy_min_s"])
    longs = [s for s in rides if s.role == "long"]
    if easy or not longs:
        return easy
    left = target - sum(pb.ride_seconds(s) for s in rides)
    used = {s.date for s in rides} | {s.date for s in carried}
    # owner's 1.2.3 rerun 2: a leftover a second short of one easy ride is no easy ride either (_easy_rides needs
    # easy_min); a build deload of 184.99 min held its 140-min long ride alone and said nothing, the base deload
    # beside it 135 min and an easy ride
    if not (EPS_S < left < easy_min and any(bp.rideable(d) and d not in used for d in w.days())):
        return easy
    long_ride = longs[0]
    # the long ride's room without the event's part: the longest recent ride, unless history_floor already cut
    # it (1.2.0 live test B2: a short triathlon's leg, the week's quality ride), when it yields like the event's
    # part (B4: a ramped week's leftover under one easy ride otherwise held a sprint's week 25% under its target),
    # when that leftover is over cut_long_yield_share of the week (a week a few minutes short keeps its long ride)
    hist, cut_why = history_floor(bp, target)
    # owner's second live test (N2): in a triathlon a long ride held at the floor itself (the longest recent ride,
    # under twice the leg) yields the same way, down to what the race's bike leg needs (tri_leg_need_s): with no
    # quality ride (bike_quality 0) a custom-leg triathlon rode that one long ride every normal week, well under
    # its target, as the B2 shape did before; a long ride the leg still needs is kept (and said: volume_capped).
    # Only in a week with no quality ride: one with a quality ride keeps a long ride that built up to the floor
    # (a 70.3's build weeks otherwise dipped from it in the odd week whose leftover just reached the yield)
    at_floor = (
        bp.tri_need_s is not None
        and not cut_why
        and not any(s.role in pb.QUALITY_ROLES for s in rides)
        and pb.ride_seconds(long_ride) >= pb.floor_s(hist) - EPS_S
    )
    yields = (bool(cut_why) or at_floor) and left > float(RIDE_RULES["cut_long_yield_share"]) * target
    own = max(float(br["long_share"]) * target, 0.0 if yields else hist)
    if at_floor and yields:
        own = max(own, min(tri_leg_need_s(bp), hist))
    raised = pb.ride_seconds(long_ride) > pb.floor_s(own) + EPS_S
    cut = pb.floor_s(pb.ride_seconds(long_ride) - (easy_min - left))
    if not bp.event_s:
        # owner's 1.2.3 rerun (A): with no event duration (rides recorded without a distance give no speed) a
        # deload whose leftover is one easy ride at the whole minute the plan shows (a ride target is not rounded:
        # 44.86 of 184.86 min beside a 140-min long ride) held its long ride alone, under target by what reads as
        # an easy ride, while the base deload beside it rode 135 min and an easy ride; it yields as the deload
        # below does, the long ride shorter by what the easy ride needs while it stays longer than any easy ride
        if w.kind != "deload" or round(left / 60.0) * 60.0 < easy_min or cut < float(br["easy_max_s"]) - EPS_S:
            return easy
        rides[rides.index(long_ride)] = pb.make_ride(long_ride.key, long_ride.date, "long", cut)
        return _easy_rides(bp, w, rides, carried, target)
    if not raised and w.kind == "normal":
        return easy
    if raised and cut >= max(pb.floor_s(own), easy_min):
        rides[rides.index(long_ride)] = pb.make_ride(long_ride.key, long_ride.date, "long", cut)
        if at_floor and yields and w.kind == "normal" and cut < bp.longest - EPS_S:
            bp.floor_cut.setdefault(w.start, set()).add("easy")
    elif w.kind == "deload" and cut >= float(br["easy_max_s"]) - EPS_S:
        # 5.6's sibling (owner's Claude-app test): a deload keeps its long ride, shorter by what one easy ride
        # needs, while it stays longer than any easy ride (90 min); it went with no word before
        rides[rides.index(long_ride)] = pb.make_ride(long_ride.key, long_ride.date, "long", cut)
    elif own < easy_min or w.kind != "normal":
        rides.remove(long_ride)
        if w.kind in ("normal", "deload"):  # long_said: the week says why it has no long ride
            bp.ctx.warnings.append(
                {
                    "id": "long_ride_dropped",
                    "dates": [w.start.isoformat()],
                    "detail": (
                        f"week {w.number}: the long ride ({pb.minutes(pb.ride_seconds(long_ride))} min) leaves "
                        f"{pb.minutes(max(0.0, left))} min of the week's {pb.minutes(target)} min, under one "
                        f"{pb.minutes(easy_min)}-minute easy ride, and "
                        + (
                            f"shorter by that it would be no longer than an easy ride ({pb.minutes(float(br['easy_max_s']))} "
                            f"min)"
                            if w.kind == "deload"
                            else f"its share of the week without the race's part ({pb.minutes(own)} min) is under one easy ride"
                            if pe.has_race(bp.ctx.rules)
                            else f"at its own share of the week ({pb.minutes(own)} min) it is under one easy ride"
                        )
                        + ": easy rides instead"
                    ),
                }
            )
    else:
        return easy
    return _easy_rides(bp, w, rides, carried, target)


def calendar_share(bp: BikePlan, w: pe.Week) -> float:
    """The share of week w's ride days the calendar takes (1.2.0 app test, rule 2): a ride day of the plan
    (before the race, not a B race day) that is a blocked date or holds a fixed ride of the calendar. What the
    week loses to them is no shortfall, as a run week's calendar items are not (plan_engine.calendar_week)."""
    i = bp.inputs
    nominal = [d for d in w.days() if d.weekday() in ride_days(i) and d < i.race_date and bp.ctx.b_race_on(d) is None]
    # C1: a fixed ride's day no longer: its ride time counts toward the week (pe.calendar_credit, cal_credit)
    lost = [d for d in nominal if d in i.blocked_dates]
    return len(lost) / len(nominal) if nominal else 0.0


def week_credit(
    bp: BikePlan, w: pe.Week, target: float, rides: Sequence[pe.Session], carried: Sequence[pe.Session]
) -> float:
    """SportWeek.credit of a bike week: the ride time it counts as placed though it is not (rule 2): the
    calendar's share of its target (calendar_share), and what is left under one easy ride (easy_min_s) when a
    ride day of the week is still free (the leftover is too small for a ride, not short of days). Never more
    than the week is short of its target."""
    gap = target - sum(pb.ride_seconds(s) for s in rides if s.counts)
    if gap <= EPS_S:
        return 0.0
    cal = target * calendar_share(bp, w)
    rest = gap - cal
    used = {s.date for s in rides} | {s.date for s in carried}
    free = any(bp.rideable(d) and d not in used for d in w.days())
    slack = rest if 0 < rest < float(pb.RULES["easy_min_s"]) and free else 0.0
    return float(min(gap, cal + slack))


def _easy_rides(
    bp: BikePlan, w: pe.Week, rides: Sequence[pe.Session], carried: Sequence[pe.Session], target: float
) -> List[pe.Session]:
    """The easy rides that fill week w's target beside `rides` and `carried`: on the ride days left, those not
    next to a hard day first, an even split of 45-90 min each (warning volume_capped at 90 min)."""
    br = pb.RULES
    for d in w.days():  # the week's easy rides are planned again: their floors too
        bp.easy_floors.pop(pe.session_key(d, "bike"), None)
    used = {s.date for s in rides} | {s.date for s in carried}
    left = target - sum(pb.ride_seconds(s) for s in rides)
    easy_min, easy_max = float(br["easy_min_s"]), float(br["easy_max_s"])
    easy_days = [d for d in w.days() if bp.rideable(d) and d not in used]
    if (
        not easy_days
        and left > float(br["round_s"]) * max(1, len(rides))
        and calendar_share(bp, w) == 0
        and w.kind == "normal"
    ):
        # 1.2.0 app test: three ride days that hold a long ride and two quality rides end every week short, and
        # the weeks after grow from what it got: said, not silent
        bp.ctx.warnings.append(
            {
                "id": "volume_capped",
                "dates": [w.start.isoformat()],
                "detail": (
                    "every ride day holds a long or quality ride, so the week ends below its target (another ride day "
                    "or bike_quality 1 leaves room for easy rides)"
                ),
            }
        )
    if not easy_days or left < easy_min:
        return []
    k = min(len(easy_days), int(left // easy_min))
    hard = {s.date for s in list(rides) + list(carried) if s.hard_or_long} | {d for d in w.days() if bp.event_hard(d)}
    lay = bp.ctx.layout
    # in a plan with runs, a day where the ride leaves the runs room first (MultiLayout.takes_run_day)
    ranked = sorted(
        easy_days, key=lambda d: (lay is not None and lay.takes_run_day(pb.SPORT, d), not _adjacent_ok(d, hard), d)
    )[:k]
    sizes: Dict[dt.date, float] = {}
    floor_each = easy_min
    if lay is not None:
        # final5 open 1: a week that needs more easy rides than it has days leaving the runs room put the last
        # ones on a run's day (G15: 14 weeks of "easy runs stop at the easy cap"). As few of them as the week's
        # easy minutes allow at up to 90 min a ride (none in a B window, where a ride stops at 60 min) keep the
        # runs their day; the minutes are the same, split in 5-minute steps, and each longer ride keeps the floor
        # of the 45-minute rides it stands for (bp.easy_floors), so the combined load cap cuts them no more than
        # it could cut those (without the floor the cap shortened them to 45 min: fuzzed plans lost up to 7% of
        # their rides)
        taking = [d for d in ranked if lay.takes_run_day(pb.SPORT, d)]
        n = max(len(ranked) - len(taking), math.ceil(pb.floor_s(left) / easy_max - 1e-9))
        if taking and 0 < n < len(ranked):
            chosen = [d for d in ranked if d not in taking] + taking[: n - (len(ranked) - len(taking))]
            if all(bp.ctx.window_factor(d) is None for d in chosen):
                step = float(br["round_s"])
                total = pb.floor_s(left)
                base = pb.floor_s(total / n)
                extra = int(round((total - base * n) / step))
                sizes = {d: base + (step if i < extra else 0.0) for i, d in enumerate(sorted(chosen))}
                floor_each = pb.floor_s(easy_min * len(ranked) / n + step - 1e-6)
                ranked = chosen
    if sizes:
        out = [pb.make_ride(pe.session_key(day, "bike"), day, "easy", sizes[day]) for day in sorted(ranked)]
        for r in out:
            bp.easy_floors[r.key] = min(pb.ride_seconds(r), floor_each)
        return out
    per = pb.floor_s(left / len(ranked))
    if per > easy_max:
        per = easy_max
        bp.ctx.warnings.append(
            {
                "id": "volume_capped",
                "dates": [w.start.isoformat()],
                "detail": "easy rides stop at 90 min, so the week ends below its target",
            }
        )
    if per < easy_min:
        return []
    return [
        pb.make_ride(pe.session_key(day, "bike"), day, "easy", b_easy_capped(bp, day, per)) for day in sorted(ranked)
    ]


def week0(bp: BikePlan) -> Optional[pe.Week]:
    """The rest of this week: easy rides of the start's daily share (45-90 min), none under 45 min."""
    today = bp.today
    if today.weekday() == 6 or pe.week1_start(today) == today:
        return None
    w = pe.Week(0, pe.monday(today), "base", "week0")
    days = [d for d in w.days() if bp.rideable(d)]
    per = pb.floor_s(min(bp.v0 / max(1, len(ride_days(bp.inputs))), float(pb.RULES["easy_max_s"])))
    if days and per >= float(pb.RULES["easy_min_s"]):
        w.sessions = [pb.make_ride(pe.session_key(d, "bike"), d, "easy", b_easy_capped(bp, d, per)) for d in days]
    sw(w).target = planned_s(w)
    return w


# --- B races (v4, step E) ------------------------------------------------------------------------------------------
# plan_bike holds the rules (b_long_limit_s, b_window_problems); these apply them to a BikePlan.


def b_long_capped(bp: BikePlan, day: dt.date, long_s: float) -> float:
    """Rule 7 for the long ride on `day` (warning b_race_capped when it binds): 0 when it is too soon after a
    B race (the day gets an easy ride), else at most the limit around a B race."""
    if not bp.ctx.windows:
        return long_s
    weeks = bp.ctx.all_weeks
    limit, soon = pb.b_long_limit_s(bp.ctx, day, weeks, pb.b_ref_s(weeks, day, bp.inputs.race_date, bp.longest))
    br = bp.ctx.rules["b_race"]
    if soon is not None:
        bp.ctx.warnings.append(
            {
                "id": "b_race_capped",
                "dates": [day.isoformat()],
                "detail": f"no long ride: under {br['long_after_min_days'][soon.kind]} days after the "
                f"{pe.B_KIND_TEXT.get(soon.kind, soon.kind)} B race on "
                f"{soon.date.isoformat()}",
            }
        )
        return 0.0
    if limit is not None and long_s > limit + EPS_S:
        why = pb.b_long_reason_s(bp.ctx, day, weeks) or "around a B race"
        if pb.floor_s(limit) < float(pb.RULES["easy_min_s"]) - EPS_S:
            # under one easy ride the day has no long ride (fill_week places none), as rule 7's run text says;
            # "held at 30 min" stood beside the day's 45-minute easy ride (fuzz of the warning-number checker)
            bp.ctx.warnings.append(
                {
                    "id": "b_race_capped",
                    "dates": [day.isoformat()],
                    "detail": f"no long ride: {why}, it would be under "
                    f"{pb.minutes(float(pb.RULES['easy_min_s']))} min; the minutes it loses "
                    f"are not made up",
                }
            )
            return pb.floor_s(limit)
        bp.ctx.warnings.append(
            {
                "id": "b_race_capped",
                "dates": [day.isoformat()],
                "detail": f"the long ride is held at {pb.minutes(pb.floor_s(limit))} min, {why}; "
                f"the minutes taken off are not made up",
            }
        )
        return pb.floor_s(limit)
    return long_s


def b_easy_capped(bp: BikePlan, day: dt.date, secs: float) -> float:
    """An easy ride inside a B window: at most b_window_easy_max_s (not made up)."""
    cap = float(pb.RULES["b_window_easy_max_s"])
    if bp.ctx.window_factor(day) is None or secs <= cap:
        return secs
    race = next((bw.race for bw in bp.ctx.windows if bw.factor(day, bp.ctx.rules) is not None), None)
    what = (
        f"the {pe.B_KIND_TEXT.get(race.kind, race.kind)} B race on {race.date.isoformat()}"
        if race is not None
        else "a B race"
    )
    bp.ctx.warnings.append(
        {
            "id": "b_race_capped",
            "dates": [day.isoformat()],
            "detail": f"easy rides around {what} are at most {pb.minutes(cap)} min",
        }
    )
    return cap
