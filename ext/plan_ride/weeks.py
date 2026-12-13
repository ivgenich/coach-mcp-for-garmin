"""The ride planner's weeks: the targets of every week, the kinds, the overrides and bike_weeks."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sport_overrides as pso
import plan_sports

from plan_ride.state import (
    BikePlan,
    EPS_S,
    RIDE_RULES,
    _start,
    bike_quality,
    long_ride_weekday,
    planned_s,
    ride_days,
    sw,
)
from plan_ride.targets import (
    base_floor,
    count_given,
    history_floor,
    late_long_limit,
    long_cap,
    step_counts,
    week_quality_s,
)
from plan_ride.fill_easy import week0
from plan_ride.fill import fill_week
from plan_ride.cap import enforce_acwr
from plan_ride.checks import bike_invariants


def assign_targets_for(bp: BikePlan, weeks: List[pe.Week], hard: Set[dt.date]) -> None:
    """Each week's ride time and long-ride target by plan_engine's one generic chain (pe.assign_targets_for:
    growth, deload, taper and race-week factors), the ride's own rounding and late-long limit, then fill_week;
    the step and the peak long ride follow the long rides as placed."""
    br = pb.RULES
    last_long = max(bp.longest, float(br["long_start_s"])) if bp.longest < float(br["easy_min_s"]) else bp.longest

    def capped(w: pe.Week) -> None:
        if bp.ceiling_note is not None:
            bp.ctx.warnings.append(
                {
                    "id": "peak_capped",
                    "dates": [w.start.isoformat()],
                    "detail": (
                        f"weekly ride time held at {pb.minutes(bp.ceiling)} min: {bp.ceiling_note}"
                        + (f", never under the start {pb.minutes(bp.v0)} min" if bp.ceiling <= bp.v0 + EPS_S else "")
                        + "; deloads still apply"
                    ),
                }
            )
            return
        bp.ctx.warnings.append(
            {
                "id": "peak_capped",
                "dates": [w.start.isoformat()],
                "detail": f"weekly ride time held at {pb.minutes(bp.ceiling)} min, the larger of "
                f"{br['peak_ceiling']['of_max_week']} x the biggest week of the last "
                f"{br['history_weeks']} ({pb.minutes(bp.biggest)} min) and the start "
                f"{pb.minutes(bp.v0)} min + {pb.minutes(float(br['peak_ceiling']['over_v0_s']))} "
                f"min; deloads still apply",
            }
        )

    def late(w: pe.Week) -> Optional[float]:
        return late_long_limit(bp, w.start + dt.timedelta(days=long_ride_weekday(bp.inputs)), bp.ctx.all_weeks)

    ramp = getattr(bp.ctx.layout, "week_ceiling", None)  # 1.2.0 live test B4: a triathlon's ramp

    def place(w: pe.Week) -> Tuple[float, int, float]:
        if not w.history:
            fill_week(bp, w, hard)
            if sw(w).review_cap is not None:  # a rebuilt week keeps plan_review's cap: the weeks after grow from it
                pso.apply_review_cap(w, bp.ctx, bike_ops(bp))
                sw(w).credit = 0.0  # the cap is the week's size, not a shortfall rule 2 forgives
            enforce_acwr(bp, w)
        longs = [s for s in w.sessions if s.role == "long" and s.sport == pb.SPORT]
        placed_long = max((pb.ride_seconds(s) for s in longs), default=0.0)
        got = planned_s(w)
        n = sum(1 for s in w.sessions if s.counts and s.sport == pb.SPORT)
        if w.acwr_from[0] > got:
            got, n = w.acwr_from
        if not w.history:  # rule 2: the calendar's share and a leftover under one easy ride are no shortfall
            got += sw(w).credit
        counted = (
            w.kind == "normal"
            and bool(longs)
            and (bp.inputs.race_date - longs[0].date).days >= int(br["late_long_days"])
            and step_counts(bp, longs[0], bp.ctx.all_weeks)
        )
        if counted:
            bp.peak_long = max(bp.peak_long, placed_long)
        return got, n, placed_long if counted else 0.0

    def limit(w: pe.Week, target: float, last: float) -> float:
        q_s = week_quality_s(bp, w, target)
        out = long_cap(bp, target, last, q_s)
        why = history_floor(bp, target, q_s)[1]
        if why and w.kind == "normal" and not w.history:
            uncut = long_cap(dataclasses.replace(bp, tri_need_s=None, quality_room=False), target, last)
            if pb.floor_s(out) < pb.floor_s(uncut):
                bp.floor_cut.setdefault(w.start, set()).update(why)
        return out

    pe.assign_targets_for(
        plan_sports.spec(pb.SPORT),
        weeks,
        bp.ctx.rules,
        start=bp.v0,
        ceiling=bp.ceiling,
        longest=last_long,
        race_date=bp.inputs.race_date,
        long_day=lambda w: w.start + dt.timedelta(days=long_ride_weekday(bp.inputs)),
        long_limit=limit,
        window_factor=bp.ctx.window_factor,
        place=place,
        late_days=int(br["late_long_days"]),
        late_of_peak=float(br["late_long_of_peak"]),
        new_step=float(br["new_step_s"]) if bp.new else None,
        rounding=float(br["round_s"]),
        round_target=float,
        round_long=pb.floor_s,
        late_cap=late,
        on_capped=capped,
        floor=base_floor(bp),
        week_ceiling=(lambda w: ramp(pb.SPORT, w, bp.v0, bp.ceiling)) if ramp is not None else None,
    )


def assign_quality(bp: BikePlan, weeks: List[pe.Week]) -> None:
    """plan_engine.assign_quality with the bike's quality mix and bike_quality."""
    assign_bike_kinds(bp.inputs, weeks)


