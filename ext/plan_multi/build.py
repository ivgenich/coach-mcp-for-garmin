"""Building a multisport plan: build_combined and _build_combined (moved whole)."""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_swim
import plan_tri

from plan_multi.rules import (
    MULTI_RULES,
    PLACE_ORDER,
    QUALITY_OF,
    _run_speed,
    _swim_pace,
    resolved_quality,
    sub_inputs,
    tri_legs,
    tri_preset_of,
)
from plan_multi.layout import MultiLayout, lay_out_weeks
from plan_multi.planners import (
    BikePlanner,
    RunPlanner,
    SportPlanner,
    SwimPlanner,
    _brick_session,
    _own_fixed,
    _run_rules,
)
from plan_multi.cap import MultiPlan
from plan_multi.facts import (
    TRI_EASY_PASSES,
    _caps_cost_volume,
    _fewer_weeks_the_cap_cut,
    _flat_swim_weeks,
    _history_hours,
    _layout_warnings,
    _recent_hours,
    _recount_given_reduced,
    _ride_hard_counts,
    _ride_short,
    _run_hard_counts,
    _run_room,
    _run_snapshot,
    _small_ride_weeks,
    _soft_swim_weeks,
    _stored_soft_swims,
    _swim_hard_counts,
    _technique_swim_weeks,
)
from plan_multi.answers import multi_answer
from plan_multi.overrides import apply_overrides


def build_combined(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any] = pe.RULES,
    *,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
    ride_caps: bool = True,
) -> Dict[str, Any]:
    """A multisport plan (combined(inputs)) as a JSON-ready dict, plan_engine.build_plan's keys; "_check" holds
    the MultiPlan the checks read (_build_combined builds it). Rules v5 (owner's decision 4): a triathlon whose
    weeks of fewer, longer easy runs (plan_engine._easy_run_count) the load cap cuts, or the week after them, is
    built again with those weeks' shorter runs (rules "tri_easy_keep": their week starts), so the longer runs
    never cost a week km the shorter ones kept; after TRI_EASY_PASSES such passes, with every week's."""
    plan = _build_combined(inputs, snap, rules, born=born, history=history, ride_caps=ride_caps)
    kept: Set[Any] = set(rules.get("tri_easy_keep") or ())
    for n in range(TRI_EASY_PASSES + 1):
        again = _fewer_weeks_the_cap_cut(plan) if inputs.sport == "tri" else set()
        if not again:
            break
        kept = kept | again if n < TRI_EASY_PASSES else {"all"}
        plan = _build_combined(
            inputs, snap, {**rules, "tri_easy_keep": frozenset(kept)}, born=born, history=history, ride_caps=ride_caps
        )
    return plan


def _partial_out(layout: Any, planners: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """long_dropped and quality_reduced for a rebuild's current week in which a sport has no day left after today
    (MultiLayout.partial_out_long, partial_out_reduced), unless a long or quality session up to today, kept from
    the stored plan, already stands in the week; for build_combined."""
    out: List[Dict[str, Any]] = []
    for book, wid, roles, text in (
        (layout.partial_out_long, "long_dropped", None, "this week has no long {s} session"),
        (layout.partial_out_reduced, "quality_reduced", QUALITY_OF, "this week plans no {s} quality session"),
    ):
        for sport, days in sorted(book.items()):
            p = planners.get(sport)
            kinds = roles[sport] if roles is not None else ("long",)
            has = {
                w.start.isoformat()
                for w in (p.weeks if p is not None else ())
                if any(s.role in kinds and s.sport == sport for s in w.sessions)
            }
            left = [d for d in days if d not in has]
            if left:
                out.append(
                    {
                        "id": wid,
                        "dates": left,
                        "detail": (text.format(s=sport) + f": no {sport} day of the week is left after today"),
                    }
                )
    return out


def _support_long_dropped(layout: Any) -> List[Dict[str, Any]]:
    """long_dropped for the weeks a sport's long session yielded to the sport laid out first (the race's own; a
    fitness plan's first of run, bike, swim), for build_combined."""
    out: List[Dict[str, Any]] = []
    for sport, days in sorted(layout.support_long_dropped.items()):
        lead = pe.CALENDAR_NOUN.get(layout.inputs.sport, layout.inputs.sport)
        out.append(
            {
                "id": "long_dropped",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) without a long {sport} session: a supporting sport's long session yields first, "
                    f"so the race's own sport keeps its long session and as many quality sessions as fit (one hard session "
                    f"a day and the hard-day spacing)"
                    if layout.inputs.goal == "race"
                    # 1.2.2 review: a fitness plan has no race and no supporting sport, only an order (run, bike, swim)
                    else f"{len(days)} week(s) without a long {sport} session: the {lead}s are laid out first (the plan's order: "
                    f"run, bike, swim) and keep their long session and as many quality sessions as fit, so the long "
                    f"{sport} session yields (one hard session a day and the hard-day spacing)"
                ),
            }
        )
    return out


