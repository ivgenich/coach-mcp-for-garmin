"""The core of a run plan's build (plan_engine): the weeks filled and capped (_build_core), the week numbers,
the split runs' warnings and the week's capacity.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from plan_engine.rules import EPS_M, km, Meters, monday, PlanError, week1_start
from plan_engine.sessions import Session, step_distance
from plan_engine.inputs import PlanInputs, Snapshot
from plan_engine.weeks import _longs, Context, long_time_cap, max_long_m, plan_ceiling, skeleton, Week
from plan_engine.paces import context
from plan_engine.calendar import closed_days
from plan_engine.model import EASY_ROLES, load_model
from plan_engine.cap import enforce_acwr, reenforce_acwr
from plan_engine.history import _history_of, _number, _own_keys, _rebase, _same_days
from plan_engine.targets import assign_quality, assign_targets
from plan_engine.fill_parts import week0
from plan_engine.place import _FALLBACK_TEXT
from plan_engine.fill import _cap_week, fill_week


def _fill_current(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int], carried: Sequence[Session]) -> None:
    """A rebuilt plan's current week (rule 1): the stored days up to today stay. The week is planned as first
    planned; when its own days up to today are the carried ones, its later days stay as planned. Else the days
    after today are planned again around the carried ones (fill_week(carried=...)) from the week's target less
    the larger of the carried km and the km the week as planned had on those days (nothing made up)."""
    today = ctx.snapshot.today
    hard_before, n_warnings, index_before = set(hard), len(ctx.warnings), dict(index)
    fill_week(w, ctx, hard, index)
    _review_cap(w, ctx)
    mine = [s for s in w.sessions if s.date <= today]
    if _same_days(mine, carried):
        w.sessions = sorted(list(carried) + [s for s in w.sessions if s.date > today], key=lambda s: (s.date, s.key))
    else:
        del ctx.warnings[n_warnings:]
        hard.clear()
        hard.update(hard_before | {s.date for s in carried if s.hard_or_long})
        index.clear()
        index.update(index_before)
        past_m = max(
            sum(float(s.distance) for s in carried if s.counts), sum(float(s.distance) for s in mine if s.counts)
        )
        opens = ctx.opens_after
        ctx.opens_after = today
        try:
            fill_week(w, ctx, hard, index, carried=carried, past_m=past_m)
        finally:
            ctx.opens_after = opens
        _review_cap(w, ctx, carried)
    _own_keys(w, ctx)


def _review_cap(w: Week, ctx: Context, frozen: Sequence[Session] = ()) -> None:
    """plan_review's accepted cap of a rebuilt week (Week.review_cap): its days after the review day are cut
    to it as the review cut them (_cap_week, the order plan_review's cap follows); review_cut: the metres it
    took off, which count as planned (the weeks after grow from the week at its cut size)."""
    w.review_cut = 0.0
    if w.review_cap is None:
        return
    before = sum(s.distance for s in w.sessions if s.counts)
    keep = list(frozen) + [s for s in w.sessions if w.review_from is not None and s.date <= w.review_from]
    _cap_week(w, w.review_cap, ctx, keep)
    w.review_cut = max(0.0, before - sum(s.distance for s in w.sessions if s.counts))


def _build_core(
    inputs: PlanInputs,
    snap: Snapshot,
    rules: Mapping[str, Any],
    born: Optional[dt.date] = None,
    history: Optional[Mapping[str, Any]] = None,
    layout: Optional[Any] = None,
) -> Tuple[List[Week], Context]:
    ctx = context(inputs, snap, rules)
    if layout is None and history is None and float(ctx.km0) < float(ctx.rules["easy_min_km"]) * 1000.0:
        # V2-F4 (1.2.2): the weekly targets grow from km0, and a week under the shortest run the plan plans
        # holds no run at all: every week planned 0 km and growth_cap failed (a preview with no commit token).
        # Refused in plain words, as a history of no runs is (a plan of several sports starts such a runner as a
        # new one: plan_multi._run_snapshot)
        raise PlanError(
            f"under {ctx.rules['easy_min_km']:g} km of running a week in the last "
            f"{ctx.rules['km0_weeks']} weeks ({km(ctx.km0)} km), so the plan has no starting volume: "
            f"its shortest run is {ctx.rules['easy_min_km']:g} km"
        )
    if layout is not None:  # v4 multisport: plan_multi's week layout, ceiling and combined load cap
        ctx.layout = layout
        if getattr(layout, "preset", None) is not None:  # D-long: a triathlon's run leg
            # what the race needs: the leg, at least the smallest long run of its distance (feasibility
            # min_long_km: a sprint's 5 km leg 8 km), at most max_long_m and the long run's time cap (a 70.3
            # 21.1 km; a full about 30 km, the marathon's 32 km or the 3-hour cap at the long-run pace)
            t_cap = long_time_cap(ctx.paces, ctx.rules, inputs.easy_band_slowdown)
            own = float(ctx.rules["feasibility"][inputs.rules_distance]["min_long_km"]) * 1000.0
            ctx.long_need = Meters(
                min(
                    [max(float(inputs.distance_m or 0.0), own), float(max_long_m(ctx))]
                    + ([float(t_cap)] if t_cap is not None else [])
                )
            )
            ctx.long_share_max = float(rules["tri_long_share_max"])
        cap = layout.ceiling_cap("run")
        if cap is not None:
            ceiling, biggest = plan_ceiling(ctx)
            if float(cap) < float(ceiling):  # 1.2.0 app test: the capped warning says what holds the runs
                ctx.ceiling_note = getattr(layout, "ceiling_notes", {}).get("run")
            ctx.ceiling = (Meters(max(float(ctx.km0), min(float(ceiling), float(cap)))), biggest)
    today = snap.today
    # An existing plan first built on `born` keeps its week grid once its week 1 has begun: the weeks, phases,
    # deloads and quality kinds of the plan built then. This week is planned as a week of that grid (not a
    # week 0) from where it was first planned; the weeks before it are history and are not planned again.
    first = week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= monday(today)
    ctx.born = min(born, today) if born is not None else today
    weeks, windows, warnings = skeleton(inputs, today, rules, first=first if anchored else None)
    ctx.windows = windows
    ctx.warnings.extend(warnings)
    assign_quality(weeks, ctx)
    past: List[Week] = []
    carried: List[Session] = []
    if history is not None:
        # The stored version (rule 1): its weeks that ended by today are history, kept whole, and the volume
        # chain, rule 3's step and rule 7's references go on from them; today's week keeps its stored days up
        # to today and plans only the days after today around them; the merged plan is checked whole.
        h = _history_of(history, today, inputs)
        ctx.rebuilt = True
        past, carried, ctx.keys_after = h.weeks, h.carried, h.keys_after
        for s in carried + [s for w in past for s in w.sessions]:
            # the stored km are rounded to 0.1: the metres the steps give at this plan's paces when they round
            # to the same km (a timed recovery's metres come from the pace)
            if s.counts and s.steps:
                exact = Meters(round(sum(step_distance(st, ctx.paces) for st in s.steps), 0))
                if km(exact) == km(s.distance):
                    s.distance = exact
        _rebase(ctx, history, h)
        raw_basis = history.get("basis")
        if not (isinstance(raw_basis, Mapping) and _number(raw_basis.get("km0_m"))):
            ctx.stored_targets, ctx.derive_until = h.targets, h.reviewed
    if born is not None and anchored:
        weeks = [w for w in weeks if w.end > today]
        ctx.opens_after = max(min(born, today), monday(today) - dt.timedelta(days=1))
    if history is not None:
        for w in past + weeks:  # a past week keeps it too (rule 4 counts its room from it)
            w.review_cap, w.review_from = h.caps.get(w.start, (None, None))
    past = [w for w in past if not weeks or w.start < weeks[0].start]
    hard: Set[dt.date] = {s.date for w in past for s in w.sessions if s.hard_or_long}
    index: Dict[str, int] = {}
    w0 = None if anchored else week0(ctx)
    held = bool(weeks) and weeks[0].start <= today  # a planned week holds today
    if carried and not held and (w0 is None or w0.start != monday(today)):
        w0 = Week(0, monday(today), "base", "week0")  # carried days with no planned week left to hold them
    all_weeks = sorted(past + ([w0] if w0 is not None else []) + weeks, key=lambda w: w.start)
    ctx.all_weeks = all_weeks
    if w0 is not None and carried and not held:
        w0.sessions = sorted(carried + [s for s in w0.sessions if s.date > today], key=lambda s: (s.date, s.key))
        w0.target = Meters(sum(s.distance for s in w0.sessions if s.counts))
        _own_keys(w0, ctx)
        hard |= {s.date for s in carried if s.hard_or_long}
    ctx.load = load_model(snap, ctx)
    if layout is not None:  # the coordinator caps the load of every sport together (plan_multi.combined_cap)
        ctx.load.enforced = False
    if w0 is not None:
        enforce_acwr(w0, ctx)

    def place(w: Week) -> None:
        if w.history:
            return
        if history is not None and held and w is weeks[0]:
            _fill_current(w, ctx, hard, index, carried)
        else:
            fill_week(w, ctx, hard, index)
            _review_cap(w, ctx)

    assign_targets(
        [w for w in past if w.kind != "week0"] + weeks,
        ctx,
        place,
        lambda w: _capacity(w, ctx, hard, index),
        lambda w: _clean_week(w, ctx, hard, index),
    )
    ctx.built_longs = _longs(all_weeks, ctx)
    if history is not None:
        # the plan is built: from here on (overrides, invariants) no day up to today is a run day of it
        ctx.opens_after = today
    reenforce_acwr(all_weeks, ctx)  # item 12: the days after a week before the next week's first run
    q1_strides_after_cuts(all_weeks, ctx)
    if layout is None:  # a plan of several sports says them after its coordinator's cuts (plan_multi.run_split)
        ctx.warnings.extend(run_split_warnings(all_weeks, ctx))
    return all_weeks, ctx


def week_numbers_text(numbers: Sequence[int]) -> str:
    """Week numbers as a warning says them: "week 4", "weeks 1-3, 5 and 7"."""
    spans: List[List[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    parts = [str(a) if a == b else f"{a}-{b}" for a, b in spans]
    said = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"week{'s' if len(spans) > 1 or spans[0][0] != spans[0][1] else ''} {said}"


def run_split_warnings(weeks: Sequence[Week], ctx: Context) -> List[Dict[str, Any]]:
    """Rules v7 (1.2.4), every plan with runs but a triathlon (G2's base deload: a 7.6 km strides run beside a
    7.5 km long run, its third run day empty and unsaid; G17's deload 6.6 km beside 6.4 km): a plan of runs from
    _build_core, a run on a week layout from plan_multi.run_split. fewer_run_days names the weeks whose easy km
    are on fewer runs than their free run days, as each run would be under the easy minimum
    (Week.easy_runs_merged; a triathlon's has its own, plan_multi.fewer_run_days, which names these weeks beside
    its fewer, longer runs). easy_longer_than_long names the weeks with an easy or strides run longer than their
    long run, which could not take the excess within its own caps (_cap_at_long_run) or was cut after (rule 7,
    the load cap): the week's km stay on the easy runs."""
    out: List[Dict[str, Any]] = []
    merged = [w for w in weeks if w.easy_runs_merged and not w.history]
    if merged:
        out.append(
            {
                "id": "fewer_run_days",
                "dates": [w.start.isoformat() for w in merged],
                "detail": (
                    f"{len(merged)} week(s) plan fewer easy runs than their free run days would hold "
                    f"({week_numbers_text([w.number for w in merged])}): split over every free run day the easy runs would "
                    f"be under the {float(ctx.rules['easy_min_km']):g} km easy minimum, so the same km are on fewer run "
                    f"days; the long run and the quality runs stay as they are"
                ),
            }
        )
    over: List[Tuple[Week, float, float]] = []
    for w in weeks:
        longs = [float(s.distance) for s in w.sessions if s.role == "long" and s.is_run]
        easy = [float(s.distance) for s in w.sessions if s.role in EASY_ROLES and s.is_run]
        if not w.history and longs and easy and max(easy) > max(longs) + EPS_M:
            over.append((w, max(easy), max(longs)))
    if over:
        # rule 7 only in a plan with a B race (a fitness plan's texts name no race)
        caps = "rule 3, rule 7 around a B race" if ctx.windows else "rule 3"
        out.append(
            {
                "id": "easy_longer_than_long",
                "dates": [w.start.isoformat() for w, _e, _l in over],
                "detail": (
                    f"{len(over)} week(s) plan an easy or strides run longer than the long run ("
                    + "; ".join(f"week {w.number}: {km(e)} km, the long run {km(lg)} km" for w, e, lg in over)
                    + f"): the long run is at its own caps ({caps}) or the load cap cut it, so the week's km stay on the "
                    "easy runs"
                ),
            }
        )
    return out


def q1_strides_after_cuts(weeks: Sequence[Week], ctx: Context) -> None:
    """q1_to_strides names a strides run the plan has: a week whose strides run the ACWR cap dropped (item 12,
    after fill_week said so) and that has none left says q1_dropped instead."""
    for w in weeks:
        cut = any(op[0] == "strides" and float(op[2]) <= 0 for op in w.acwr_ops.values())
        if not cut or any(s.role == "strides" for s in w.sessions):
            continue
        dates = [w.start.isoformat(), w.end.isoformat()]
        for k, warning in enumerate(ctx.warnings):
            if warning["id"] == "q1_to_strides" and warning.get("dates") == dates:
                ctx.warnings[k] = {"id": "q1_dropped", "dates": dates, "detail": _FALLBACK_TEXT["q1_dropped"]}


def _capacity(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int]) -> Tuple[float, int]:
    """(km, sessions) week `w` would get with no blocked dates, no fixed calendar sessions and every day open
    (closed_days: none of its days on or before today); a dry run that changes nothing (its warnings are
    dropped)."""
    opens = ctx.opens_after
    if closed_days(w, ctx):
        opens = min(ctx.opens_after or ctx.snapshot.today, w.start - dt.timedelta(days=1))
    dry_ctx = dataclasses.replace(
        ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), fixed={}, warnings=[], opens_after=opens
    )
    dry = dataclasses.replace(w, sessions=[])
    with _without_calendar(ctx):
        fill_week(dry, dry_ctx, set(hard), dict(index))
    counted = [s for s in dry.sessions if s.counts]
    return sum(s.distance for s in counted) + dry.b_cut, len(counted)


