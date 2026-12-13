"""What building a multisport plan reads and says: history hours, hard counts, soft weeks and the layout's warnings."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_swim
import plan_tri

from plan_multi.rules import (
    MULTI_RULES,
    QUALITY_FIELDS,
    QUALITY_NOUN,
    QUALITY_OF,
    _defaulted,
    _run_speed,
    _swim_pace,
    sub_inputs,
)
from plan_multi.layout import MultiLayout
from plan_multi.planners import SportPlanner, _given_rides_text, _run_rules, _turns_text
from plan_multi.cap import MultiPlan


# --- building ----------------------------------------------------------------------------------------------------


def _history_hours(snap: pe.Snapshot, rules: Mapping[str, Any]) -> Dict[str, float]:
    """The biggest full week of the last 8 per sport in hours (split_peak's history)."""
    n = int(rules["history_weeks"])
    run_speed = _run_speed(snap) or float(plan_tri.RULES["triathlon"]["fallback"]["run_mps"])
    swim_m, _longest, _k = plan_swim.swim_history(snap, rules)
    swim_speed = plan_swim.mean_speed(snap) or 100.0 / float(
        plan_tri.RULES["triathlon"]["fallback"]["swim_pace_s_per_100m"]
    )
    return {
        "run": max(list(snap.week_m)[-n:], default=0.0) / run_speed / 3600.0,
        "bike": max(list(snap.bike_week_s)[-n:], default=0.0) / 3600.0,
        "swim": max(swim_m[-n:], default=0.0) / swim_speed / 3600.0,
    }


def _recent_hours(snap: pe.Snapshot, rules: Mapping[str, Any], sports: Sequence[str]) -> float:
    """The planned sports' recent weekly hours (each the mean of its last km0_weeks weeks, the window the starts
    read), at the speeds _history_hours uses: what peak_capped compares with a triathlon preset's peak week."""
    n = int(rules["km0_weeks"])
    run_speed = _run_speed(snap) or float(plan_tri.RULES["triathlon"]["fallback"]["run_mps"])
    swim_m, _longest, _k = plan_swim.swim_history(snap, rules)
    swim_speed = plan_swim.mean_speed(snap) or 100.0 / float(
        plan_tri.RULES["triathlon"]["fallback"]["swim_pace_s_per_100m"]
    )

    def mean(xs: Sequence[float]) -> float:
        tail = list(xs)[-n:]
        return math.fsum(float(x) for x in tail) / len(tail) if tail else 0.0

    by = {"run": mean(snap.week_m) / run_speed, "bike": mean(snap.bike_week_s), "swim": mean(swim_m) / swim_speed}
    return math.fsum(by[s] for s in sports if s in by) / 3600.0


def _run_snapshot(snap: pe.Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]]) -> pe.Snapshot:
    """A new runner in a multisport plan starts at MULTI_RULES run_start_m a week (warning sport_new): no run in
    the last km0_weeks weeks, or (V2-F4, 1.2.2) under the shortest run the plan plans a week on average (3 km a
    week: every run week planned 0 km and run.growth_cap failed, where no run at all planned a normal block)."""
    recent = list(snap.week_m)[-int(rules["km0_weeks"]) :]
    mean = sum(recent) / len(recent) if recent else 0.0
    if mean >= float(rules["easy_min_km"]) * 1000.0:
        return snap
    start = float(MULTI_RULES["run_start_m"])
    warnings.append(
        {
            "id": "sport_new",
            "dates": [],
            "detail": (
                (
                    f"no runs recorded in the last {rules['km0_weeks']} weeks"
                    if mean <= 0
                    else f"under {rules['easy_min_km']:g} km of running a week in the last {rules['km0_weeks']} weeks "
                    f"({pe.km(mean)} km)"
                )
                + f": the runs start at {pe.km(start)} km a week"
            ),
        }
    )
    n = int(rules["history_weeks"])
    return dataclasses.replace(snap, week_m=tuple([pe.Meters(start)] * n))