def _build_combined(
    inputs: pe.PlanInputs,
    snap: pe.Snapshot,
    rules: Mapping[str, Any] = pe.RULES,
    *,
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
    ride_caps: bool = True,
) -> Dict[str, Any]:
    """build_combined's one build. history (a rebuild's stored version): only which of its weeks up to today
    swam no hard swim (_stored_soft_swims), for the turns' replay; the plan keeps its week grid only.
    ride_caps False: no quality-ride slot is capped (the N1 loop below); the plan with caps is checked against
    that one and gives way to it when the caps cost a sport its planned volume (_caps_cost_volume)."""
    today = snap.today
    preset_name = tri_preset_of(inputs, snap) if inputs.sport == "tri" else None
    quality = resolved_quality(inputs, preset_name)
    first = pe.week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= pe.monday(today)
    grid, windows, sk_warn = pe.skeleton(inputs, today, rules, first=first if anchored else None)
    past_grid: List[pe.Week] = []
    if anchored:
        past_grid = [w for w in grid if w.end <= today]
        grid = [w for w in grid if w.end > today]
    # 1.2: each sport's own week grid and B windows (only the B races that shape it, D5): its planner builds the
    # same skeleton from its sub_inputs; without B races every sport's grid is this grid
    sport_weeks: Dict[str, List[pe.Week]] = {}
    for sp in inputs.sports:
        own_grid = grid
        if inputs.b_races:
            own_grid, _w, _x = pe.skeleton(
                sub_inputs(inputs, sp, quality), today, rules, first=first if anchored else None
            )
            own_grid = [w for w in own_grid if not anchored or w.end > today]
        sport_weeks[sp] = own_grid
    opens_after = today if anchored else max(today, pe.week1_start(today) - dt.timedelta(days=1))
    no_long: List[str] = []
    if "swim" in inputs.sports:
        sub = sub_inputs(inputs, "swim", quality)
        sr = plan_swim.swim_rules(rules)
        # L2: a supporting swim's cap is never under long_min_m (support_long_cap_m); a leg or swim race's is
        if inputs.sport in ("swim", "tri") and min(
            float(sub.race_m) * float(sr["long_of_race"]), float(sr["long_max_m"]), float(sub.max_long_swim_m)
        ) < float(sr["long_min_m"]):
            no_long.append("swim")
    hard_counts: Dict[str, Dict[dt.date, int]] = {}
    several = len(inputs.sports) > 1 or inputs.goal != "race"  # 1.2.2: a fitness plan of one sport too
    if several or inputs.sport == "tri":  # 5.1: the slots each sport's own kinds fill
        for sp, count in (("run", _run_hard_counts), ("bike", _ride_hard_counts), ("swim", _swim_hard_counts)):
            if sp in inputs.sports:
                hard_counts[sp] = count(inputs, snap, quality, rules, first if anchored else None)
    run_hard = hard_counts.get("run") if several else None
    soft = {"run": {d for d, n in run_hard.items() if n == 0}} if run_hard is not None else {}
    soft_q = (
        {
            "swim": _soft_swim_weeks(
                inputs,
                snap,
                quality,
                rules,
                first if anchored else None,
                preset_name,
                tuple(s for s in plan_tri.TRI_SPORTS if s in inputs.sports),
            )
        }
        if "swim" in inputs.sports and len(inputs.sports) > 1
        else {}
    )
    technique = (
        {"swim": _technique_swim_weeks(inputs, snap, quality, rules, first if anchored else None)}
        if "swim" in soft_q
        else {}
    )
    if "swim" in soft_q and anchored and history is not None:
        soft_q["swim"] |= _stored_soft_swims(history, today)
    warnings: List[Dict[str, Any]] = list(sk_warn)
    assumptions: List[Dict[str, Any]] = []
    split: Optional[plan_tri.PeakSplit] = None
    if preset_name is not None:
        legs = tri_legs(inputs)
        bike_v = pb.ride_speed(snap)
        run_v = _run_speed(snap)
        est = plan_tri.race_estimate(
            legs,
            _swim_pace(snap),
            pe.MetersPerSecond(bike_v) if bike_v else None,
            pe.MetersPerSecond(run_v) if run_v else None,
        )
        assumptions.append(
            {
                "id": "race_estimate",
                "minutes": int(round(float(est.total_s) / 60.0)),
                "detail": plan_tri.estimate_text(legs, est),
            }
        )
        if inputs.legs_m is not None:
            assumptions.append(
                {
                    "id": "tri_preset",
                    "detail": f"custom legs follow the {preset_name} preset's rules "
                    f"(the nearest by estimated race time)",
                }
            )
        split = plan_tri.split_peak(
            preset_name,
            _history_hours(snap, rules),
            float(MULTI_RULES["peak_ceiling"]),
            tuple(s for s in plan_tri.TRI_SPORTS if s in inputs.sports),
            _swim_pace(snap),
            pe.MetersPerSecond(run_v) if run_v else None,
        )

    def lay_out() -> MultiLayout:
        """The week layouts with the soft swim weeks known so far (soft_q), the preset's caps set."""
        out = lay_out_weeks(
            lambda free: MultiLayout(
                inputs,
                snap,
                grid,
                quality,
                preset_name,
                opens_after,
                no_long,
                sport_weeks=sport_weeks,
                windows={s: pe.windows_for(windows, s) for s in inputs.sports},
                b_races=[bw.race for bw in windows],
                soft_weeks=soft,
                soft_quality=soft_q,
                technique_weeks=technique,
                quality_cap={"bike": ride_cap} if ride_cap else None,
                hard_counts=hard_counts,
                free_weeks=free,
                past=past_grid,
                first_opens=max(min(born, today), first - dt.timedelta(days=1))
                if born is not None and first is not None and anchored
                else None,
            )
        )
        if split is not None and preset_name is not None:
            # 1.2.0 live test B4: a plan truly capped by the preset says so (the athlete's recent weeks already
            # at the preset's peak week or over it, so each sport's share holds about its start)
            recent = _recent_hours(snap, rules, tuple(split.hours))
            over = (
                f", a peak week no bigger than your recent weeks, about {round(recent, 1)} h of the planned sports"
                if recent >= split.total_hours - 0.05
                else ""
            )
            out.share_held = {sport for sport in split.hours if split.limited_by.get(sport) == "share"}
            for sport, hours in split.hours.items():
                out.ceiling_notes[sport] = (
                    f"the {preset_name} preset's {sport} share of its peak week ({round(hours, 1)} h of "
                    f"{round(split.total_hours, 1)} h{over})"
                    if split.limited_by.get(sport) == "share"
                    else f"{MULTI_RULES['peak_ceiling']} x the biggest {sport} week of the last {rules['history_weeks']} "
                    f"({round(hours, 1)} h)"
                )
            if split.bike_s is not None and split.bike_s > 0:
                out.ceilings["bike"] = float(split.bike_s)
            if split.swim_m is not None and split.swim_m > 0:
                out.ceilings["swim"] = float(split.swim_m)
            if split.run_m is not None and split.run_m > 0:
                out.ceilings["run"] = float(split.run_m)
            out.long_caps["bike"] = float(MULTI_RULES["tri_long_ride_s"][preset_name])
            out.set_ramp(list(past_grid) + list(grid))
        elif "bike" in inputs.sports and inputs.sport != "bike":
            out.long_caps["bike"] = float(MULTI_RULES["support_long_ride_s"])
        if rules.get("fitness") is not None:  # 1.2.2: a fitness plan's ceilings, each sport's share of the target
            import plan_fitness

            plan_fitness.set_ceilings(out, rules, list(past_grid) + list(grid))
        return out

    classes = {"run": RunPlanner, "bike": BikePlanner, "swim": SwimPlanner}

    def new_planners() -> Dict[str, SportPlanner]:
        return {s: classes[s](sub_inputs(inputs, s, quality), snap, rules) for s in PLACE_ORDER if s in inputs.sports}

    # V2-1 (1.2.0 final review): whether a quality swim is hard is first judged on the swim's peak (soft_q), but
    # the swim planner sizes its sets on the metres it places, which a few swim days can hold well under that
    # peak: a swim that won a turn then swam a technique swim, and the run lost its threshold session for
    # nothing. The swims go first (PLACE_ORDER), so they are placed on the layout right away; a normal week whose
    # swim slot placed no hard swim is soft from then on and the weeks are laid out again (each round only adds
    # weeks, so it ends)
    # owner's second live test (N1): the same for a quality ride the bike planner finds too small for its slot
    # (an easy ride on a hard day of the layout): once the swims hold, the rides are placed on the layout as the
    # loop below places them, and a normal week whose rides placed fewer quality rides than its slots has the
    # slots it filled from then on (ride_cap), so the day it could not fill goes back to the run's or the
    # swim's quality session. A week where no other sport's quality session takes that day keeps its slot (the
    # day stays the rides', for an easy ride, as before). Each week is capped at most once per placed count and
    # given back at most once, so it ends. A cap or a slot given back moves the week's hard days, and so the
    # hard-day spacing the next week's layout starts from: where that leaves a later week no layout, the caps go
    # back to those of the last layout that held (good) and stay so (frozen), instead of failing a plan the
    # first layout fit (fuzz, after N1: a triathlon week given back its second quality ride after the week
    # before moved its long swim onto Sunday)
    planners = new_planners()
    swims_placed = False
    ride_cap: Dict[dt.date, int] = {}
    ride_slots: Dict[dt.date, int] = {}  # the slots the first layout gave the weeks ride_cap holds
    ride_kept: Set[dt.date] = set()  # weeks whose cap gave no other sport a quality session
    pending: Dict[dt.date, int] = {}  # weeks capped last round: the other sports' quality slots before
    short_before: Dict[dt.date, float] = {}  # capped weeks: their ride time short of target before the cap
    good: Optional[Tuple[Dict[dt.date, int], Dict[dt.date, int], Set[dt.date]]] = None
    frozen = False

    def others(lay: MultiLayout, start: dt.date) -> int:
        return sum(int(n) for sp, n in lay.week_quality.get(start, {}).items() if sp != "bike")

    while True:
        try:
            layout = lay_out()
        except pe.PlanError:
            if good is None:  # no cap changed since a layout held: the plan fails as it did before N1
                raise
            cap, slots, kept = good
            good = None
            ride_cap.clear()
            ride_cap.update(cap)
            ride_slots.clear()
            ride_slots.update(slots)
            ride_kept.clear()
            ride_kept.update(kept)
            frozen = True
            pending = {}
            short_before = {}
            planners = new_planners()
            swims_placed = False
            continue
        if "run" in planners and len(planners) > 1:
            _run_room(layout, grid, planners["run"].inputs, snap, rules)
        useless = [d for d, before in pending.items() if others(layout, d) <= before]
        pending = {}
        if useless:
            good = (dict(ride_cap), dict(ride_slots), set(ride_kept))
            for d in useless:
                ride_cap.pop(d, None)
                ride_slots.pop(d, None)
                ride_kept.add(d)
            planners = new_planners()
            swims_placed = False
            continue
        swim_p = planners.get("swim")
        if swim_p is not None and "swim" in soft_q:
            swim_p.plan(layout, snap, born)
            swims_placed = True
            flat = _flat_swim_weeks(layout, swim_p) - soft_q["swim"]
            if flat:
                soft_q["swim"] |= flat
                planners = new_planners()
                swims_placed = False
                continue
        bike_p = planners.get("bike")
        if (
            bike_p is None
            or len(planners) < 2
            or frozen
            or not ride_caps
            or not any(q.get("bike") for q in layout.week_quality.values())
        ):
            break
        taken, done = copy.deepcopy(layout.taken), set(layout.done)
        probe: List[pe.FixedSession] = []
        if swims_placed and swim_p is not None:
            mine_swims = [s for s in swim_p.sessions() if s.role not in ("race", "b_race")]
            layout.record("swim", mine_swims)
            probe = _own_fixed(mine_swims, swim_p.minutes)
        bike_p.plan(layout, dataclasses.replace(snap, fixed=tuple(snap.fixed) + tuple(probe)), born)
        layout.taken, layout.done = taken, done
        # re-review of N1: a cap that leaves the week's rides short of what they rode with the slot (the freed
        # day was the rides' only room for their easy ride) is given back too: each week grows from what was
        # planned, so the lost easy ride stalled the whole bike build
        short_now = _ride_short(bike_p)
        costly = [
            d
            for d, before in short_before.items()
            if d in ride_cap and short_now.get(d, before) > before + 0.5 * float(pb.RULES["easy_min_s"])
        ]
        if costly:
            good = (dict(ride_cap), dict(ride_slots), set(ride_kept))
            for d in costly:
                ride_cap.pop(d, None)
                ride_slots.pop(d, None)
                short_before.pop(d, None)
                ride_kept.add(d)
            planners = new_planners()
            swims_placed = False
            continue
        too_small = {
            d: n for d, n in _small_ride_weeks(layout, bike_p).items() if d not in ride_kept and n < ride_cap.get(d, 99)
        }
        if not too_small:
            break
        good = (dict(ride_cap), dict(ride_slots), set(ride_kept))
        for d, n in too_small.items():
            pending[d] = others(layout, d)
            short_before.setdefault(d, short_now.get(d, 0.0))
            ride_slots.setdefault(d, int(layout.week_quality[d]["bike"]))
            ride_cap[d] = n
        planners = new_planners()
        swims_placed = False
    layout.size_capped["bike"] = dict(ride_slots)
    if ride_slots:
        warnings.append(
            {
                "id": "quality_too_small",
                "dates": sorted(d.isoformat() for d in ride_slots),
                "detail": (
                    f"{len(ride_slots)} week(s) plan fewer quality rides than their week layout first gave them: the "
                    f"week's ride time is too small for its long ride and another quality ride (it would be an easy ride), "
                    f"so that day is no hard day and the other sports' quality sessions may take it"
                ),
            }
        )
    for sport, days in sorted(layout.long_dropped.items()):
        warnings.append(
            {
                "id": "long_dropped",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) without a long {sport} session: with the calendar's sessions no week layout fit "
                    f"one"
                ),
            }
        )
    for sport, days in sorted(layout.b_long_dropped.items()):
        warnings.append(
            {
                "id": "long_dropped",
                "dates": days,
                "detail": (
                    f"{len(days)} B race week(s) without a long {sport} session: no day outside the B race's days fit one "
                    f"with one hard session a day and the hard-day spacing"
                ),
            }
        )
    for sport, days in sorted(layout.partial_long_dropped.items()):
        warnings.append(
            {
                "id": "long_dropped",
                "dates": days,
                "detail": (
                    f"this week has no long {sport} session: the days left after today hold no day for it with one hard "
                    f"session a day and the hard-day spacing"
                ),
            }
        )
    warnings.extend(_partial_out(layout, planners))
    for sport, days in sorted(layout.partial_reduced.items()):
        warnings.append(
            {
                "id": "quality_reduced",
                "dates": days,
                "detail": (
                    f"this week plans fewer {sport} quality sessions: the days left after today hold no day for them "
                    f"with one hard session a day and the hard-day spacing"
                ),
            }
        )
    for sport, days in sorted(layout.blocked_long_dropped.items()):
        warnings.append(
            {
                "id": "long_dropped",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) with blocked dates without a long {sport} session: the days left hold no day for "
                    f"it with one hard session a day and the hard-day spacing"
                ),
            }
        )
    for sport, days in sorted(layout.blocked_reduced.items()):
        warnings.append(
            {
                "id": "quality_reduced",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) with blocked dates plan fewer {sport} quality sessions: the days left hold no "
                    f"day for them with one hard session a day and the hard-day spacing"
                ),
            }
        )
    for sport, days in sorted(layout.blocked_out_long.items()):
        warnings.append(
            {
                "id": "long_dropped",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) without a long {sport} session: every {sport} day of the week is a blocked date"
                ),
            }
        )
    for sport, days in sorted(layout.blocked_out_reduced.items()):
        warnings.append(
            {
                "id": "quality_reduced",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) without {pe.a_an(sport)} quality session: every {sport} day of the week is a blocked "
                    f"date"
                ),
            }
        )
    warnings.extend(_support_long_dropped(layout))
    for sport, days in sorted(layout.tight_long_dropped.items()):
        warnings.append(
            {
                "id": "long_dropped",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) without a long {sport} session: on the plan's days no week layout fit every long "
                    f"session with one hard session a day and the hard-day spacing"
                ),
            }
        )
    for sport, days in sorted(layout.moved.items()):
        warnings.append(
            {
                "id": "long_day_moved",
                "dates": days,
                "detail": (
                    f"{len(days)} week(s) have the long {sport} session on another day than the one asked: no week layout "
                    f"fit it there with one hard session a day and the hard-day spacing"
                ),
            }
        )
    warnings.extend(_layout_warnings(layout, inputs))
    mp = MultiPlan(inputs, snap, rules, planners, layout, preset_name)
    mp.warnings, mp.assumptions = warnings, assumptions
    mp.windows, mp.grid = list(windows), list(grid)
    own: List[pe.FixedSession] = []
    for sport, p in planners.items():
        cur = dataclasses.replace(snap, fixed=tuple(snap.fixed) + tuple(own))
        if sport == "run":
            cur = _run_snapshot(cur, _run_rules(rules), warnings)
        if not (sport == "swim" and swims_placed):  # the swims, first, are placed on this layout already
            p.plan(layout, cur, born)
        mine = [s for s in p.sessions() if s.role not in ("race", "b_race")]
        layout.record(sport, mine)
        own += _own_fixed(mine, p.minutes)
        if sport == "bike" and layout.brick_min:
            for start, minutes in sorted(layout.brick_min.items()):
                lay = layout.layouts[start]
                day = start + dt.timedelta(days=int(lay.brick_day or 0))
                # the run off the week's long ride only: a ride rule 7 made easy (after a B race) takes none, as
                # its day's pair with the long run (long_pair) holds only for the long ride
                if any(s.date == day and s.sport == "bike" and s.role == "long" for s in mine):
                    mp.bricks.append(_brick_session(day, minutes))
            layout.record("brick", [])
            for b in mp.bricks:
                layout.taken.setdefault(b.date, {})["run"] = 1
            own += _own_fixed(mp.bricks, lambda s: float(pb.ride_seconds(s)) / 60.0)
        _check_grid(grid, p.weeks)
    _recount_given_reduced(layout, planners)
    _take_race(mp)
    # 1.2: one session per B race (each planner it shapes placed its own; the merged weeks show this one)
    week_days = {d for p in planners.values() for w in p.weeks if not w.history for d in w.days()}
    mp.b_sessions = [
        pe.Session(pe.session_key(bw.race.date, "b"), bw.race.date, "b_race", pe.Meters(0.0), (), bw.race.kind)
        for bw in windows
        if bw.race.date in week_days
    ]
    # the brick runs' km at the run planner's easy pace
    run_p = planners.get("run")
    for b in mp.bricks:
        speed = run_p.run_ctx.paces.mid("easy") if isinstance(run_p, RunPlanner) else None
        b.distance = pe.Meters(round(float(speed or pe.FALLBACK_JOG_MPS) * pb.ride_seconds(b), 0))
    if mp.bricks and not (isinstance(run_p, RunPlanner) and run_p.run_ctx.paces.mid("easy")):
        assumptions.append(brick_pace_assumption())  # 1.2.0 app test: a fallback speed is named
    # rule 12 over every sport
    first_p = next(iter(planners.values()))
    assert first_p.ctx is not None
    mp.model = pe.load_model(snap, first_p.ctx, "multi")
    for sport in planners:
        if mp.model.lpm and sport not in mp.model.lpm and "all" in mp.model.lpm:
            warnings.append(
                {
                    "id": "load_rate_fallback",
                    "dates": [],
                    "detail": (
                        f"no recorded {sport} with a Garmin training load: planned {sport} sessions count at the all-sport "
                        f"load per minute"
                    ),
                }
            )
    mp.combined_cap(grid)
    if inputs.overrides:
        apply_overrides(mp)
    run_p = planners.get("run")
    if isinstance(run_p, RunPlanner) and run_p.run_ctx.windows:
        pe.b_notes(run_p.weeks, run_p.run_ctx)  # rule 7's notes after a half-distance triathlon B race
    answer = multi_answer(mp, anchored, born)
    if ride_slots:
        # re-review of N1: a cap moves the week's hard days, and the other sports' planners can lose volume to
        # the new layout (a run whose long run moved left the week's easy run under its minimum, and each week
        # grows from what was planned: a bike race's runs fell from 310 to 115 km). The caps stay only when they
        # cost no sport its volume (_caps_cost_volume)
        plain = _build_combined(inputs, snap, rules, born=born, history=history, ride_caps=False)
        if _caps_cost_volume(answer, plain):
            return plain
    return answer