def _say_base_mix(bp: BikePlan, weeks: Sequence[pe.Week]) -> None:
    """quality_reduced, once, for the normal base weeks to come whose quality mix holds fewer rides than the
    bike_quality given. Owner's 1.2.3 rerun (C): a gran fondo and a half marathon with rides, each with
    bike_quality 2, rode one quality ride in their first base weeks (the base mix, by design) and nothing said
    so, while the weeks a layout cut were named. Said only when the ride days can hold the long ride and that many
    quality rides: with fewer (one ride day: the long ride alone) the base mix takes nothing away, and the
    variant of one quality ride fewer is the base plan again (what_if_unchanged)."""
    n = bike_quality(bp.inputs)
    if not count_given(bp) or len(ride_days(bp.inputs)) < n + 1:
        return

    def rode(w: pe.Week) -> List[str]:
        return [s.role for s in w.sessions if s.sport == pb.SPORT and s.role in pb.QUALITY_ROLES]

    # owner's 1.2.3 rerun 2: a week whose one ride was dropped too (quality_too_small says why) rides none, so the
    # base mix is not why it rides fewer: only the weeks that do ride a quality ride are named
    fewer = [
        w
        for w in weeks
        if w.kind == "normal" and w.phase == "base" and w.end > bp.today and len(w.quality) < n and rode(w)
    ]
    if not fewer:
        return
    held = max(len(rode(w)) for w in fewer)
    kinds = " or ".join(sorted({r for w in fewer for r in rode(w)}))
    nums = [str(w.number) for w in fewer]
    bp.ctx.warnings.append(
        {
            "id": "quality_reduced",
            "dates": [w.start.isoformat() for w in fewer],
            "detail": (
                f"{len(fewer)} week(s) plan fewer bike quality sessions than the {n} asked: the base mix "
                f"plans {held} quality ride{'s' if held != 1 else ''} a week{f' ({kinds})' if kinds else ''} in the first base weeks (week"
                f"{'s ' + ', '.join(nums[:-1]) + ' and ' if len(nums) > 1 else ' '}{nums[-1]})"
            ),
        }
    )


