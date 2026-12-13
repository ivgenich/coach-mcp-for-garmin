"""The swim planner's week notes: the last long swim, the shares of the week, short weeks and week 0."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_engine as pe

from plan_swim.rules import EPS, QUALITY_SWIMS, SPEC, SPORT, swim_rules
from plan_swim.sessions import build_session
from plan_swim.place import _fixed_swim, long_cap_m, swimmable, week_cap_m


def last_long_m(w: pe.Week, ctx: pe.Context) -> Optional[float]:
    """Rule 1 of the swims in a week with no long swim of its own: the long swim its swims stop at, the last long
    swim before it (the latest earlier week of ctx.all_weeks, placed already) scaled by this week's share of
    that week's target (never above 1), or None when no earlier week has a long swim (a sprint's weeks, a plan
    whose first weeks are too small for one). Verifier of final6 (F1): such a week kept its swims' uncapped
    sizes, so a deload swam more than the build weeks around it, its swims longer than their long swims (a fictional
    swimmer: 3 x 1800 m beside build weeks of 3 x 1600 m)."""
    target = float(w.volumes[SPORT].target)
    for x in reversed(ctx.all_weeks):
        if x.start >= w.start:
            continue
        longs = [float(s.distance) for s in x.sessions if s.sport == SPORT and s.role == "long" and s.counts]
        if longs:
            own = x.volumes.get(SPORT)
            ref = float(own.target) if own is not None else 0.0
            return max(longs) * (min(1.0, target / ref) if ref > 0.0 else 1.0)
    return None


def window_shares(plan: Mapping[dt.date, str], ctx: pe.Context) -> Dict[dt.date, float]:
    """Each of the week's swims other than the long one (fill_week's `plan`): its share of a full day's swim. Rule
    7 per day, as the run's easy days: an easy swim on a B window day takes the day's factor (mini-taper 0.6,
    recovery 0.5), relative to the week's largest (so with every swim on a window day of one factor, each takes
    a full day's); every other swim 1 (the quality swims never go on a window day). Owner's second live test F5:
    the metres were split evenly, so the day before a B race got the week's largest easy swim, the long swim three
    days before the race)."""
    weight = {d: (ctx.window_factor(d) or 1.0) if r == "easy" else 1.0 for d, r in plan.items() if r != "long"}
    top = max(weight.values(), default=1.0)
    return {d: f / top for d, f in weight.items()}


def _window_sizes(weight: Mapping[dt.date, float], others: float, session_min: float) -> Dict[dt.date, float]:
    """The metres of each swim of `weight` (window_shares), `others` in all, by their shares, but never under the
    shortest swim (session_min: such a window day takes it, the others share the rest by their shares; fill_week
    plans no more swims than others holds at session_min each). Without window days the split is even."""
    fixed: Dict[dt.date, float] = {}
    while True:
        free = [d for d in weight if d not in fixed]
        left = others - math.fsum(fixed.values())
        total = math.fsum(weight[d] for d in free)
        out = {d: left * weight[d] / total for d in free} if total > 0 else {}
        low = [d for d in free if out[d] < session_min - EPS and weight[d] < 1.0]
        if not low:
            return {**out, **fixed}
        for d in low:
            fixed[d] = min(session_min, left / len(free))


def blocked_share(target: float, long_m: float, n_nominal: int, n_open: int) -> float:
    """The metres of a week's swim target its blocked swim days take: n_nominal swim days, n_open of them not
    blocked, each an even share. 1.2.3 app test: a long swim (long_m) on an open day that holds more than an even
    share leaves the other days less, so a blocked day's share is then of what the other swims hold (the target
    less the long swim, over the other days), as a blocked run day's share is of the easy km (plan_engine): a
    third of a 70.3 week's 4500 m took more than the other swims had beside a 2000 m long swim, and the week kept
    its long swim alone. A long swim under an even share keeps the even share (never a larger one)."""
    if not n_nominal or n_open >= n_nominal:
        return 0.0
    each = target / n_nominal
    if long_m > 0 and n_nominal > 1:
        each = min(each, max(0.0, target - long_m) / (n_nominal - 1))
    return each * (n_nominal - n_open)


def _check_short_week(
    w: pe.Week,
    ctx: pe.Context,
    blocked: Tuple[float, Sequence[dt.date]],
    slack: float,
    others: float,
    counts: Tuple[int, int],
    got: float,
    cal_credit: float,
) -> None:
    """fill_week's last check: a normal week that swims under its target beyond the rounding says why
    (_say_short_week). 1.2.3: so does a deload that swims nothing (a blocked date's share left the deload's
    smaller target under the shortest swim, or the weeks before it swam nothing: the week had no swim and no
    warning named it). counts: the week's swim days that are not blocked and the swims laid on them; got: the
    metres counted as placed, the blocked days' share and the calendar's (cal_credit) included; blocked: that
    share (blocked_share) and the blocked days that held a swim day of the week (not a rest day)."""
    lost = blocked[0]
    target = float(w.volumes[SPORT].target)
    n_got = sum(1 for s in w.sessions if s.counts and s.sport == SPORT)
    if w.kind == "normal" and got - lost < target - 100.0 * max(1, n_got):
        _say_short_week(w, ctx, blocked, slack, counts[0], counts[1], got - lost - cal_credit)
    elif w.kind == "deload" and n_got == 0 and not w.sessions and cal_credit <= EPS:
        _say_short_week(w, ctx, blocked, slack or max(0.0, others), counts[0], counts[1], 0.0)


def _say_short_week(
    w: pe.Week,
    ctx: pe.Context,
    blocked: Tuple[float, Sequence[dt.date]],
    slack: float,
    n_days: int,
    n_swims: int,
    swum: float,
) -> None:
    """volume_capped for a normal week that swims under its target with no other warning that says why (none of
    pe.HOLD_WARNINGS dated in the week). The Hypothesis properties found two (1.2.0 release review checks): a
    blocked swim day whose share left the week's other day under the shortest swim (a week of no swims), and a
    week whose one open swim day held the long swim, the rest of the target with no day. growth_cap then failed
    with no warning that said why, and the plan had no commit token."""
    days = {d.isoformat() for d in w.days()}
    if any(str(x.get("id")) in pe.HOLD_WARNINGS and days & set(x.get("dates") or []) for x in ctx.warnings):
        return
    sr = swim_rules(ctx.rules)
    target = float((w.volumes.get(SPORT) or pe.SportWeek()).target)
    why: List[str] = []
    lost = blocked[0]
    if lost > EPS:  # 1.2.3 app test: the blocked swim days, not a blocked rest day beside them
        named = sorted(d.isoformat() for d in blocked[1])
        why.append(f"the blocked date(s) {', '.join(named)} take their share ({int(round(lost))} m)")
    if slack > EPS:
        why.append(f"the {int(round(slack))} m left is under the shortest swim ({int(float(sr['session_min_m']))} m)")
    if n_days == 0 and ctx.opens_after is not None and w.start <= ctx.opens_after <= w.end:
        # verifier of final7 (V2-F1): a rebuild's current week whose swim days are all up to today
        why.append("no swim this week after today: the week's swim days are up to today")
    elif n_days == 0 and lost > EPS:
        # 1.2.3 review: with every swim day blocked this said "the week's 0 open swim day(s) each hold a swim"
        why.append("every swim day of the week is blocked")
    elif n_days and n_swims >= n_days and not slack > EPS:
        why.append(f"the week's {n_days} open swim day(s) each hold a swim already (one swim a day)")
    if target <= EPS:  # a deload of weeks that swam nothing
        ctx.warnings.append(
            {
                "id": "volume_capped",
                "dates": [w.start.isoformat()],
                "detail": (
                    f"week {w.number}: no swim this week: a deload swims a share of the normal weeks before it, and they "
                    f"planned no swim"
                ),
            }
        )
        return
    if not why:
        why.append("its swims are at their sizes")
    ctx.warnings.append(
        {
            "id": "volume_capped",
            "dates": [w.start.isoformat()],
            "detail": (
                f"week {w.number}: swims {int(round(swum))} of {int(round(target))} m: "
                + "; ".join(why)
                + ", so the week ends below its target"
            ),
        }
    )


def _say_days_taken(w: pe.Week, ctx: pe.Context, nominal: Sequence[dt.date]) -> None:
    """volume_capped for a normal week of a plan of several sports that ends short of its swim target because
    the week's other sessions take some of its swim days (release review F4: a 7000 m/week swimmer with two swim
    days placed one 1600 m long swim a week, the other swim day holding an easy run and the long ride; the
    growth_cap check then failed with no warning that said why, and the plan had no commit token)."""
    i = ctx.inputs
    swim_days = [
        d
        for d in w.days()
        if d.weekday() in i.swim_days
        and d.weekday() not in i.rest_days
        and not _fixed_swim(ctx, d)
        and d not in i.blocked_dates
        and ctx.b_race_on(d) is None
        and (ctx.opens_after or ctx.snapshot.today) < d < i.race_date
    ]
    if len(nominal) >= len(swim_days):
        return
    taken = [d.isoformat() for d in swim_days if d not in nominal]
    ctx.warnings.append(
        {
            "id": "volume_capped",
            "dates": [w.start.isoformat()],
            "detail": (
                f"week {w.number}: swims on {len(nominal)} of the week's {len(swim_days)} swim days: the week's other "
                f"sessions take {', '.join(taken)} (at most two sessions a day, one of each sport), so the week ends below "
                f"its target; another swim day leaves room"
            ),
        }
    )


def calendar_share(w: pe.Week, ctx: pe.Context) -> float:
    """The share of week w's swim days the calendar takes beyond its blocked dates (1.2.0 app test, rule 2): a
    swim day of the plan (not a rest day, before the race, not a B race day) that holds a fixed swim of the
    calendar or two fixed sessions. What the week loses to them is no shortfall, as a run week's calendar items
    are not (plan_engine.calendar_week); a blocked date's share is fill_week's `lost`."""
    i = ctx.inputs
    bound = ctx.opens_after or ctx.snapshot.today
    nominal = [
        d
        for d in w.days()
        if d.weekday() in i.swim_days
        and d.weekday() not in i.rest_days
        and bound < d < i.race_date
        and ctx.b_race_on(d) is None
    ]
    # C1: a fixed swim's day no longer: its metres count toward the week (pe.calendar_credit, cal_credit)
    lost = [
        d
        for d in nominal
        if d not in i.blocked_dates
        and not any(f.sport == SPORT and not f.own for f in ctx.fixed.get(d, ()))
        and sum(1 for f in ctx.fixed.get(d, ()) if not f.own) >= 2
    ]
    return len(lost) / len(nominal) if nominal else 0.0


def _keep_easy_share(
    w: pe.Week, ctx: pe.Context, hard: Set[dt.date], each: float, carried: Sequence[pe.Session]
) -> None:
    """Rule 4 in a week too small for its quality swims' work (a blocked or taken day leaves a quality swim
    nearly alone, so its threshold or interval metres pass 1 - easy_share_min of the week): the week's own
    quality swims become technique swims (else easy) at their size, the last first, until the share holds
    (warning swim_quality_downgraded). The carried swims (stored, today and earlier) never change."""
    sr = swim_rules(ctx.rules)
    while not _hard_share_ok(w.sessions, ctx.rules):
        own = [
            s for s in w.sessions if s.sport == SPORT and s.role in QUALITY_SWIMS and all(s is not c for c in carried)
        ]
        if not own:
            return
        s = own[-1]
        new = build_session(s.date, "technique", each, ctx, key=s.key) or build_session(
            s.date, "easy", each, ctx, key=s.key
        )
        w.sessions = [x for x in w.sessions if x is not s] + ([new] if new is not None else [])
        hard.discard(s.date)
        ctx.warnings.append(
            {
                "id": "swim_quality_downgraded",
                "dates": [s.date.isoformat()],
                "detail": (
                    f"week {w.number}: its {s.role} work would be over {int(round(100 * (1 - float(sr['easy_share_min']))))}% "
                    f"of the week's metres (a blocked or taken swim day): "
                    + (f"{pe.a_an(new.role)} swim instead" if new is not None else "no swim")
                ),
            }
        )


def week0(ctx: pe.Context, v0: float) -> Optional[pe.Week]:
    """The rest of this week (no week 0 on a Sunday or when week 1 starts today): easy swims on its open swim days,
    each the start volume's share of one swim day (at least session_min_m), and never longer than a week's long
    swim (long_share of the start volume, at least session_min_m), as the run's week 0 keeps its easy runs under
    easy_max: with one open swim day the whole week's metres went into one easy swim the day after today, and
    its load broke the cap (rule 12) where no cut could reach it. Rule 1 of the swims too, in a plan with long
    swims: none longer than week_cap_m of the plan's first long swim may be (long_share of the start volume, at
    most long_cap_m; verifier of final6 F1: week 0 swam 2 x 2300 m before week 1's 1600 m long swim)."""
    today = ctx.snapshot.today
    if today.weekday() == 6 or pe.week1_start(today) == today:
        return None
    w = pe.Week(0, pe.monday(today), "base", "week0")
    w.volumes[SPORT] = pe.SportWeek(unit=SPEC.unit)
    days = [d for d in w.days() if swimmable(ctx, d)]
    sr = swim_rules(ctx.rules)
    per = v0 / max(1, len(set(ctx.inputs.swim_days) - set(ctx.inputs.rest_days)))
    per = min(per, max(float(sr["long_share"]) * v0, float(sr["session_min_m"])))
    if long_cap_m(ctx) >= float(sr["long_min_m"]):  # rule 1: none longer than the plan's first long swim may be
        per = min(per, week_cap_m(ctx, min(float(sr["long_share"]) * v0, long_cap_m(ctx))))
    if days and per >= float(sr["session_min_m"]):
        w.sessions = [s for s in (build_session(d, "easy", per, ctx) for d in days) if s is not None]
    w.volumes[SPORT].target = math.fsum(float(s.distance) for s in w.sessions)
    return w


def _hard_share_ok(sessions: Sequence[pe.Session], rules: Mapping[str, Any]) -> bool:
    hard, total = week_hard_m(sessions)
    return not pe.easy_share_over(hard, total, float(swim_rules(rules)["easy_share_min"]))


def week_hard_m(sessions: Sequence[pe.Session]) -> Tuple[float, float]:
    """(metres of threshold and intervals work, all metres) of a week's swims."""
    hard = total = 0.0
    for s in sessions:
        if not s.counts or s.sport != SPORT:
            continue
        total += float(s.distance)
        for st, times in _leaves(s.steps):
            if st.kind == "interval" and st.band in QUALITY_SWIMS and st.end == "distance":
                hard += st.value * times
    return hard, total


def _leaves(steps: Sequence[pe.Step], times: int = 1) -> List[Tuple[pe.Step, int]]:
    out: List[Tuple[pe.Step, int]] = []
    for st in steps:
        if st.kind == "repeat":
            out += _leaves(st.children, times * st.times)
        else:
            out.append((st, times))
    return out