def _take_race(mp: "MultiPlan") -> None:
    """The race (mp.race): the race sport's own session; a triathlon's one session of every leg. The other
    planners' race sessions leave their weeks."""
    inputs = mp.inputs
    for sport, p in mp.planners.items():
        for w in p.weeks:
            races = [s for s in w.sessions if s.role == "race"]
            for s in races:
                if inputs.sport == "tri" or sport != inputs.sport:
                    w.sessions.remove(s)
                else:
                    mp.race = s
    if inputs.sport == "tri":
        legs = tri_legs(inputs)
        d = inputs.race_date
        steps = (
            pe.Step("interval", "distance", float(legs.swim_m), "race"),
            pe.Step("interval", "distance", float(legs.bike_m), "race"),
            pe.Step("interval", "distance", float(legs.run_m), "race"),
        )
        mp.race = pe.Session(
            pe.session_key(d, "race"),
            d,
            "race",
            pe.Meters(float(legs.swim_m) + float(legs.bike_m) + float(legs.run_m)),
            steps,
            sport="tri",
        )


def brick_pace_assumption() -> Dict[str, Any]:
    """The assumption a plan whose brick runs' km come from the fallback jog pace (no easy band: no lactate
    threshold speed) carries, naming that pace."""
    return {
        "id": "brick_pace_assumed",
        "detail": f"brick runs' km at {pe.pace_text(float(pe.FALLBACK_JOG_MPS))}/km, "
        f"an assumed pace (no lactate threshold speed for a run pace band)",
    }


def _check_grid(grid: Sequence[pe.Week], weeks: Sequence[pe.Week]) -> None:
    starts = [w.start for w in weeks if w.kind != "week0"]
    want = [w.start for w in grid if w.kind != "week0"]
    if starts != want:  # pragma: no cover - every planner builds the same skeleton
        raise pe.PlanError("multisport: the sports' week grids differ")