def _without_calendar(ctx: Context) -> Any:
    """The dry runs' view of a multisport plan's week layout (ctx.layout) with no calendar session on its days
    (plan_multi.MultiLayout.without_calendar), as the dry run's own fixed sessions are cleared; a plan of runs
    alone has no layout (nothing changes)."""
    hook = getattr(ctx.layout, "without_calendar", None)
    return hook() if hook is not None else contextlib.nullcontext()


def _clean_week(w: Week, ctx: Context, hard: Set[dt.date], index: Dict[str, int]) -> Callable[[Meters, Meters], float]:
    """Taken before week `w` is placed: f(target, long_target) gives the km a clean week of its run days
    places at that target (no blocked dates, no fixed calendar sessions, every day open, as _capacity; what
    rule 7 takes off a long run counted), a dry run that changes nothing. Rule 2's floor is never above it."""
    hard0, index0 = set(hard), dict(index)

    def run(target: Meters, long_target: Meters) -> float:
        opens = ctx.opens_after
        if closed_days(w, ctx):
            opens = min(ctx.opens_after or ctx.snapshot.today, w.start - dt.timedelta(days=1))
        dry_ctx = dataclasses.replace(
            ctx, inputs=dataclasses.replace(ctx.inputs, blocked_dates=()), fixed={}, warnings=[], opens_after=opens
        )
        dry = dataclasses.replace(w, sessions=[], target=target, long_target=long_target, long_full=long_target)
        with _without_calendar(ctx):
            fill_week(dry, dry_ctx, set(hard0), dict(index0))
        return float(sum(s.distance for s in dry.sessions if s.counts)) + dry.b_cut

    return run