def _run_hard_counts(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    quality: Mapping[str, int],
    rules: Mapping[str, Any],
    first: Optional[dt.date],
) -> Dict[dt.date, int]:
    """Each week's hard quality runs (pe.assign_quality on the run planner's own grid, as _build_core does): 0 for
    a week of strides only, or none (the soft weeks); 1 for a base week of the quality mix's strides and one
    threshold run, though the run count is 2 (owner's Claude-app test, 5.1: the layout kept two hard run days
    there, gave the long ride and the quality ride none, and the run planner placed one quality run)."""
    run_inputs = sub_inputs(inputs, "run", quality)
    run_rules = _run_rules(rules)
    ctx = pe.context(run_inputs, _run_snapshot(snap, run_rules, []), run_rules)
    weeks, _windows, _warnings = pe.skeleton(run_inputs, snap.today, run_rules, first=first)
    pe.assign_quality(weeks, ctx)
    return {w.start: sum(1 for q in w.quality if pe.hard_quality(q)) for w in weeks}


def _ride_hard_counts(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    quality: Mapping[str, int],
    rules: Mapping[str, Any],
    first: Optional[dt.date],
) -> Dict[dt.date, int]:
    """Each week's quality rides (assign_quality's kinds on the bike planner's own grid; every one is hard): a
    bike race's first base weeks hold one sweet-spot ride, though its count is 2."""
    bike_inputs = sub_inputs(inputs, "bike", quality)
    weeks, _windows, _warnings = pe.skeleton(bike_inputs, snap.today, rules, first=first)
    pr.assign_bike_kinds(bike_inputs, weeks)
    return {w.start: len(w.quality) for w in weeks}


def _swim_hard_counts(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    quality: Mapping[str, int],
    rules: Mapping[str, Any],
    first: Optional[dt.date],
) -> Dict[dt.date, int]:
    """Each week's hard quality swims (plan_swim.kinds_by_week on the swim planner's own grid: a threshold or
    interval set; a technique swim takes no layout slot, fill_week swims it off the quality days): a swim race's
    base weeks hold one threshold swim beside the technique swim, though its count is 2."""
    swim_inputs = sub_inputs(inputs, "swim", quality)
    weeks, _windows, _warnings = pe.skeleton(swim_inputs, snap.today, rules, first=first)
    kinds = plan_swim.kinds_by_week(weeks, rules, swim_inputs.swim_quality)
    return {w.start: sum(1 for k in q if pe.quality_base(k) in plan_swim.QUALITY_SWIMS) for w, q in zip(weeks, kinds)}


def _soft_swim_weeks(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    quality: Mapping[str, int],
    rules: Mapping[str, Any],
    first: Optional[dt.date],
    preset_name: Optional[str],
    sports: Sequence[str],
) -> Set[dt.date]:
    """The weeks whose swim quality kinds (plan_swim.kinds_by_week on the swim planner's own grid, as
    plan_swim.swim_weeks builds it) hold no hard swim: a technique swim only, or none, or only sets too big for
    the swim's biggest week. The swim planner swims a threshold or interval set only when its work is within the
    set's dose cap of the week's metres (threshold at least 6 x 100 at 18%: a week of 3400 m at least; 1.2.0 live
    test: 8 x 100, 4450 m), else a technique swim (swim_quality_downgraded); the biggest week is the swim's peak
    ceiling (a triathlon's: at most the preset's swim share, never under the start, in whole 100 m as the swim
    planner's targets). Sets are taken in metres (a yard pool's are a little
    shorter). A first estimate: build_combined adds the weeks whose placed swims then hold no hard swim
    (_flat_swim_weeks)."""
    swim_inputs = sub_inputs(inputs, "swim", quality)
    weeks, _windows, _warnings = pe.skeleton(swim_inputs, snap.today, rules, first=first)
    kinds = plan_swim.kinds_by_week(weeks, rules, swim_inputs.swim_quality)
    sr = plan_swim.swim_rules(rules)
    start = plan_swim._start(swim_inputs, snap, rules, None)
    peak = float(start.ceiling)
    if preset_name is not None:
        run_v = _run_speed(snap)
        split = plan_tri.split_peak(
            preset_name,
            _history_hours(snap, rules),
            float(MULTI_RULES["peak_ceiling"]),
            sports,
            _swim_pace(snap),
            pe.MetersPerSecond(run_v) if run_v else None,
        )
        if split.swim_m is not None and split.swim_m > 0:
            peak = float(pe._floor_m(max(float(start.v0), min(peak, float(split.swim_m)))))

    def hard(kind: str) -> bool:
        role = pe.quality_base(kind)
        if role not in plan_swim.QUALITY_SWIMS:
            return False
        q = sr[role]
        reps = int(q.get("min_reps", q["reps"][0]))
        rep_u = min(float(x) for x in (q["rep_u"] if isinstance(q["rep_u"], list) else [q["rep_u"]]))
        # owner's second live test N6: an interval set too big for the dose cap is swum as the threshold set
        # (plan_swim.fill_week; a build or peak week's, not the race week's short set), so a week whose one quality
        # swim takes the interval turn is hard as one of threshold
        return peak * float(sr["dose_caps"][role]) + 1e-6 >= reps * rep_u or (kind == "intervals" and hard("threshold"))

    return {w.start for w, q in zip(weeks, kinds) if not any(hard(k) for k in q)}


