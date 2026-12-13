"""The multisport answer: the warnings after the passes and multi_answer."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_swim
import plan_tri

from plan_multi.rules import MULTI_RULES, SPORT_ORDER
from plan_multi.planners import BikePlanner, RunPlanner, SportPlanner, SwimPlanner, _planner_weeks
from plan_multi.cap import MultiPlan
from plan_multi.weeks import _week_json, merged_weeks, multi_acwr, multi_feasibility, multi_race_block, multi_summary
from plan_multi.checks import (
    _LONG_SHOWN,
    long_short_of_race,
    multi_long_said,
    quality_not_kept,
    quality_said,
    slot_unused,
)
from plan_multi.invariants import multi_invariants


def _volume_after_passes(mp: MultiPlan, p: SportPlanner) -> None:
    """pe.volume_after_passes for one sport's planner of a plan of several sports: its volume_capped warnings go on
    with the week's final numbers after the combined load cap's cuts and the edits (app test 6b)."""
    assert p.ctx is not None
    weeks = _planner_weeks(p)
    placed = pe.placed_of(p.sport, p.measure)

    def say(w: pe.Week) -> str:
        block = p.week_block(w)
        return f"{block['planned']} of {block['target']} {block['unit']}"

    pe.volume_after_passes(p.ctx.warnings, weeks, p.sport, placed, mp.before_edits.get(p.sport, {}), say, 1.0)
    if p.sport in _LONG_SHOWN:  # b_race_capped's held long run or ride, after the same passes
        pe.held_after_passes(p.ctx.warnings, weeks, p.sport, _LONG_SHOWN[p.sport], mp.before_long.get(p.sport, {}))


def long_held_warnings(mp: MultiPlan) -> List[Dict[str, Any]]:
    """D-long (owner's Claude-app test): each sport's long_held (pe.long_held) on its own weeks as planned, with
    the fixed limits of its long session: the run's (pe.run_long_limits), the ride's cap, twice a triathlon's
    bike leg and the longest recent ride, the swim's cap and the longest recent swim."""
    out: List[Dict[str, Any]] = []
    least = int(pe.RULES["long_held_weeks"])
    for sport in SPORT_ORDER:
        p = mp.planners.get(sport)
        if p is None:
            continue
        weeks = [w for w in _planner_weeks(p) if not w.history]
        if isinstance(p, RunPlanner):
            held = pe.long_held(
                weeks,
                "run",
                "km",
                lambda v: f"{pe.km(v)} km",
                p.measure,
                lambda w: float(w.target),
                pe.run_long_limits(p.run_ctx),
                least,
                100.0,
            )
            share = pe.long_share_warning(weeks, p.run_ctx)
            if share is not None:
                out.append(share)
        elif isinstance(p, BikePlanner):
            held = pr.bike_long_held(p.bp, weeks)
        elif isinstance(p, SwimPlanner):
            held = plan_swim.long_held(p.parts.ctx, p.parts.start, weeks)
        else:  # pragma: no cover (the three planners)
            held = None
        if held is not None:
            out.append(held)
    return out


def support_ramp(mp: MultiPlan) -> List[Dict[str, Any]]:
    """Rules v5 (C7): support_ramp for each supporting sport (planned beside another sport's race; a triathlon has
    none) whose biggest normal week's target is support_ramp_warn x its start or more: the sport builds to the
    ceiling of a race of its own while the race's sport builds too, and nothing said so (a half marathon with
    rides took the rides to about 1.6 x the rider's weekly time, an easy ride on every run day). Report only: the
    weeks do not change."""
    i = mp.inputs
    # a fitness plan (1.2.2) has no race and no supporting sport: each sport grows to the share of the hours the
    # athlete asked for, and the plan's own texts say so (assumption fitness_split, peak_capped, target_beyond_block)
    if i.sport == "tri" or i.goal != "race":
        return []
    out: List[Dict[str, Any]] = []
    race_noun = {"run": "runs", "bike": "rides", "swim": "swims"}[i.sport]
    for sport in SPORT_ORDER:
        p = mp.planners.get(sport)
        if p is None or sport == i.sport:
            continue
        basis = p.basis()
        start = float(basis.get("km0_m" if sport == "run" else "v0_s" if sport == "bike" else "v0_m") or 0.0)
        weeks = [w for w in p.weeks if w.kind == "normal" and not w.history]
        if start <= 0 or not weeks:
            continue
        top = max(weeks, key=lambda w: (p.target(w), -w.number))
        if p.target(top) < float(MULTI_RULES["support_ramp_warn"]) * start:
            continue
        noun = pe.CALENDAR_NOUN[sport]
        block = p.week_block(top)
        out.append(
            {
                "id": "support_ramp",
                "dates": [top.start.isoformat()],
                "detail": (
                    f"the {noun}s grow from {pe.calendar_volume_text(sport, start)} a week to {block['target']} "
                    f"{block['unit']} (week {top.number}), {round(p.target(top) / start, 1)} x your recent weeks, while the "
                    f"{race_noun} build to their own peak: a sport planned beside the race's own follows the rules of a "
                    f"race of its own. To keep your {noun}s as they are, leave {sport} out of plan_sports: the plan then "
                    f"works around the {noun}s on your calendar"
                ),
            }
        )
    return out


week_numbers_text = pe.week_numbers_text


def fewer_run_days(mp: MultiPlan) -> List[Dict[str, Any]]:
    """Rules v5 (owner's decision 4): fewer_run_days for a triathlon's normal and deload weeks whose easy runs,
    split over every free run day, would be under tri_easy_min_km and are fewer, longer runs of the same km
    (plan_engine._easy_run_count, Week.easy_runs_fewer). The long run, the quality run and a brick run are not
    its to change. Rules v7 (1.2.4): the same one warning also names the weeks of any kind whose easy runs only
    the easy minimum (easy_min_km) merges, a free run day left without a run (Week.easy_runs_merged, as a plan of
    runs' pe.run_split_warnings): G14's week 4, whose km fit no smaller number of runs under the easy cap, kept
    its two 5.8 km runs on five free run days and said nothing. Its text gives each rule its weeks when both
    occur; a plan with only decision 4's weeks keeps the text of rules v5 (a week of both rules is decision 4's:
    under the easy minimum is under tri_easy_min_km too)."""
    p = mp.planners.get("run")
    if not isinstance(p, RunPlanner):
        return []
    weeks = [w for w in p.weeks if (w.easy_runs_fewer or w.easy_runs_merged) and not w.history]
    if not weeks:
        return []
    longer = [w.number for w in weeks if w.easy_runs_fewer]
    merged = [w.number for w in weeks if not w.easy_runs_fewer]
    least = f"under {float(mp.rules['tri_easy_min_km']):g} km each"
    minimum = f"under the {float(mp.rules['easy_min_km']):g} km easy minimum"
    why = (
        least
        if not merged
        else minimum
        if not longer
        else (f"{least} ({week_numbers_text(longer)}) or {minimum} ({week_numbers_text(merged)})")
    )
    return [
        {
            "id": "fewer_run_days",
            "dates": [w.start.isoformat() for w in weeks],
            "detail": (
                f"{len(weeks)} week(s) plan fewer{', longer' if longer else ''} easy runs than their free run days would "
                f"hold ({week_numbers_text([w.number for w in weeks])}): split over every free run day the easy runs would "
                f"be {why}, so the same km are on fewer run days; the long run, a quality run and a brick run stay as they "
                f"are"
            ),
        }
    ]


def run_split(mp: MultiPlan) -> List[Dict[str, Any]]:
    """The run's fewer_run_days and easy_longer_than_long, read from its weeks after the coordinator's cuts. A
    triathlon's run: its own fewer_run_days (the fewer, longer runs and, rules v7, the runs the easy minimum
    merges; _cap_at_long_run keeps its easy runs at the long run), one warning. Rules v7 (1.2.4), a run on a week
    layout that is no triathlon's (a fitness plan's, a run beside another sport's race): a plan of runs' two
    (pe.run_split_warnings). G17's week 4 had a 6.6 km strides run beside a 6.4 km long run and its weeks of two
    runs on four run days said nothing."""
    p = mp.planners.get("run")
    if not isinstance(p, RunPlanner):
        return []
    if p.run_ctx.long_share_max is not None:
        return fewer_run_days(mp)
    return pe.run_split_warnings(p.weeks, p.run_ctx)


def blocked_runs(mp: MultiPlan) -> List[Dict[str, Any]]:
    """blocked_run_dropped (plan_engine.blocked_run_warning) for the runs of a plan of several sports."""
    p = mp.planners.get("run")
    return pe.blocked_run_warning(p.weeks) if isinstance(p, RunPlanner) else []


def default_long_day_moved(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """App test A (1.2.2): long_day_moved for a triathlon's long ride not on Saturday or long run not on Sunday
    when the athlete gave no day for it (those are the plan's own days: the long ride Saturday, the long run
    Sunday). A day the athlete gave is said from the week layout (build_combined, "the one asked"); a default was
    not, so week 1's long ride on a Sunday, its Saturday taken by the calendar, had no word. Read from the
    sessions as placed: a week without that long session says nothing here."""
    i = mp.inputs
    if i.sport != "tri":
        return _support_long_day_moved(mp, merged)
    usual: Dict[str, int] = {}
    if "bike" in mp.planners and i.long_ride_day is None:
        usual["bike"] = pr.DEFAULT_LONG_RIDE_DAY
    if "run" in mp.planners and i.long_run_day == 6:
        usual["run"] = 6
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        if sport not in usual:
            continue
        days: List[str] = []
        for w in merged:
            if w.history or w.kind == "week0":
                continue
            if sport == "bike" and i.brick_day is not None and w.start in mp.layout.brick_min:
                continue  # a brick week's long ride goes on brick_day, a day the athlete gave
            longs = [
                s
                for s in w.sessions
                if s.sport == sport and s.role == "long" and not s.history and not s.key.endswith("-brick")
            ]
            if longs and longs[0].date.weekday() != usual[sport]:
                days.append(w.start.isoformat())
        if days:
            out.append(
                {
                    "id": "long_day_moved",
                    "dates": days,
                    "detail": (
                        f"{len(days)} week(s) have the long {sport} session on another day than its usual one "
                        f"({pe.WEEKDAYS[usual[sport]]}): no week layout fit it there with one hard session a day and the "
                        f"hard-day spacing, or the day is not open that week"
                    ),
                }
            )
    return out


LONG_NOUN = {"run": "long run", "bike": "long ride", "swim": "long swim"}


def _support_long_day_moved(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """1.2.3 app test: default_long_day_moved for a plan of several sports that is no triathlon. A supporting
    sport's long session with no day given (the long ride's usual day Saturday, the long run's and the long
    swim's Sunday) on another day is said, with why: a race plan keeps its long sessions a day apart, so a half
    marathon's long ride is on Tuesday or Thursday beside Sunday's long run, and nothing said so. Not a sport
    whose usual day is the race's (or the fitness plan's lead) sport's own long day, which it never takes, nor a
    week whose usual day is no day of that sport; a week without that long session says nothing. No session
    changes."""
    i = mp.inputs
    usual: Dict[str, int] = {}
    if "bike" in mp.planners and i.long_ride_day is None:
        usual["bike"] = pr.DEFAULT_LONG_RIDE_DAY
    if "run" in mp.planners and i.long_run_day == 6:
        usual["run"] = 6
    if "swim" in mp.planners and i.long_swim_day == 6:
        usual["swim"] = 6
    own_day = mp.layout._preferred_long_day(i.sport) if i.sport in mp.planners else None
    race = i.goal != "fitness"
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        day = usual.get(sport)
        if day is None or sport == i.sport or day == own_day:
            continue
        beside: List[str] = []  # the usual day next to another sport's long session (a race plan's spacing)
        other: List[str] = []
        near_sports: Set[str] = set()
        for w in merged:
            if w.history or w.kind == "week0" or day not in mp.layout._allowed_days(sport, w.start):
                continue
            longs = [s for s in w.sessions if s.role == "long" and not s.history and not s.key.endswith("-brick")]
            mine = [s for s in longs if s.sport == sport]
            if not mine or mine[0].date.weekday() == day:
                continue
            near = {s.sport for s in longs if s.sport != sport and abs(s.date.weekday() - day) == 1}
            near_sports |= near if race else set()
            (beside if race and near else other).append(w.start.isoformat())
        if beside or other:
            out.append(_support_moved_warning(sport, day, beside, other, near_sports))
    return out


def _support_moved_warning(sport: str, day: int, beside: List[str], other: List[str], near: Set[str]) -> Dict[str, Any]:
    """_support_long_day_moved's warning for `sport` (its usual weekday `day`): the weeks `beside` (that day next
    to the long session of a sport of `near`) and `other`."""
    name, noun = pe.WEEKDAYS[day], LONG_NOUN[sport]
    apart = "a race plan keeps its long sessions a day apart, and that day is next to the week's " + " or ".join(
        LONG_NOUN.get(s, f"long {s} session") for s in SPORT_ORDER if s in near
    )
    generic = (
        "no week layout fit it there with one hard session a day and the hard-day spacing, or the day is "
        "not open that week"
    )
    if beside and other:
        why = f"in {len(beside)} of them {apart}; in the others {generic}"
    else:
        why = apart if beside else generic
    days = sorted(beside + other)
    return {
        "id": "long_day_moved",
        "dates": days,
        "detail": (f"{len(days)} week(s) have the {noun} on another day than its usual one ({name}): {why}"),
    }


def brick_held(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """D-brick (owner's Claude-app test, 2d): a triathlon whose brick run never reaches its peak (45 min for a
    70.3 and a full, else 30: plan_tri.brick_cap) has the warning brick_held, with the brick weeks it had and how
    the brick run grows. None to say: [] (no preset, no ride or run planned, or the peak reached)."""
    rp = mp.planners.get("run")
    if mp.preset is None or "bike" not in mp.planners or not isinstance(rp, RunPlanner):
        return []
    peak = plan_tri.brick_cap("peak", mp.preset)
    runs = [(w, s) for w in merged if not w.history for s in w.sessions if s.key.endswith("-brick")]
    reached = max((float(pe.session_seconds(s, rp.run_ctx.paces) or 0.0) / 60.0 for _w, s in runs), default=0.0)
    if reached >= peak - 0.5:
        return []
    phases = [w.phase for w, _s in runs]
    long_ = peak > int(plan_tri.RULES["triathlon"]["brick"]["build_max_min"])
    how = (
        "15 min, +5 a brick week to 30, then +5 every other build week and each peak week to 45"
        if long_
        else "15 min, +5 a brick week to 30"
    )
    return [
        {
            "id": "brick_held",
            "dates": [w.start.isoformat() for w, _s in runs],
            "detail": (
                f"the brick run reaches {int(round(reached))} min, not the {peak} min of {pe.a_an(mp.preset)}'s peak: the "
                f"plan has {phases.count('build')} build and {phases.count('peak')} peak week(s) with a brick ({how}; a brick needs "
                f"a build or peak week, the long ride and the long run, and a day the week layout fits it on)"
                if runs
                else f"the plan has no brick: a brick needs a build or peak week, the long ride and the long run, and a day the "
                f"week layout fits it on ({how}, up to {peak} min)"
            ),
        }
    ]


def plan_said(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The plan-wide checks that read the answer's warnings: quality_said, long_said, slot_unused."""
    return [
        quality_said(mp, merged, warnings),
        multi_long_said(mp, merged, warnings),
        slot_unused(mp, merged, warnings),
    ]


def multi_answer(mp: MultiPlan, anchored: bool, born: Optional[dt.date]) -> Dict[str, Any]:
    inputs, snap = mp.inputs, mp.snap
    merged = merged_weeks(mp)
    for p in mp.planners.values():
        if p.ctx is not None:
            _volume_after_passes(mp, p)
            mp.warnings.extend(w for w in p.ctx.warnings if w["id"] != "acwr_not_enforced")
            mp.missing.extend(p.ctx.missing)
    bike_p, swim_p = mp.planners.get("bike"), mp.planners.get("swim")
    if isinstance(bike_p, BikePlanner):
        mp.assumptions += [a for a in bike_p.bp.assumptions if inputs.sport == "bike"]
    if isinstance(swim_p, SwimPlanner):
        mp.assumptions += swim_p.parts.assumptions
    acwr = multi_acwr(mp)
    week_list = [_week_json(mp, w) for w in merged]
    if inputs.sport == "tri":
        est = next((a for a in mp.assumptions if a["id"] == "race_estimate"), None)
        pe.race_sessions_json(week_list, merged, inputs, mp.model, mp.rules, est["minutes"] if est else None, None)
    else:
        run_p = mp.planners.get("run")
        pe.race_sessions_json(
            week_list,
            merged,
            inputs,
            mp.model,
            mp.rules,
            pe.run_race_minutes(inputs, snap, run_p.run_ctx.rules)
            if inputs.sport == "run" and isinstance(run_p, RunPlanner)
            else None,
        )
    echo = inputs.echo()
    summ = multi_summary(mp, merged)
    feas = multi_feasibility(mp, len([w for w in merged if w.kind != "week0"]), summ["by_sport"])
    pe.note_missing_load(mp.model, mp.missing)
    first_ctx = next(p.ctx for p in mp.planners.values() if p.ctx is not None)
    # the overrides the coordinator applied, in order (plan_tools stores only these: _check ctx)
    first_ctx.applied_overrides = list(mp.applied_overrides)
    basis = {
        "born": (first_ctx.born or snap.today).isoformat(),
        "sport": inputs.sport,
        "by_sport": {s: p.basis() for s, p in mp.planners.items()},
    }
    starts = {sport: (p.basis()) for sport, p in mp.planners.items()}
    start: Dict[str, Any] = {}
    if "run" in starts:
        start["km0"] = pe.km(starts["run"]["km0_m"])
    if "bike" in starts:
        start["bike_min0"] = pb.minutes(mp.planners["bike"].bp.v0_recorded)  # type: ignore[attr-defined]
        start["ftp_w"] = snap.ftp_w
    if "swim" in starts:
        start["swim_m0"] = int(round(float(starts["swim"]["v0_raw_m"])))
    plan: Dict[str, Any] = {
        "kind": "training_plan",
        "rules_version": pe.RULES_VERSION,
        "race": multi_race_block(mp),
        "b_races": pe.b_races_answer(mp.windows),
        "start": start,
        "summary": summ,
        "weeks": week_list,
        "warnings": [],
        "feasibility": feas,
        "missing": sorted(set(mp.missing)),
        "assumptions": mp.assumptions,
        "overrides": {"applied": list(mp.applied), "refused": list(mp.refused)},
        "acwr": acwr,
        "inputs": echo,
        # app test 7e: the quality sessions a week each sport plans from (the layout's count), beside the inputs
        # echo, whose quality_per_week is the run plan's default 2 where a triathlon's preset resolves 1
        "quality_resolved": {
            sport: int(mp.layout.quality.get(sport, 0)) for sport in SPORT_ORDER if sport in mp.planners
        },
        "content_hash": pe.content_hash(pe.RULES_VERSION, echo, week_list),
        "_check": {
            "weeks": merged,
            "ctx": first_ctx,
            "multi": mp,
            "basis": basis,
            "invariants": lambda _plan, _rules, _as_built: (
                multi_invariants(mp, merged) + plan_said(mp, merged, _plan["warnings"])
            ),
        },
    }
    mp.warnings.extend(
        quality_not_kept(mp, merged, mp.warnings)
        + long_short_of_race(mp, merged)
        + long_held_warnings(mp)
        + brick_held(mp, merged)
        + support_ramp(mp)
        + default_long_day_moved(mp, merged)
        + run_split(mp)
        + blocked_runs(mp)
        + pe.calendar_warnings(snap.fixed, merged, inputs, mp.windows, snap.today)
    )
    pe.drop_unused_band_warnings(merged, mp.warnings)
    plan["warnings"] = pe._dedupe(mp.warnings)
    inv = [
        {k: v for k, v in x.items() if k != "problems"}
        for x in multi_invariants(mp, merged) + plan_said(mp, merged, plan["warnings"])
    ]
    plan["invariants"] = pe.invariants_answer(inv)
    plan["what_if"] = []
    del anchored, born
    return plan