def assign_bike_kinds(inputs: pe.PlanInputs, weeks: List[pe.Week]) -> None:
    """Each week's quality rides (assign_quality's work, from the inputs alone)."""
    mix = pb.RULES["quality_mix"]
    base_n = sum(1 for w in weeks if w.phase == "base")
    seen = {"base": 0, "build": 0, "peak": 0}
    n = bike_quality(inputs)
    for w in weeks:
        q: Tuple[str, ...] = ()
        if w.phase in seen:
            entries = mix[w.phase]
            i = seen[w.phase]
            if w.phase == "base":
                q = tuple(entries[0] if i < (base_n + 1) // 2 or len(entries) < 2 else entries[1])
            else:
                q = tuple(entries[i % len(entries)])
            seen[w.phase] += 1
        elif w.kind in ("taper", "race"):
            q = tuple(mix[w.kind][0])
        if w.kind == "deload":
            q = q[:1]
        w.quality = q[: max(0, n)]


def _history(bp: BikePlan, body: Mapping[str, Any]) -> Tuple[List[pe.Week], List[pe.Session]]:
    """A stored bike plan's weeks that ended by today (kept whole, as stored, with their stored ride target and
    base) and today's week's sessions up to today (kept as stored)."""
    today = bp.today
    past: List[pe.Week] = []
    carried: List[pe.Session] = []
    basis = body.get("basis")
    basis_weeks = basis.get("weeks") if isinstance(basis, Mapping) else None
    for raw in body.get("weeks") or []:
        w = pe.history_week(raw, None)
        if w is None:
            continue
        sports = raw.get("sports") if isinstance(raw, Mapping) else None
        mine = sports.get(pb.SPORT) if isinstance(sports, Mapping) else None
        if isinstance(mine, Mapping):
            sw(w).target = float(pe._number(mine.get("target_min")) or 0.0) * 60.0
        own = basis_weeks.get(w.start.isoformat()) if isinstance(basis_weeks, Mapping) else None
        if isinstance(own, Mapping):
            sw(w).base = float(pe._number(own.get("base_s")) or 0.0)
        if w.end <= today:
            past.append(w)
        else:
            carried += [s for s in w.sessions if s.date <= today]
    return sorted(past, key=lambda w: w.start), sorted(carried, key=lambda s: (s.date, s.key))


def _say_floor_cut(bp: BikePlan) -> None:
    """long_ride_shortened: the normal weeks whose long ride history_floor held under the longest recent ride, and
    why (1.2.0 live test B2: a long ride shortened from the rider's history is said, not silent)."""
    placed = {w.start: w for w in bp.ctx.all_weeks}
    days = sorted(
        d
        for d in bp.floor_cut
        if d in placed
        and any(
            s.role == "long" and s.sport == pb.SPORT and pb.ride_seconds(s) < bp.longest - EPS_S
            for s in placed[d].sessions
        )
    )
    if not days:
        return
    why = set().union(*(bp.floor_cut[d] for d in days))
    parts = []
    if "event" in why and bp.event_s and bp.tri_need_s:
        # owner's second live test N9: "the long ride needs at most 2 x that (89 min)" beside long rides of 100 min
        # (G13) read as a cap the plan broke. The bound limits the floor (history_floor), not the long ride, which
        # still grows from its share of the week: said so, with the long rides of those weeks
        longs = [
            pb.ride_seconds(s) for d in days for s in placed[d].sessions if s.role == "long" and s.sport == pb.SPORT
        ]
        lo, hi = pb.minutes(min(longs)), pb.minutes(max(longs))
        need = pb.minutes(bp.tri_need_s)
        grows = (
            f"; the long ride then takes its share of the week ({lo} min)"
            if lo == hi
            else f"; the long ride then takes its share of the week ({lo}-{hi} min)"
        )
        parts.append(
            f"the {round(float(bp.inputs.distance_m or 0.0) / 1000.0, 1):g} km bike leg takes about "
            f"{pb.minutes(float(bp.event_s))} min, so the long ride's floor is at most "
            f"{float(RIDE_RULES['tri_long_ride_of_leg']):g} x that ({need} min), not your longest ride"
            + (grows if hi > need else "")
        )
    if "quality" in why:
        parts.append("the week's quality ride keeps the rest of its ride time")
    if "easy" in why:
        parts.append(
            f"it gives way so one {pb.minutes(float(pb.RULES['easy_min_s']))}-minute easy ride fits beside it "
            f"(the week's ride time past the long ride was under one easy ride)"
        )
    bp.ctx.warnings.append(
        {
            "id": "long_ride_shortened",
            "dates": [d.isoformat() for d in days],
            "detail": (
                f"{len(days)} week(s) plan the long ride under your longest ride of the last "
                f"{pb.RULES['history_weeks']} weeks ({pb.minutes(bp.longest)} min): " + "; ".join(parts)
            ),
        }
    )


def bike_weeks(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any] = pe.RULES,
    *,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
    layout: Optional[Any] = None,
) -> Tuple[BikePlan, List[pe.Week]]:
    """The bike planner (the BikePlan and every week of the plan, placed and capped): a bike plan's weeks, or
    the rides of a multisport plan (layout: plan_multi's week layout; its ceiling cap and the combined load cap
    then apply instead of the bike's own)."""
    anchored_history = (
        history is not None and born is not None and pe.week1_start(min(born, snap.today)) <= pe.monday(snap.today)
    )
    basis = history.get("basis") if anchored_history and isinstance(history, Mapping) else None
    bp = _start(snap, inputs, rules, basis if isinstance(basis, Mapping) else None)
    ctx = bp.ctx
    today = snap.today
    if layout is not None:
        ctx.layout = layout
        cap = layout.ceiling_cap(pb.SPORT)
        if cap is not None:
            if float(cap) < bp.ceiling:
                bp.ceiling_note = layout.ceiling_notes.get(pb.SPORT)
            bp.ceiling = max(bp.v0, min(bp.ceiling, float(cap)))
        long_cap_s = layout.long_cap(pb.SPORT)
        if long_cap_s is not None:
            bp.cap = (
                min(float(long_cap_s), float(inputs.max_long_ride_min) * 60.0)
                if inputs.max_long_ride_min is not None
                else float(long_cap_s)
            )
        bp.quality_room = True  # 1.2.0 live test (B2): history_floor leaves the week's quality ride its room
        if getattr(layout, "preset", None) is not None and bp.event_s:
            bp.tri_need_s = float(RIDE_RULES["tri_long_ride_of_leg"]) * float(bp.event_s)
    first = pe.week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= pe.monday(today)
    ctx.born = min(born, today) if born is not None else today
    # a rebuild keeps the stored plan's B races up to today (plan_preview takes only later ones), as a run plan's
    weeks, windows, warns = pe.skeleton(
        pe.with_history_b_races(inputs, history, today), today, rules, first=first if anchored else None
    )
    ctx.windows = windows  # v4 (step E): the B races the rides are planned around
    ctx.warnings.extend(warns)
    assign_quality(bp, weeks)
    past: List[pe.Week] = []
    carried: List[pe.Session] = []
    if history is not None and anchored:
        past, carried = _history(bp, history)
        ctx.rebuilt = True
    if anchored:
        weeks = [w for w in weeks if w.end > today]
        ctx.opens_after = (
            today if history is not None else max(min(born or today, today), pe.monday(today) - dt.timedelta(days=1))
        )
    past = [w for w in past if not weeks or w.start < weeks[0].start]
    w0 = None if anchored else week0(bp)
    if carried:
        holder = next((w for w in weeks if w.start <= today <= w.end), None)
        if holder is None:
            if w0 is None or w0.start != pe.monday(today):
                w0 = pe.Week(0, pe.monday(today), "base", "week0")
            w0.sessions = sorted(carried + [s for s in w0.sessions if s.date > today], key=lambda s: (s.date, s.key))
            sw(w0).target = planned_s(w0)
        else:
            holder.sessions = list(carried)
    all_weeks = sorted(past + ([w0] if w0 is not None else []) + weeks, key=lambda w: w.start)
    ctx.all_weeks = all_weeks
    if history is not None and anchored:  # plan_review's accepted ride caps (assign_targets_for cuts to them)
        caps = pso.review_caps(history, pb.SPORT)
        for w in all_weeks:
            if w.start in caps:
                sw(w).review_cap, sw(w).review_from = caps[w.start]
    hard: Set[dt.date] = {s.date for w in past for s in w.sessions if s.hard_or_long}
    hard |= {s.date for s in carried if s.hard_or_long}
    ctx.load = pe.load_model(snap, ctx, pb.SPORT)
    if layout is not None:
        ctx.load.enforced = False
    if ctx.load.lpm and pb.SPORT not in ctx.load.lpm and "all" in ctx.load.lpm:
        ctx.warnings.append(
            {
                "id": "load_rate_fallback",
                "dates": [],
                "detail": "no recorded ride with a Garmin training load: planned rides count at the "
                "all-sport load per minute",
            }
        )
    if w0 is not None:
        enforce_acwr(bp, w0)
    # a rebuild: the stored weeks that ended by today go first in the chain (place() only counts them; a stored
    # base holds), so the weeks after grow from them as stored, not again from the start
    assign_targets_for(bp, [w for w in past if w.kind != "week0"] + weeks, hard)
    _say_base_mix(bp, weeks)
    _say_floor_cut(bp)
    bp.built = True
    for w in all_weeks:
        enforce_acwr(bp, w)
    return bp, all_weeks