def _technique_swim_weeks(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    quality: Mapping[str, int],
    rules: Mapping[str, Any],
    first: Optional[dt.date],
) -> Set[dt.date]:
    """The weeks whose swim quality kinds (on the swim planner's own grid) are technique swims only: a base week's
    (MultiLayout.technique_weeks)."""
    swim_inputs = sub_inputs(inputs, "swim", quality)
    weeks, _windows, _warnings = pe.skeleton(swim_inputs, snap.today, rules, first=first)
    kinds = plan_swim.kinds_by_week(weeks, rules, swim_inputs.swim_quality)
    return {w.start for w, q in zip(weeks, kinds) if q and all(pe.quality_base(k) == "technique" for k in q)}


def _flat_swim_weeks(layout: MultiLayout, swims: "SportPlanner") -> Set[dt.date]:
    """The normal weeks (the swim's own grid too) whose layout gave the swim a quality slot but whose placed swims
    hold no hard swim (a threshold or interval set the swim planner made a technique swim, or dropped): such a
    week's quality swim is no hard session (soft_quality). Not a rebuild's current week (its turn is the stored
    plan's: _stored_soft_swims)."""
    out: Set[dt.date] = set()
    for w in swims.weeks:
        if (
            w.start <= layout.opens_after
            or w.start not in layout.grid
            or w.kind != "normal"
            or layout.grid[w.start].kind != "normal"
            or not layout.week_quality.get(w.start, {}).get("swim")
        ):
            continue
        if not any(s.sport == "swim" and s.role in plan_swim.QUALITY_SWIMS for s in w.sessions):
            out.add(w.start)
    return out


def _small_ride_weeks(layout: MultiLayout, rides: "SportPlanner") -> Dict[dt.date, int]:
    """The normal weeks (the rides' own grid too) whose layout gave the rides more quality slots than the bike
    planner placed quality rides, a ride of the week being too small (quality_too_small: its long ride and the
    quality ride past the week's time, or the week under the ride's set): {week start: the quality rides it
    placed}. Owner's second live test (N1): a 70.3 with bike_quality 2 kept a Thursday hard slot the rides made
    an easy 45-minute ride, and the run lost its quality session to that slot. Not a rebuild's current week."""
    out: Dict[dt.date, int] = {}
    said = rides.ctx.warnings if rides.ctx is not None else []
    small = {d for x in said if x.get("id") == "quality_too_small" for d in x.get("dates") or []}
    for w in rides.weeks:
        if (
            w.start <= layout.opens_after
            or w.start not in layout.grid
            or w.kind != "normal"
            or layout.grid[w.start].kind != "normal"
        ):
            continue
        slots = int(layout.week_quality.get(w.start, {}).get("bike", 0))
        got = sum(1 for s in w.sessions if s.sport == "bike" and s.role in pb.QUALITY_ROLES)
        if got < slots and any(d.isoformat() in small for d in w.days()):
            out[w.start] = got
    return out


def _planned_totals(answer: Mapping[str, Any]) -> Dict[str, float]:
    """Each sport's planned volume over the answer's weeks (run km, ride minutes, swim metres)."""
    out: Dict[str, float] = {}
    for w in answer.get("weeks") or []:
        if w.get("planned_km") is not None:
            out["run"] = out.get("run", 0.0) + float(w["planned_km"])
        for sport, block in (w.get("sports") or {}).items():
            if sport != "run" and block.get("planned") is not None:
                out[sport] = out.get(sport, 0.0) + float(block["planned"])
    return out


def _caps_cost_volume(capped: Mapping[str, Any], plain: Mapping[str, Any]) -> bool:
    """Whether the plan with quality-ride caps costs volume against the plan without them (build_combined's N1
    loop): a sport plans more than CAP_COST_MAX less in all, or one plans more than CAP_COST_SHARE less while the
    sports' changes (each relative to its own total without the caps) add up to a loss. A cap that gives the swim
    a quality day can add a fifth to its metres for a few per cent of the runs, and stays."""
    mine, theirs = _planned_totals(capped), _planned_totals(plain)
    change = {sport: (mine.get(sport, 0.0) - total) / total for sport, total in theirs.items() if total > 0}
    worst = -min(change.values(), default=0.0)
    return worst > CAP_COST_MAX or (worst > CAP_COST_SHARE and sum(change.values()) < 0)


