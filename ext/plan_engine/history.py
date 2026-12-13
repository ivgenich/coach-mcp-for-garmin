"""An existing plan rebuilt (plan_engine, build_plan(history=...), rule 1): the weeks that ended read back from the
stored plan, and the volume chain they give.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_sports
from plan_engine.rules import B_RACE_KINDS, km, Meters, monday, QUALITY_ROLES, ROLES
from plan_engine.sessions import Session, session_key, SESSION_SLOTS, Step
from plan_engine.planners import by_distance
from plan_engine.inputs import BRace, PlanInputs
from plan_engine.weeks import Context, plan_ceiling, Week


# --- an existing plan rebuilt (build_plan(history=...), rule 1) -----------------------------------------------

WEEK_KINDS = ("normal", "deload", "b_race", "taper", "race", "week0")


def _step_band(role: str, kind: str, nested: bool) -> Optional[str]:
    """The pace band a stored step was built with (the answer gives its speeds, not the band's name)."""
    if kind == "recovery":
        return None
    if kind in ("warmup", "cooldown"):
        return "easy"
    if role in QUALITY_ROLES:
        return role
    return {"long": "long", "race": "mp", "strides": "strides" if nested else "easy"}.get(role, "easy")


def _history_steps(raw: Any, role: str, nested: bool = False) -> Tuple[Step, ...]:
    out: List[Step] = []
    for st in raw if isinstance(raw, list) else []:
        if not isinstance(st, Mapping):
            continue
        kind = str(st.get("type") or "")
        try:
            if kind == "repeat":
                out.append(
                    Step(
                        "repeat",
                        times=max(1, int(st.get("times") or 1)),
                        children=_history_steps(st.get("steps"), role, True),
                    )
                )
                continue
            if "distance_m" in st:
                end, value = "distance", float(st["distance_m"])
            else:
                end, value = "time", float(st.get("time_s") or 0)
        except (TypeError, ValueError):
            continue
        target = st.get("target")
        band = target if isinstance(target, str) else _step_band(role, kind, nested)
        out.append(Step(kind, end, value, band))
    return tuple(out)


def history_session(raw: Any) -> Optional[Session]:
    """A stored session (session_json) as a Session that answers as it was stored; None when it is not one."""
    if not isinstance(raw, Mapping):
        return None
    try:
        day = dt.date.fromisoformat(str(raw["date"]))
        role = str(raw["role"])
        meters = Meters(float(raw.get("km") or 0.0) * 1000.0)
        key = str(raw["key"])
    except (KeyError, TypeError, ValueError):
        return None
    if role not in ROLES or not key:
        return None
    sport = str(raw.get("sport") or "run")
    if sport not in plan_sports.SPORTS:
        return None
    note = str(raw.get("structure") or "") if role == "b_race" else ""
    return Session(
        key, day, role, meters, _history_steps(raw.get("steps"), role), note, raw=copy.deepcopy(dict(raw)), sport=sport
    )


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def history_week(raw: Any, basis: Any) -> Optional[Week]:
    """A stored week that ended by today as a history Week (its JSON answered as stored), with its chain
    numbers from the stored plan_basis when there are some."""
    if not isinstance(raw, Mapping):
        return None
    try:
        start = dt.date.fromisoformat(str(raw["start"]))
        number = int(raw["week"])
        phase, kind = str(raw["phase"]), str(raw["kind"])
    except (KeyError, TypeError, ValueError):
        return None
    if kind not in WEEK_KINDS or start.weekday() != 0:
        return None
    w = Week(number, start, phase, kind, history=True, raw=copy.deepcopy(dict(raw)))
    w.sessions = sorted(
        (x for x in map(history_session, raw.get("sessions") or []) if x is not None), key=lambda x: (x.date, x.key)
    )
    w.target = Meters((_number(raw.get("target_km")) or 0.0) * 1000.0)
    own = basis.get(start.isoformat()) if isinstance(basis, Mapping) else None
    if isinstance(own, Mapping):
        base = _number(own.get("base_m"))
        if base is not None and base > 0:
            w.base, w.base_known = Meters(base), True
            placed = _number(own.get("placed_m"))
            w.base_placed = Meters(placed) if placed is not None and 0 <= placed < base else None
        w.b_cut = max(0.0, _number(own.get("b_cut_m")) or 0.0)
        built = own.get("built_m")
        for x in w.sessions:
            before = _number(built.get(x.key)) if isinstance(built, Mapping) else None
            if before is not None and before > x.distance:
                w.acwr_ops[x.key] = [x.role, before, float(x.distance), x.date]
    return w


@dataclasses.dataclass
class _History:
    weeks: List[Week]  # the stored weeks that ended by today (week 0 included), whole
    carried: List[Session]  # the stored sessions of today's week dated up to today
    keys_after: Dict[dt.date, str]
    b_races: Tuple[BRace, ...]  # the stored plan's B races up to today (no longer in the inputs)
    first: Optional[dt.date]  # the stored plan's first week
    # plan_review's caps of the weeks after today (week start -> (metres, the day the days after it were cut))
    caps: Dict[dt.date, Tuple[Meters, dt.date]] = dataclasses.field(default_factory=dict)
    targets: Dict[dt.date, Tuple[str, float]] = dataclasses.field(default_factory=dict)  # (kind, target km)
    reviewed: Optional[dt.date] = None  # the first week plan_review changed (plan_basis "review_cut_m")


def _history_of(body: Mapping[str, Any], today: dt.date, inputs: PlanInputs) -> _History:
    basis = body.get("basis")
    weeks_basis = basis.get("weeks") if isinstance(basis, Mapping) else None
    past: List[Week] = []
    carried: List[Session] = []
    keys_after: Dict[dt.date, str] = {}
    starts: List[dt.date] = []
    caps: Dict[dt.date, Tuple[Meters, dt.date]] = {}
    targets: Dict[dt.date, Tuple[str, float]] = {}
    reviewed: Optional[dt.date] = None
    for raw in body.get("weeks") or []:
        w = history_week(raw, weeks_basis)
        if w is None:
            continue
        starts.append(w.start)
        target_km = _number(raw.get("target_km"))
        if target_km is not None:
            targets[w.start] = (w.kind, target_km)
        own = weeks_basis.get(w.start.isoformat()) if isinstance(weeks_basis, Mapping) else None
        if isinstance(own, Mapping):
            if (_number(own.get("review_cut_m")) or 0.0) > 0 and (reviewed is None or w.start < reviewed):
                reviewed = w.start
            cap = _number(own.get("cap_m"))
            try:
                cap_from = dt.date.fromisoformat(str(own.get("cap_from")))
            except ValueError:
                cap_from = None
            if cap is not None and cap >= 0 and cap_from is not None:
                caps[w.start] = (Meters(cap), cap_from)
                if reviewed is None or w.start < reviewed:
                    reviewed = w.start
        if w.end <= today:
            past.append(w)
            continue
        for x in w.sessions:
            if x.date <= today:
                carried.append(x)
            elif x.is_run and x.counts:
                keys_after.setdefault(x.date, x.key)
    taken = {b.date for b in inputs.b_races}
    b_races: List[BRace] = []
    for b in body.get("b_races") or []:
        try:
            day, kind = dt.date.fromisoformat(str(b["date"])), str(b["kind"])
        except (KeyError, TypeError, ValueError):
            continue
        if day <= today and day not in taken and kind in B_RACE_KINDS:
            taken.add(day)
            b_races.append(BRace(day, kind))
    past.sort(key=lambda w: w.start)
    carried.sort(key=lambda x: (x.date, x.key))
    return _History(past, carried, keys_after, tuple(b_races), min(starts) if starts else None, caps, targets, reviewed)


def history_b_races(body: Mapping[str, Any], today: dt.date, inputs: PlanInputs) -> Tuple[BRace, ...]:
    """A rebuilt plan's B races up to today, from its stored version (plan_preview takes only B races after
    today): rule 7 and the B weeks around them still hold."""
    return _history_of(body, today, inputs).b_races


def with_history_b_races(inputs: PlanInputs, history: Optional[Mapping[str, Any]], today: dt.date) -> PlanInputs:
    """`inputs` with the stored plan's B races up to today added (history_b_races), as build_plan plans a rebuilt
    run plan: the bike and swim planners build their week grid and B windows from it (their answer's `inputs`
    echo stays the inputs' own)."""
    if history is None:
        return inputs
    past_b = history_b_races(history, today, inputs)
    if not past_b:
        return inputs
    return dataclasses.replace(inputs, b_races=tuple(sorted(inputs.b_races + past_b, key=lambda b: b.date)))


def _chain_factor(ctx: Context, kind: str, start: dt.date) -> Optional[float]:
    """The factor a week of `kind` starting on `start` takes of the last normal week's base (assign_targets);
    None for a week whose target does not come from it (taper, race, week 0)."""
    r = ctx.rules
    if kind == "normal":
        return 1 + float(r["growth_max"])
    if kind == "deload":
        return float(r["deload_factor"])
    if kind == "b_race":
        factors = [ctx.window_factor(start + dt.timedelta(days=i)) for i in range(7)]
        return sum(1.0 if f is None else f for f in factors) / 7.0
    return None


def _next_target(ctx: Context, kind: str, start: dt.date, base: float, ceiling: float) -> Optional[float]:
    f = _chain_factor(ctx, kind, start)
    if f is None:
        return None
    return min(base * f, ceiling) if kind == "normal" else base * f


def _ceiling_of(ctx: Context, km0: float, biggest: float) -> Meters:
    """peak_ceiling from a km0 and a biggest week, with this race distance's numbers (rules "by_distance")."""
    pc = by_distance(ctx.rules, ctx.inputs.rules_distance, "peak_ceiling")
    return Meters(max(float(pc["of_max_week"]) * biggest, km0 + float(pc["over_km0_km"]) * 1000.0))


def _rebase(ctx: Context, body: Mapping[str, Any], h: "_History") -> None:
    """A rebuilt plan grows from where it was first built: its km0, longest run and biggest week (plan_basis),
    not this snapshot's, which hold weeks the plan itself planned; the peak ceiling is the one of this race
    distance from them (a rebuild to another distance never keeps the old distance's). A plan stored before
    plan_basis: the numbers its stored weeks were built from (_derived_km0, _derived_ceiling)."""
    raw_basis, raw_start = body.get("basis"), body.get("start")
    basis: Mapping[str, Any] = raw_basis if isinstance(raw_basis, Mapping) else {}
    start: Mapping[str, Any] = raw_start if isinstance(raw_start, Mapping) else {}
    snap = ctx.snapshot
    weeks = list(snap.week_m)
    this = monday(snap.today)
    cutoff = monday(ctx.born or snap.today)
    # week i of week_m (oldest first) starts len - i weeks before this one: the weeks the plan was built on are
    # the full weeks before the week it was first built in
    before = [m for i, m in enumerate(weeks) if this - dt.timedelta(days=7 * (len(weeks) - i)) < cutoff]
    longest = _number(basis.get("longest_m"))
    if longest is not None and longest > 0:
        ctx.longest = Meters(longest)
    else:
        old = _number(start.get("longest_run_8w_km"))
        if old is not None and old > 0 and km(ctx.longest) != round(old, 1):
            ctx.longest = Meters(old * 1000.0)
    km0, biggest = _number(basis.get("km0_m")), _number(basis.get("biggest_m"))
    if km0 is not None and km0 > 0:
        ctx.km0 = Meters(km0)
        if biggest is not None and biggest >= 0:
            ctx.ceiling = (_ceiling_of(ctx, km0, biggest), Meters(biggest))
            return
    else:
        ctx.km0 = _derived_km0(ctx, start, before, h)
    ctx.ceiling = _derived_ceiling(ctx, body, before, h)


def _derived_km0(ctx: Context, start: Mapping[str, Any], before: Sequence[float], h: "_History") -> Meters:
    """A plan stored before plan_basis: the km0 its stored numbers allow (_km0_range: the rounded start km0 and
    the first weeks' targets that grew from it): the mean of the weeks it was built on while this snapshot still
    holds them, else this snapshot's or the rounded one, the first inside the range; else its middle."""
    n = int(ctx.rules["km0_weeks"])
    old = _number(start.get("km0"))
    lo, hi = _km0_range(ctx, old, h)
    if hi <= lo:
        return Meters(old * 1000.0) if old is not None and old > 0 else ctx.km0
    exact = [sum(before[-n:]) / n] if len(before) >= n else []
    for c in exact + [float(ctx.km0), (old or 0.0) * 1000.0]:
        if lo <= c < hi:
            return Meters(c)
    return Meters((lo + hi) / 2.0)


def _km0_range(ctx: Context, old: Optional[float], h: "_History") -> Tuple[float, float]:
    """[lo, hi) of the km0 that gives the stored start km0 (rounded) and the stored targets of the first weeks,
    followed while each week grows from the last one's whole target and the range stays open."""
    lo, hi = (old * 1000.0 - 50.0, old * 1000.0 + 50.0) if old is not None and old > 0 else (0.0, math.inf)
    mult = 1.0  # the last normal week's base as a multiple of km0
    for day in sorted(d for d, (kind, _t) in h.targets.items() if kind != "week0"):
        kind, target_km = h.targets[day]
        f = _chain_factor(ctx, kind, day)
        if f is None:
            break
        m = mult * f
        new_lo, new_hi = max(lo, (target_km * 1000.0 - 50.0) / m), min(hi, (target_km * 1000.0 + 50.0) / m)
        if new_hi <= new_lo:
            break
        lo, hi = new_lo, new_hi
        if kind == "normal":
            mult = m
    return lo, hi


def _derived_ceiling(
    ctx: Context, body: Mapping[str, Any], before: Sequence[float], h: "_History"
) -> Tuple[Meters, Meters]:
    """A plan stored before plan_basis: peak_ceiling from this snapshot's weeks before the plan began, held to
    the stored plan's own numbers: the target of the week it capped (warning peak_capped), or above every
    normal week's target when it capped none."""
    biggest = Meters(max(list(before)[-int(ctx.rules["history_weeks"]) :], default=0.0))
    ceiling = _ceiling_of(ctx, ctx.km0, biggest)
    capped: Optional[float] = None
    for w in body.get("warnings") or []:
        if isinstance(w, Mapping) and w.get("id") == "peak_capped" and w.get("dates"):
            try:
                day = dt.date.fromisoformat(str(w["dates"][0]))
            except (TypeError, ValueError):
                continue
            if day in h.targets:
                capped = h.targets[day][1]
                break
    if capped is not None:
        pc = by_distance(ctx.rules, ctx.inputs.rules_distance, "peak_ceiling")
        over = Meters(ctx.km0 + float(pc["over_km0_km"]) * 1000.0)
        if km(ceiling) != round(capped, 1):
            ceiling = over if km(over) == round(capped, 1) else Meters(capped * 1000.0)
    else:
        top = max((t for kind, t in h.targets.values() if kind == "normal"), default=0.0) * 1000.0
        if ceiling < top - 50.0:
            ceiling = Meters(top + 50.0)
    return ceiling, biggest


def _derived_base(w: Week, ctx: Context, ceiling: float) -> Meters:
    """A past normal week of a plan stored before plan_basis: the base its stored next week's target came from
    (a rule-7 cut, an ACWR cut or a calendar week placed less, and the stored plan does not say so): the base
    from what it placed, or its whole target, the first that gives the next week its stored target; with
    neither, the base that target came from."""
    nxt = w.start + dt.timedelta(days=7)
    stored = ctx.stored_targets.get(nxt)
    if stored is None:
        return w.base
    kind, target_km = stored
    for b in (float(w.base), float(w.target)):
        t = _next_target(ctx, kind, nxt, b, ceiling)
        if t is None:
            return w.base
        if km(t) == round(target_km, 1):
            return Meters(b)
    f = _chain_factor(ctx, kind, nxt)
    if not f or (kind == "normal" and target_km * 1000.0 >= ceiling - 50.0):
        return w.base
    return Meters(min(float(w.target), target_km * 1000.0 / f))


def plan_basis(plan: Mapping[str, Any]) -> Dict[str, Any]:
    """What a later rebuild of this plan grows from (build_plan(history=...)), JSON-ready: km0, the longest
    run and the peak ceiling it was first built with, the day it counts as first built (born: a plan built on
    a Sunday whose week 1 has no Monday session is not one built on that Monday), and each week's base (normal weeks), rule-7 cut and the
    km of its ACWR-cut sessions before the cut. plan_tools stores it with the version, outside the answer."""
    own = plan["_check"].get("basis")
    if own is not None:  # v4: a plan of another sport carries its own (plan_multi): a dict (bike) or a callable (swim)
        got: Dict[str, Any] = own() if callable(own) else copy.deepcopy(own)
        return got
    ctx: Context = plan["_check"]["ctx"]
    ceiling, biggest = plan_ceiling(ctx)
    weeks: Dict[str, Any] = {}
    for w in plan["_check"]["weeks"]:
        if w.kind == "week0":
            continue
        entry: Dict[str, Any] = {}
        if w.kind == "normal":
            entry["base_m"] = float(w.base)
            if w.base_placed is not None:
                entry["placed_m"] = float(w.base_placed)
        if w.b_cut:
            entry["b_cut_m"] = float(w.b_cut)
        built = {k: float(op[1]) for k, op in sorted(w.acwr_ops.items()) if float(op[1]) > float(op[2])}
        if built:
            entry["built_m"] = built
        if w.review_cap is not None and w.review_from is not None:
            entry.update(cap_m=float(w.review_cap), cap_from=w.review_from.isoformat())
        if w.review_cut > 0:
            entry["review_cut_m"] = float(w.review_cut)
        if entry:
            weeks[w.start.isoformat()] = entry
    born = ctx.born or ctx.snapshot.today
    return {
        "born": born.isoformat(),
        "km0_m": float(ctx.km0),
        "longest_m": float(ctx.longest),
        "ceiling_m": float(ceiling),
        "biggest_m": float(biggest),
        "weeks": weeks,
    }


def _same_days(a: Sequence[Session], b: Sequence[Session]) -> bool:
    def shape(xs: Sequence[Session]) -> List[Tuple[dt.date, str, float]]:
        return sorted((x.date, x.role, km(x.distance)) for x in xs)

    return shape(a) == shape(b)


def _own_keys(w: Week, ctx: Context) -> None:
    """One key per session (rule 1): a carried session keeps its key (a moved one keeps the day it was planned
    on); a new session whose key it holds takes the stored version's key of its day, else the key of another
    day of its week that no session holds."""
    used = {x.key for ww in ctx.all_weeks if ww is not w for x in ww.sessions}
    used |= {x.key for x in w.sessions if x.history}
    for x in sorted((x for x in w.sessions if not x.history), key=lambda x: (x.date, x.key)):
        if x.key in used:
            tail = x.key.rsplit("-", 1)[-1]
            slot = tail if tail in SESSION_SLOTS else "run"
            stored = ctx.keys_after.get(x.date) if x.role not in ("race", "b_race") else None
            options = ([stored] if stored else []) + [session_key(d, slot) for d in w.days()]
            x.key = next((k for k in options if k not in used), x.key)
        used.add(x.key)