# --- overrides (v4, step E: plan_sport_overrides) ------------------------------------------------------------------


def bike_invariants_built(bp: BikePlan, weeks: List[pe.Week]) -> List[Dict[str, Any]]:
    """bike_invariants with the rules that compare weeks counted on the plan as built (a reduce-only override's
    rides as they were, plan_sport_overrides.merged)."""
    return pso.merged(weeks, bp.ctx, lambda ws: bike_invariants(bp, ws))


def bike_ops(bp: BikePlan) -> pso.SportOps:
    """What plan_sport_overrides needs to edit a bike plan: sizes in minutes, the rides rebuilt at a length."""
    br = pb.RULES

    def size(s: pe.Session) -> float:
        return pb.ride_seconds(s) / 60.0

    def resize(s: pe.Session, mins: float) -> Optional[pe.Session]:
        secs = pb.floor_s(mins * 60.0 + 1e-6)
        if s.role not in ("easy", "long") or secs < float(br["easy_min_s"]):
            return None
        return pb.make_ride(s.key, s.date, s.role, secs)

    def easy(s: pe.Session) -> Optional[pe.Session]:
        secs = min(pb.floor_s(pb.ride_seconds(s)), float(br["easy_max_s"]))
        return pb.make_ride(s.key, s.date, "easy", secs) if secs >= float(br["easy_min_s"]) else None

    def day_ok(s: pe.Session, day: dt.date, w: pe.Week, ignore: Sequence[pe.Session]) -> Optional[pso.Refusal]:
        if not w.start <= day <= w.end:
            return ("move_within_week", day.isoformat(), f"{w.start.isoformat()}..{w.end.isoformat()}")
        if day <= bp.today:
            return ("past_day", day.isoformat(), bp.today.isoformat())
        i = bp.inputs
        # live test B10: the ride's own day rules only; the other sports' sessions that day (a plan of several
        # sports) are the plan-wide rules', which name them (one_hard_per_day, max_sessions_per_day)
        if (
            day.weekday() not in ride_days(i)
            or day in i.blocked_dates
            or bp.ctx.b_race_on(day) is not None
            or any(f.sport == pb.SPORT and not f.own for f in bp.ctx.fixed.get(day, ()))
            or not (bp.ctx.opens_after or bp.today) < day < i.race_date
        ):
            return (
                "not_a_ride_day",
                day.isoformat(),
                "a ride day that is not a rest day, a blocked date, a race day or a day with a fixed ride",
            )
        if any(
            x is not s and all(x is not y for y in ignore) and x.date == day and pso.mine(x, ops) for x in w.sessions
        ):
            return (
                "one_session_per_sport_per_day",
                day.isoformat(),
                "one ride a day (swap {date, date_b} exchanges two days' rides)",
            )
        return None

    def reenforce(weeks: List[pe.Week]) -> None:
        for w in weeks:
            enforce_acwr(bp, w)

    ops = pso.SportOps(
        pb.SPORT,
        "minutes",
        size,
        resize,
        easy,
        float(br["easy_min_s"]) / 60.0,
        day_ok,
        lambda ws: bike_invariants(bp, ws),
        pb.QUALITY_ROLES,
        reenforce=reenforce,
        easy_share_min=float(br["easy_share_min"]),
    )
    return ops