CAP_COST_SHARE = 0.01


CAP_COST_MAX = 0.10


def _ride_short(rides: "SportPlanner") -> Dict[dt.date, float]:
    """Each week of the rides: the seconds its planned rides fall short of its ride target (build_combined's N1
    cap keeps a cap only when that does not grow)."""
    return {w.start: rides.target(w) - pr.planned_s(w) for w in rides.weeks}


def _stored_soft_swims(history: Mapping[str, Any], today: dt.date) -> Set[dt.date]:
    """A rebuild's stored weeks up to today (over, or today's) whose swims hold no threshold or interval set: the
    turns' replay (MultiLayout._turn_state) takes their quality swim as no hard session, as the plan did once
    _flat_swim_weeks found it (the weeks over by today are not placed again, so their swims are the stored ones)."""
    out: Set[dt.date] = set()
    for raw in history.get("weeks") or []:
        if not isinstance(raw, Mapping):
            continue
        try:
            start = dt.date.fromisoformat(str(raw.get("start")))
        except ValueError:
            continue
        if start > today:
            continue
        sessions = [x for x in raw.get("sessions") or [] if isinstance(x, Mapping)]
        if not any(x.get("sport") == "swim" and x.get("role") in plan_swim.QUALITY_SWIMS for x in sessions):
            out.add(start)
    return out


def _run_room(
    layout: MultiLayout, grid: Sequence[pe.Week], run_inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any]
) -> None:
    """The run days the rides and swims leave for easy runs (MultiLayout.run_need), from the run planner's own
    context: its peak ceiling (at most the layout's run ceiling) and its easy cap."""
    run_rules = _run_rules(rules)
    ctx = pe.context(run_inputs, _run_snapshot(snap, run_rules, []), run_rules)
    ceiling, _biggest = pe.plan_ceiling(ctx)
    cap = layout.ceiling_cap("run")
    peak = max(float(ctx.km0), min(float(ceiling), float(cap))) if cap is not None else float(ceiling)
    layout.keep_run_days(
        [layout.week_of("run", w) for w in grid], peak, float(pe.easy_cap(ctx.paces, ctx.rules)), ctx.rules
    )


def _fewer_text(
    layout: "MultiLayout", sport: str, days: Sequence[str], placed: Optional[Mapping[str, int]] = None
) -> str:
    """ "7 week(s) plan one run quality session fewer" for the weeks `days` of quality_reduced, with the numbers
    the layout booked (MultiLayout.reduced_by), or with `placed` (week start -> the sport's quality sessions
    placed) those the planner placed. 1.2.2 review: it said "one ... fewer" of weeks that plan none of the two
    asked; those are counted apart ("7 week(s) plan fewer run quality sessions (2 of them one fewer, 5 none of
    the 2 asked)")."""
    cuts = [layout.reduced_by.get(sport, {}).get(d, (1, 1)) for d in days]
    if placed is not None:  # 1.2.3 app test: a quality ride too small for the week is an easy ride
        cuts = [(a, a - min(a, int(placed.get(d, a - n)))) for (a, n), d in zip(cuts, days)]
    if all(n == 1 for _a, n in cuts):
        return f"{len(days)} week(s) plan one {sport} quality session fewer"
    one = sum(1 for _a, n in cuts if n == 1)
    asked = max(a for a, n in cuts if n > 1)
    return (
        f"{len(days)} week(s) plan fewer {sport} quality sessions ("
        + (f"{one} of them one fewer, " if one else "")
        + f"{len(days) - one} none of the {asked} asked)"
    )


