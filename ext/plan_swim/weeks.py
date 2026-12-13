"""The swim planner's weeks: the start, the setup, the overrides and swim_weeks."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_engine as pe
import plan_sport_overrides as pso

from plan_swim.rules import EPS, QUALITY_SWIMS, SPEC, SPORT, swim_rules
from plan_swim.pool import SwimSetup, common_pool, estimate_threshold, mean_speed, pace_text, swim_history
from plan_swim.sessions import build_session
from plan_swim.place import (
    corrected_goal_s,
    fixed_hard_swim,
    goal_limit,
    long_limit,
    planned_long_day,
    quality_kinds,
    swim_day_refusal,
)
from plan_swim.week_notes import week0
from plan_swim.fill import fill_week
from plan_swim.cap import enforce, load_model
from plan_swim.checks import invariant_problems, stored_swim


# --- the plan ---------------------------------------------------------------------------------------------------


@dataclasses.dataclass
class _Start:
    v0: float  # the volume the weeks grow from (start_v0_m for a new swimmer)
    v0_raw: float  # the recorded start (mean of the last weeks)
    longest: float
    biggest: float
    ceiling: float
    new: bool


def _start(
    inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any], basis: Optional[Mapping[str, Any]]
) -> _Start:
    sr = swim_rules(rules)
    week_m, longest, _n = swim_history(snap, rules)
    recent = week_m[-int(sr["v0_weeks"]) :]
    v0_raw = math.fsum(recent) / len(recent) if recent else 0.0
    biggest = max(week_m, default=0.0)
    if isinstance(basis, Mapping) and basis.get("sport") == SPORT and pe._number(basis.get("v0_m")) is not None:
        # fuzz cluster R2: a stored 0.0 (no swims recorded) is a start, not a missing one (`or` made it v0_m, the
        # new-sport start, and the rebuild lost sport_new and grew 10% a week instead of the new-sport step)
        raw = pe._number(basis.get("v0_raw_m"))
        v0_raw = float(basis["v0_m"]) if raw is None else raw
        longest = float(pe._number(basis.get("longest_m")) or 0.0)
        biggest = float(pe._number(basis.get("biggest_m")) or 0.0)
    new = v0_raw < float(sr["min_v0_m"])
    v0 = float(sr["start_v0_m"]) if new else v0_raw
    pc = sr["peak_ceiling"]
    ceiling = max(float(pc["of_max_week"]) * biggest, v0 + float(pc["over_v0_m"]))
    ceiling = max(v0, min(ceiling, ceiling_cap_m(inputs, rules)))
    if isinstance(basis, Mapping) and basis.get("sport") == SPORT and pe._number(basis.get("ceiling_m")):
        ceiling = float(basis["ceiling_m"])
    return _Start(v0, v0_raw, longest, biggest, float(pe._floor_m(ceiling)), new)


def ceiling_cap_m(inputs: pe.PlanInputs, rules: Mapping[str, Any]) -> float:
    """The most swimming a week whatever the history: peak_ceiling of_race x the race (a supporting swim: the
    1500 m it is sized for, so 6000 m); a fitness plan (1.2.2, owner's decision 5), which has no race: its own
    weekly limit (plan_fitness FITNESS_RULES swim_week_max_m, handed over in rules "fitness")."""
    fit = rules.get("fitness")
    if isinstance(fit, Mapping) and fit.get("swim_week_max_m"):
        return float(fit["swim_week_max_m"])
    return float(swim_rules(rules)["peak_ceiling"]["of_race"]) * float(inputs.race_m)


def setup_of(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any],
    warnings: List[Dict[str, Any]],
    missing: List[str],
    assumptions: List[Dict[str, Any]],
) -> SwimSetup:
    pool = inputs.pool_length_m or common_pool(snap.swims, rules) or 25.0
    if inputs.pool_length_m is None:
        assumptions.append(
            {
                "id": "pool_length",
                "detail": (
                    f"training pool {pool:g} m, the most common pool of the recent swims"
                    if common_pool(snap.swims, rules)
                    else "training pool 25 m (no pool length in the recent swims)"
                ),
            }
        )
    threshold: Optional[float] = None
    source: Optional[str] = None
    if inputs.swim_threshold_s is not None:
        threshold, source = 100.0 / float(inputs.swim_threshold_s), "input"
    else:
        pace, used = estimate_threshold(snap.swims, snap.today, rules)
        if pace is not None:
            threshold, source = 100.0 / pace, "estimate"
            e = swim_rules(rules)["estimate"]
            assumptions.append(
                {
                    "id": "swim_threshold_estimated",
                    "detail": (
                        f"threshold pace {pace_text(threshold)}/100 m estimated from {used} pool swims of "
                        f"{int(e['min_m'])} m or more in the last {e['weeks']} weeks (the median of the {e['fastest']} "
                        f"fastest paces x {e['factor']}); give swim_threshold to override it"
                    ),
                }
            )
        else:
            missing.append("swim_threshold")
    mean = mean_speed(snap)
    if threshold is None and mean is None:  # 1.2.0 app test: a fallback speed is named in the assumptions
        assumptions.append(
            {
                "id": "swim_speed_assumed",
                "detail": (
                    f"swim minutes (and their load) at {pace_text(float(swim_rules(rules)['fallback_speed_mps']))}/100 m, an "
                    f"assumed pace: no swim threshold and no recorded swim with a time; give swim_threshold to set it"
                ),
            }
        )
    goal = float(inputs.race_m) / inputs.goal_time_s if inputs.goal_time_s else None
    corrected = corrected_goal_s(inputs, threshold, rules)
    if goal is not None and corrected is not None:
        # owner's second live test F7: a goal the threshold check rejects raced its race step at that goal (a
        # fictional 1500 m in 0:24:00 on a 2:00/100 m threshold at 1:36/100 m, 25% over the threshold); it now
        # races at the corrected goal feasibility answers, as a run goal out of reach does (live test A6)
        warnings.append(
            {
                "id": "goal_beyond_feasible",
                "dates": [],
                "detail": (
                    f"goal pace {pace_text(goal)}/100 m is out of reach (faster than the goal check accepts, "
                    f"{goal_limit(float(inputs.race_m), rules):g} x the threshold speed): the race step uses the corrected "
                    f"goal {pe.hms(corrected)} ({pace_text(float(inputs.race_m) / corrected)}/100 m)"
                ),
            }
        )
        goal = float(inputs.race_m) / corrected
    return SwimSetup(float(pool), threshold, source, mean, goal)


def _history_weeks(
    history: Optional[Mapping[str, Any]], today: dt.date
) -> Tuple[Dict[dt.date, pe.Week], List[pe.Session], Optional[Mapping[str, Any]]]:
    """A rebuilt plan's stored weeks that ended by today (start -> history Week), its sessions of today's week up to
    today, and its stored basis."""
    if not isinstance(history, Mapping):
        return {}, [], None
    basis = history.get("basis")
    basis_weeks = basis.get("weeks") if isinstance(basis, Mapping) else None
    past: Dict[dt.date, pe.Week] = {}
    carried: List[pe.Session] = []
    for raw in history.get("weeks") or []:
        w = pe.history_week(raw, None)
        if w is None:
            continue
        w.sessions = [stored_swim(x) for x in w.sessions]
        own = basis_weeks.get(w.start.isoformat()) if isinstance(basis_weeks, Mapping) else None
        sw = pe.SportWeek(unit=SPEC.unit)
        sports = raw.get("sports") if isinstance(raw, Mapping) else None
        mine = sports.get(SPORT) if isinstance(sports, Mapping) else None
        if isinstance(mine, Mapping):
            sw.target = float(pe._number(mine.get("target")) or 0.0)
        if isinstance(own, Mapping):
            sw.base = float(pe._number(own.get("base_m")) or 0.0)
        w.volumes[SPORT] = sw
        if w.end <= today:
            past[w.start] = w
        else:
            carried += [s for s in w.sessions if s.date <= today]
    return past, carried, basis if isinstance(basis, Mapping) else None


@dataclasses.dataclass
class SwimParts:
    """The swim planner's result (swim_weeks): its context, every week placed and capped, its start, pool and
    threshold setup and assumptions."""

    ctx: pe.Context
    weeks: List[pe.Week]
    start: "_Start"
    setup: SwimSetup
    assumptions: List[Dict[str, Any]]


def swim_weeks(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any] = pe.RULES,
    *,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
    layout: Optional[Any] = None,
) -> SwimParts:
    """The swim planner: a swim plan's weeks, or the swims of a multisport plan (layout: plan_multi's week
    layout; its ceiling cap and the combined load cap then apply instead of the swim's own)."""
    sr = swim_rules(rules)
    today = snap.today
    warnings: List[Dict[str, Any]] = []
    missing: List[str] = []
    assumptions: List[Dict[str, Any]] = []
    past, carried, basis = _history_weeks(history, today)
    start = _start(inputs, snap, rules, basis)
    note: Optional[str] = None  # 1.2.0 app test: what holds a ceiling a triathlon's peak split lowered
    if layout is not None and layout.ceiling_cap(SPORT) is not None:
        if float(layout.ceiling_cap(SPORT)) < start.ceiling:
            note = layout.ceiling_notes.get(SPORT)
        start.ceiling = float(pe._floor_m(max(start.v0, min(start.ceiling, float(layout.ceiling_cap(SPORT))))))
    setup = setup_of(inputs, snap, rules, warnings, missing, assumptions)
    fixed: Dict[dt.date, List[pe.FixedSession]] = {}
    for f in snap.fixed:
        fixed.setdefault(f.date, []).append(f)
    ctx = pe.Context(
        inputs,
        snap,
        rules,
        pe.Paces(None, None, rules),
        pe.Meters(start.v0),
        pe.Meters(start.longest),
        [],
        fixed,
        warnings,
        missing,
    )
    ctx.swim = setup
    ctx.layout = layout
    if start.new:
        warnings.append(
            {
                "id": "sport_new",
                "dates": [],
                "detail": (
                    f"under {int(sr['min_v0_m'])} m of swimming a week recently ({int(round(start.v0_raw))} m): the plan "
                    f"starts at {int(sr['start_v0_m'])} m and grows by {int(sr['new_step_m'])} m a normal week"
                ),
            }
        )
    if inputs.long_swim_day not in set(inputs.swim_days) - set(inputs.rest_days):
        if inputs.long_swim_day_given:  # verifier of final6 (F6): a given Sunday too, not only another day
            warnings.append(
                {
                    "id": "long_swim_day_not_a_swim_day",
                    "dates": [],
                    "detail": (
                        f"the long-swim day ({pe.WEEKDAYS[inputs.long_swim_day]}) is not a swim day: the long swims go on "
                        f"the nearest swim day"
                    ),
                }
            )
        else:  # owner's second live test N8: a warning about a day the athlete never gave read as their mistake
            assumptions.append(
                {
                    "id": "long_swim_day",
                    "detail": (
                        "no long_swim_day given, and the default (sun) is not one of the swim days: the long swims go on "
                        "another swim day"
                    ),
                }
            )
    first = pe.week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= pe.monday(today)
    ctx.born = min(born, today) if born is not None else today
    # a rebuild keeps the stored plan's B races up to today (plan_preview takes only later ones), as a run plan's
    weeks, windows, sk_warn = pe.skeleton(
        pe.with_history_b_races(inputs, history, today), today, rules, first=first if anchored else None
    )
    ctx.windows = windows
    warnings.extend(sk_warn)
    quality_kinds(weeks, ctx)
    if anchored:
        ctx.opens_after = today
    for i, w in enumerate(weeks):
        if w.start in past:
            old = past[w.start]
            weeks[i] = old
            old.number, old.phase, old.kind = w.number, w.phase, w.kind
        elif w.end <= today:
            w.history = True
    if anchored:  # plan_review's accepted swim caps (place() cuts a rebuilt week to its cap)
        caps = pso.review_caps(history, SPORT)
        for w in weeks:
            if w.start in caps:
                own = w.volumes.setdefault(SPORT, pe.SportWeek(unit=SPEC.unit))
                own.review_cap, own.review_from = caps[w.start]
    w0 = None if anchored else week0(ctx, start.v0)
    all_weeks = ([w0] if w0 is not None else []) + weeks
    ctx.all_weeks = all_weeks
    ctx.load = load_model(snap, ctx)
    if layout is not None:
        ctx.load.enforced = False
    if SPORT not in ctx.load.lpm and "all" in ctx.load.lpm:
        warnings.append(
            {
                "id": "load_rate_fallback",
                "dates": [],
                "detail": (
                    "no recorded swim with a Garmin training load: planned swims count at the all-sport load per minute"
                ),
            }
        )
    hard: Set[dt.date] = {s.date for w in weeks if w.history for s in w.sessions if s.hard_or_long}
    hard |= {s.date for s in carried if s.hard_or_long}
    hard |= {d for d in fixed if fixed_hard_swim(ctx, d)} | {inputs.race_date}
    if w0 is not None:
        enforce(w0, ctx)

    def place(w: pe.Week) -> Tuple[float, int, float]:
        if w.history:
            got = math.fsum(float(s.distance) for s in w.sessions if s.counts and s.sport == SPORT)
            longs = [float(s.distance) for s in w.sessions if s.role == "long" and s.sport == SPORT]
            return got, len(w.sessions), max(longs, default=0.0)
        mine = [s for s in carried if w.start <= s.date <= w.end]
        got, n_got, _long = fill_week(w, ctx, hard, mine, start.longest)
        if w.volumes[SPORT].review_cap is not None:  # plan_review's cap: the weeks after grow from the week as cut
            got = max(0.0, got - w.volumes[SPORT].credit - pso.apply_review_cap(w, ctx, swim_ops(ctx, start)))
            w.volumes[SPORT].credit = 0.0  # the cap is the week's size, not a shortfall rule 2 forgives
        enforce(w, ctx)  # rule 12: an ACWR cut is no shortfall, the weeks after grow from the volume before it
        longs = [float(s.distance) for s in w.sessions if s.role == "long" and s.sport == SPORT]
        return got, n_got, max(longs, default=0.0)

    capped = pe.assign_targets_for(
        SPEC,
        weeks,
        rules,
        start=start.v0,
        ceiling=start.ceiling,
        longest=start.longest,
        race_date=inputs.race_date,
        long_day=lambda w: planned_long_day(w, ctx, hard, [s for s in carried if w.start <= s.date <= w.end]),
        long_limit=long_limit(ctx, start),
        window_factor=ctx.window_factor,
        place=place,
        late_days=int(sr["late_long_days"]),
        late_of_peak=float(sr["late_long_of_peak"]),
        new_step=float(sr["new_step_m"]) if start.new else None,
        floor=float(rules.get("base_floor_of_km0", 0.0)) * start.v0,
        # 1.2.0 live test B4: a triathlon's ramp from the start to the peak (plan_multi.MultiLayout.week_ceiling)
        week_ceiling=(lambda w: layout.week_ceiling(SPORT, w, start.v0, start.ceiling))
        if layout is not None and hasattr(layout, "week_ceiling")
        else None,
    )
    if capped is not None and note is not None:
        warnings.append(
            {
                "id": "peak_capped",
                "dates": [capped.isoformat()],
                "detail": (
                    f"weekly swim volume held at {int(start.ceiling)} m: {note}"
                    + (
                        f", never under the start {int(pe._floor_m(start.v0))} m"
                        if start.ceiling <= start.v0 + EPS
                        else ""
                    )
                    + "; deloads still apply"
                ),
            }
        )
    elif capped is not None:
        warnings.append(
            {
                "id": "peak_capped",
                "dates": [capped.isoformat()],
                "detail": peak_capped_text(inputs, start, rules, layout),
            }
        )
    for w in all_weeks:  # week 0 too: it owns the days after it until week 1's first swim
        enforce(w, ctx, built=True)
    return SwimParts(ctx, all_weeks, start, setup, assumptions)


def peak_capped_text(inputs: pe.PlanInputs, start: _Start, rules: Mapping[str, Any], layout: Any) -> str:
    """peak_capped of the swims: the ceiling (_start: the larger of of_max_week x the biggest week and the start +
    over_v0_m, at most of_race x the race distance, never under the start), the term that holds it named first with
    its number. App test 6c: a 10K's supporting swim said "held at 6000 m: the larger of 1.3 x the biggest week of
    the last 8 (5000 m) and the start + 6000 m, at most 4.0 x the race distance" (fictional numbers), the larger
    term far above 6000 m and "the race distance" read as the 10 km run; the race cap held it, at 4.0 x the 1500 m
    a supporting swim plans for."""
    sr = swim_rules(rules)
    pc = sr["peak_ceiling"]
    ceiling = int(start.ceiling)
    larger = max(float(pc["of_max_week"]) * start.biggest, start.v0 + float(pc["over_v0_m"]))
    race_m = int(round(float(inputs.race_m)))
    main = getattr(layout, "inputs", None)
    race = (
        f"the {race_m} m race"
        if main is None or main.sport == "swim"
        else f"the {race_m} m swim leg"
        if main.sport == "tri"
        else f"the {race_m} m a supporting swim plans for"
    )
    terms = (
        f"the larger of {pc['of_max_week']} x the biggest week of the last {sr['history_weeks']} "
        f"({int(round(start.biggest))} m) and the start + {int(pc['over_v0_m'])} m"
    )
    race_cap = ceiling_cap_m(inputs, rules)
    # a fitness plan has no race to name: its own weekly limit
    cap = (
        f"{pc['of_race']} x {race}"
        if race_cap == float(pc["of_race"]) * float(inputs.race_m)
        else "the most swimming a week a fitness plan plans"
    )
    if start.v0 >= min(larger, race_cap) - EPS:  # never under the start
        held = f"the start ({cap}, {int(round(race_cap))} m, is under it, and the ceiling is never under the start)"
    elif race_cap < larger:  # the race cap holds it
        held = f"{cap}; {terms} would be {int(round(larger))} m"
    else:
        held = f"{terms}, under {cap} ({int(round(race_cap))} m)"
    return f"weekly swim volume held at {ceiling} m: {held}; deloads still apply"


def basis_of(ctx: pe.Context, weeks: Sequence[pe.Week], start: _Start) -> Dict[str, Any]:
    out_weeks: Dict[str, Any] = {}
    for w in weeks:
        sw = w.volumes.get(SPORT)
        if w.kind == "normal" and sw is not None:
            out_weeks[w.start.isoformat()] = {"base_m": float(sw.base)}
    for key, caps in pso.basis_caps(weeks, SPORT).items():  # plan_review's caps, for the next rebuild
        out_weeks.setdefault(key, {}).update(caps)
    born = ctx.born or ctx.snapshot.today
    return {
        "born": born.isoformat(),
        "sport": SPORT,
        "v0_m": float(start.v0),
        "v0_raw_m": float(start.v0_raw),
        "longest_m": float(start.longest),
        "biggest_m": float(start.biggest),
        "ceiling_m": float(start.ceiling),
        "weeks": out_weeks,
    }


def swim_ops(ctx: pe.Context, start: _Start) -> pso.SportOps:
    """What plan_sport_overrides needs to edit a swim plan: sizes in metres (m), the swims rebuilt at a size."""
    sr = swim_rules(ctx.rules)

    def size(s: pe.Session) -> float:
        return float(s.distance)

    def at_most(day: dt.date, role: str, meters: float, key: str) -> Optional[pe.Session]:
        for k in range(20):  # the session's own rounding: the largest one not over `meters`
            # small: a race week's opener (under the shortest swim) keeps its 100s when it is made easy
            new = build_session(
                day, role, meters - 50.0 * k, ctx, key=key, small=meters < float(sr["session_min_m"]) - EPS
            )
            if new is not None and float(new.distance) <= meters + EPS:
                return new
        return None

    def resize(s: pe.Session, meters: float) -> Optional[pe.Session]:
        if s.role in QUALITY_SWIMS or meters < float(sr["session_min_m"]) - EPS:
            return None
        return at_most(s.date, s.role, meters, s.key)

    def easy(s: pe.Session) -> Optional[pe.Session]:
        return at_most(s.date, "easy", float(s.distance), s.key)

    def day_ok(s: pe.Session, day: dt.date, w: pe.Week, ignore: Sequence[pe.Session]) -> Optional[pso.Refusal]:
        if not w.start <= day <= w.end:
            return ("move_within_week", day.isoformat(), f"{w.start.isoformat()}..{w.end.isoformat()}")
        if day <= ctx.snapshot.today:
            return ("past_day", day.isoformat(), ctx.snapshot.today.isoformat())
        why = swim_day_refusal(ctx, day)
        if why is not None:
            return why
        if any(
            x is not s and all(x is not y for y in ignore) and x.date == day and pso.mine(x, ops) for x in w.sessions
        ):
            return (
                "one_session_per_sport_per_day",
                day.isoformat(),
                "one swim a day (swap {date, date_b} exchanges two days' swims)",
            )
        return None

    def problems(weeks: List[pe.Week]) -> List[Dict[str, Any]]:
        return invariant_problems(
            {"_check": {"weeks": weeks, "ctx": ctx, "basis": lambda: basis_of(ctx, weeks, start)}}, ctx.rules
        )

    def reenforce(weeks: List[pe.Week]) -> None:
        for w in weeks:
            enforce(w, ctx, built=True)

    ops = pso.SportOps(
        SPORT,
        "m",
        size,
        resize,
        easy,
        float(sr["session_min_m"]),
        day_ok,
        problems,
        QUALITY_SWIMS,
        ("easy", "long", "technique"),
        reenforce,
        easy_share_min=float(sr["easy_share_min"]),
    )
    return ops