def _own_kept_text(layout: "MultiLayout", own: str, days: Sequence[str], asked: str) -> str:
    """quality_reduced's reason when both counts are given (1.2.3): the race's own quality sessions each week of
    `days` holds (the layout's count, not the plan's: 1.2.3 review, a base week of quality_per_week 2 holds 1),
    beside which no layout fit `asked` ("2 quality rides"). One number when every week holds the same, else a
    split by count."""
    held = [
        len(layout.layouts[d].quality_days.get(own, ()))
        for d in map(dt.date.fromisoformat, days)
        if d in layout.layouts
    ]
    counts = sorted(set(held), reverse=True)
    if not held or counts == [0]:
        return f"no week layout fit {asked}"
    if len(counts) == 1:
        kept = counts[0]
        return (
            f"the race's own sport keeps the {kept} {own} quality session{'s' if kept > 1 else ''} a week "
            f"{QUALITY_FIELDS[own]} gives, and no week layout fit {asked} beside {'them' if kept > 1 else 'it'}"
        )
    split = ", ".join(
        f"{k} a week in {held.count(k)} of these weeks" if i == 0 else f"{k} in {held.count(k)}"
        for i, k in enumerate(counts)
    )
    return (
        f"the race's own sport keeps its {own} quality sessions ({split}), and no week layout fit {asked} beside them"
    )


def _given_reduced_warning(
    layout: "MultiLayout", sport: str, days: Sequence[str], placed: Optional[Mapping[str, int]] = None
) -> Dict[str, Any]:
    """quality_reduced for the weeks `days` whose given `sport` count stepped down (MultiLayout.given_reduced),
    counted from the layout or, with `placed`, from the sessions the planner placed (_fewer_text)."""
    own = layout.inputs.sport
    asked = max(a for a, _n in (layout.reduced_by[sport][d] for d in days))
    if _defaulted(layout.inputs).get(own):
        # rules v5 (owner's decision): the race's own sport keeps one quality session a week
        why = (
            f"the race's own sport keeps one quality session a week, and no week layout fit {asked} "
            f"{QUALITY_NOUN[sport]} beside it"
        )
    else:  # 1.2.3: the race's own count is given too and kept, so the supporting sport's count yields
        why = _own_kept_text(layout, own, days, f"{asked} {QUALITY_NOUN[sport]}")
    return {
        "id": "quality_reduced",
        "dates": list(days),
        "detail": (
            f"{_fewer_text(layout, sport, days, placed)} than the {asked} {QUALITY_FIELDS[sport]} gives: {why} "
            f"(one hard session a day and the hard-day spacing)"
        ),
    }


def _recount_given_reduced(layout: "MultiLayout", planners: Mapping[str, "SportPlanner"]) -> None:
    """The given_reduced quality_reduced warnings (MultiLayout.given_said) recounted from the sessions placed, in
    place. 1.2.3 app test: with a small ride volume the bike planner makes a quality ride too small for the week
    an easy ride (quality_too_small), and the warning said "one fewer" of weeks holding no quality ride."""
    for sport, said in layout.given_said.items():
        p = planners.get(sport)
        if p is None:
            continue
        placed = {
            w.start.isoformat(): sum(1 for s in w.sessions if s.sport == sport and s.role in QUALITY_OF[sport])
            for w in p.weeks
        }
        said.update(_given_reduced_warning(layout, sport, said["dates"], placed))


def _quality_reduced_warnings(layout: "MultiLayout") -> List[Dict[str, Any]]:
    """build_combined's quality_reduced warnings, read from the week layout: per sport the weeks that plan one
    quality session fewer than the default, then (rules v5, C6) its deloads that plan none because the normal
    weeks before them had room for none (MultiLayout.deload_hold), those of them the layout laid out."""
    out: List[Dict[str, Any]] = []
    for sport, days in sorted(layout.given_reduced.items()):
        layout.given_said[sport] = _given_reduced_warning(layout, sport, days)
        out.append(layout.given_said[sport])
    for sport, days in sorted(layout.reduced.items()):
        small = [d for d in days if dt.date.fromisoformat(d) in layout.soft_quality.get(sport, ())]
        out.append(
            {
                "id": "quality_reduced",
                "dates": days,
                "detail": (
                    f"{_fewer_text(layout, sport, days)} than the default: no week layout fit "
                    f"with one hard session a day and the hard-day spacing"
                    + _turns_text(layout, sport, days)
                    + (_given_rides_text(layout, days) if sport != "bike" else "")
                    + (
                        f"; in {len(small)} of them the week's swims are too small for a threshold or interval set (it would "
                        f"be a technique swim), so the swim yields first"
                        if small
                        else ""
                    )
                ),
            }
        )
    for sport, held_at in sorted(layout.deload_hold.items()):
        # 1.2.2 review: the deloads are the sport's own (week_of); the answer shows a week by the race's own
        # sport, so a week this warning called a deload could read b_race or normal there (a run B race's week
        # is a deload for the swims, which it does not shape). Those weeks are said apart, as what they are
        held = sorted(d for d in held_at if d in layout.layouts)
        shown = [d.isoformat() for d in held if layout.grid[d].kind == "deload"]
        other = [d.isoformat() for d in held if layout.grid[d].kind != "deload"]
        why = (
            "no week layout fit one in the normal weeks before them (one hard session a day and the hard-day "
            "spacing), and a deload holds no quality session those weeks had none of"
        )
        if shown:
            out.append(
                {
                    "id": "quality_reduced",
                    "dates": shown,
                    "detail": (f"{len(shown)} deload week(s) plan no {sport} quality session: {why}"),
                }
            )
        if other:
            noun = pe.CALENDAR_NOUN[sport]
            kinds = " or ".join(
                sorted(
                    {
                        "a B race week"
                        if layout.grid[dt.date.fromisoformat(d)].kind == "b_race"
                        else f"{pe.a_an(layout.grid[dt.date.fromisoformat(d)].kind)} week"
                        for d in other
                    }
                )
            )
            out.append(
                {
                    "id": "quality_reduced",
                    "dates": other,
                    "detail": (
                        f"{len(other)} week(s) plan no {sport} quality session: each is a deload week of the {noun}s "
                        f"(the plan shows it as {kinds}, which the {noun}s do not follow), {why}"
                    ),
                }
            )
    return out


def _layout_warnings(layout: "MultiLayout", inputs: pe.PlanInputs) -> List[Dict[str, Any]]:
    """The last of build_combined's warnings read from the week layout alone, in the order the answer lists them:
    hard_days_relaxed, long_run_before_ride, quality_reduced (_quality_reduced_warnings) and brick_run_quality."""
    out: List[Dict[str, Any]] = []
    if layout.hard_relaxed:
        limit = int(MULTI_RULES["max_hard_days_in_a_row"])
        runs = sorted(set(layout.hard_relaxed))
        out.append(
            {
                "id": "hard_days_relaxed",
                "dates": sorted({d.isoformat() for r in runs for d in r}),
                "detail": (
                    f"{len(runs)} time(s) more than {limit} days in a row hold a hard or long session ("
                    + "; ".join(f"{r[0].isoformat()} to {r[-1].isoformat()}" for r in runs[:5])
                    + (f" and {len(runs) - 5} more" if len(runs) > 5 else "")
                    + f"): on the plan's days no week layout held its sessions with one hard session a day, the hard-day "
                    f"spacing and at most {limit} hard days in a row"
                ),
            }
        )
    if layout.run_first:
        out.append(
            {
                "id": "long_run_before_ride",
                "dates": layout.run_first,
                "detail": (
                    f"{len(layout.run_first)} week(s) have the long run the day before the long ride, as the days you chose "
                    f"put them (long_run_day {pe.WEEKDAYS[inputs.long_run_day]}): two days of running load in a row with "
                    f"the brick run; the usual order is the long ride, then the long run the day after"
                ),
            }
        )
    out.extend(_quality_reduced_warnings(layout))
    bricks = [d for d in layout.brick_weeks if d in {s.isoformat() for s in layout.brick_min}]
    if bricks:
        out.append(
            {
                "id": "brick_run_quality",
                "dates": bricks,
                "detail": (
                    f"{len(bricks)} brick week(s) plan no run quality session: no week layout fit one beside the brick and "
                    f"the week's other quality sessions (one hard session a day, nothing hard the day before or after the "
                    f"brick, the hard-day spacing), so the brick run off the long ride stands for it"
                    + _turns_text(layout, "run", bricks)
                    + _given_rides_text(layout, bricks)
                ),
            }
        )
    return out


TRI_EASY_PASSES = 3  # build_combined: rebuilds that give weeks their shorter easy runs back, then all of them


def _fewer_weeks_the_cap_cut(plan: Mapping[str, Any]) -> Set[dt.date]:
    """The run weeks of fewer, longer easy runs (Week.easy_runs_fewer) that are the week, or the week before the
    week, in which the load cap (rule 12) cut a session of any sport or was held with nothing left to cut: their
    longer runs put more load in one 7-day window than the shorter runs did."""
    mp: MultiPlan = plan["_check"]["multi"]
    run_p = mp.planners.get("run")
    if run_p is None:
        return set()
    cut = {w.start for p in mp.planners.values() for w in p.weeks if (w.acwr_ops or w.acwr_held) and not w.history}
    near = cut | {d - dt.timedelta(days=7) for d in cut}
    return {w.start for w in run_p.weeks if w.easy_runs_fewer and not w.history and w.start in near}
