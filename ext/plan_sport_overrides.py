"""The coach critic's overrides on a bike or swim plan (plan rules v6; since v4 step E, 1.2.0). Pure and standard library only.

plan_engine.apply_overrides edits a run plan; this module edits the sessions of one other sport with the same
kinds and the same promise: an edit can move a session within its week or reduce one, never add load, and an
edit that breaks a rule the plan kept is undone and refused with that rule (overrides.refused).

- move {key, date}, swap {date, date_b} and long_run_day {week_start, weekday} move the sport's sessions within
  their week, to a day the sport may train on (a ride or swim day, not a rest day, a blocked date, a B race day,
  the race day, today or before, a day that already has one of the sport's sessions);
- rest {date} drops the sport's sessions that day; easy {key or date} makes a quality or long session an easy one
  no longer than it was (a ride at most 90 min);
- cap_week_km {week_start}, cap_km {key or date} and cap_long {date or key} take the plan's unit: a bike plan's
  minutes, a swim plan's m (metres); km is refused there (unit). cap_week_km shortens the easy sessions first
  (the longest first, one under the shortest session dropped), then the long one, then drops the quality sessions
  from the last. Each is refused above what is planned (raises_load) or under the shortest session (min_size).
- sport: the sport the edit is for; a sport the plan does not schedule is refused (not_for_sport).

The rules that compare a week with the weeks before it (growth, deloads, taper, the long session's cap and step,
80% easy, the peak ceiling and long-session timing, the B weeks and the load cap) count a session a reduce-only
edit changed or dropped as it was built (as_built; plan_engine keeps it in Context.cap_as and cap_ghosts, which the
load cap reads too): shortening a session never fails the next week's growth. What the edit does to them on the
plan as it now stands is the warning override_relaxed.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import plan_engine as pe

# The rules checked on the plan as built (a reduce-only edit's sessions as they were) instead of as it is.
COMPARATIVE = frozenset({"growth_cap", "no_makeup", "deload_depth", "a_taper", "long_cap", "long_step",
                         "easy_share", "peak_ceiling", "peak_long_timing", "deload_cadence", "acwr_cap",
                         "b_windows"})
CAP_KINDS = ("cap_week_km", "cap_km", "cap_long")
Refusal = Tuple[str, Any, Any]


@dataclasses.dataclass
class SportOps:
    """What the edits need from one sport's planner."""

    sport: str
    unit: str                                                     # the Override field: "minutes" or "m"
    size: Callable[[pe.Session], float]                           # a session's size in that unit
    resize: Callable[[pe.Session, float], Optional[pe.Session]]   # the session (same role) at a smaller size
    easy: Callable[[pe.Session], Optional[pe.Session]]            # an easy session no larger than it
    min_size: float                                               # the shortest session the plan plans
    day_ok: Callable[[pe.Session, dt.date, pe.Week, Sequence[pe.Session]], Optional[Refusal]]
    problems: Callable[[List[pe.Week]], List[Dict[str, Any]]]    # the invariants with "problems"
    quality_roles: Tuple[str, ...]
    resizable: Tuple[str, ...] = ("easy", "long")                 # the roles cap_km may shorten
    # after an edit that moves a session: the load cap's cuts again where the move raised the planned ratio
    reenforce: Optional[Callable[[List[pe.Week]], None]] = None
    easy_share_min: float = 0.80                                  # the sport's easy share (override_relaxed's text)


def mine(s: pe.Session, ops: SportOps) -> bool:
    return s.sport == ops.sport and s.role not in ("race", "b_race")


def as_built(weeks: Sequence[pe.Week], ctx: pe.Context) -> List[pe.Week]:
    """The weeks with each session a reduce-only edit changed as it was (on its current day) and each one it
    dropped back in its week."""
    if not ctx.cap_as and not ctx.cap_ghosts:
        return list(weeks)
    out = []
    for w in weeks:
        c = copy.copy(w)
        sessions = [dataclasses.replace(ctx.cap_as[s.key], date=s.date) if s.key in ctx.cap_as else s
                    for s in w.sessions]
        sessions += [g for gw, g in ctx.cap_ghosts.values() if gw.start == w.start]
        c.sessions = sorted(sessions, key=lambda s: (s.date, s.key))
        out.append(c)
    return out


def merged(weeks: List[pe.Week], ctx: pe.Context, problems: Callable[[List[pe.Week]], List[Dict[str, Any]]]
           ) -> List[Dict[str, Any]]:
    """The invariants of the plan: the COMPARATIVE rules on the plan as built, the others on the plan as it is."""
    actual = problems(weeks)
    if not ctx.cap_as and not ctx.cap_ghosts:
        return actual
    view = as_built(weeks, ctx)
    saved = ctx.cap_as, ctx.cap_ghosts
    ctx.cap_as, ctx.cap_ghosts = {}, {}   # the view holds them already (the load cap would count them twice)
    try:
        built = {i["id"]: i for i in problems(view)}
    finally:
        ctx.cap_as, ctx.cap_ghosts = saved
    return [built.get(i["id"], i) if i["id"] in COMPARATIVE else i for i in actual]


def _problem_set(inv: Sequence[Dict[str, Any]]) -> Set[Tuple[str, str]]:
    return {(i["id"], p) for i in inv if not i["ok"] for p in (i.get("problems") or [i["detail"]])}


def relaxed_set(weeks: Sequence[pe.Week], ops: SportOps) -> Set[Tuple[str, str]]:
    """(rule, problem) of the COMPARATIVE rules on the plan exactly as it is (override_relaxed's)."""
    return {p for p in _problem_set(ops.problems(list(weeks))) if p[0] in COMPARATIVE}


def apply(weeks: List[pe.Week], ctx: pe.Context, ops: SportOps, relaxed: bool = True
          ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The inputs' overrides on the finished plan, one at a time and in order: ([applied edits], [refused edits
    {edit, rule, value, limit}]). The applied ones are also in ctx.applied_overrides (plan_tools stores those).
    relaxed: the warning override_relaxed on the final plan (plan_engine.relaxed_warnings; False: the caller
    warns, plan_multi after all its sports' edits)."""
    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    base = relaxed_set(weeks, ops) if relaxed and any(o.kind in pe.REDUCE_ONLY_OVERRIDES
                                                      for o in ctx.inputs.overrides) else None
    reduced: List[Tuple[pe.Override, Optional[dt.date], Set[Tuple[str, str]]]] = []
    running = set(base) if base is not None else set()   # the relaxed problems after the edits so far
    for o in ctx.inputs.overrides:
        saved = [copy.deepcopy(w.sessions) for w in weeks]
        saved_from = [(w.acwr_from, w.acwr_held, copy.deepcopy(w.acwr_ops), w.acwr_first) for w in weeks]
        saved_cap = (dict(ctx.cap_as), dict(ctx.cap_ghosts))
        saved_warnings = len(ctx.warnings)
        before = _problem_set(merged(weeks, ctx, ops.problems))
        reduce_only = o.kind in pe.REDUCE_ONLY_OVERRIDES
        was = {s.key: (w, s) for w in weeks for s in w.sessions}
        ok, no = _apply_one(weeks, ctx, ops, o)
        if ok and reduce_only:
            now = {s.key: s for w in weeks for s in w.sessions}
            for key, (w, s) in was.items():
                if key not in now:
                    old = ctx.cap_as.pop(key, s)
                    ctx.cap_ghosts[key] = (w, dataclasses.replace(old, date=s.date))
                elif now[key] is not s:
                    ctx.cap_as.setdefault(key, s)
        elif ok and ops.reenforce is not None:
            ops.reenforce(weeks)   # a moved session can raise a later day's planned ratio: only ever cuts
        if ok:
            after = sorted(_problem_set(merged(weeks, ctx, ops.problems)) - before)
            if after:
                for w, sessions, was_w in zip(weeks, saved, saved_from):
                    w.sessions = sessions
                    w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = was_w
                ctx.cap_as, ctx.cap_ghosts = saved_cap
                del ctx.warnings[saved_warnings:]
                rule = after[0][0]
                refused.append(pe._refuse(o, rule, "; ".join([p for r, p in after if r == rule][:5]),
                                          "the plan's rules"))
                continue
            if base is not None:
                # owner's second live test (N3): what this edit added, so override_relaxed names its own
                cur = relaxed_set(weeks, ops)
                if reduce_only:
                    reduced.append((o, pe.edit_day(o, was), cur - running))
                running = cur
            elif reduce_only:
                reduced.append((o, pe.edit_day(o, was), set()))
            ctx.applied_overrides.append(o)
        applied += ok
        refused += no
    if base is not None and reduced:
        ctx.warnings.extend(pe.relaxed_warnings(reduced, weeks, base, relaxed_set(weeks, ops), ops.easy_share_min))
    return applied, refused


def _find(weeks: Sequence[pe.Week], ops: SportOps, key: str = "", day: Optional[dt.date] = None
          ) -> Optional[Tuple[pe.Week, pe.Session]]:
    for w in weeks:
        for s in w.sessions:
            if mine(s, ops) and ((key and s.key == key) or (not key and day is not None and s.date == day)):
                return w, s
    return None


def _on(weeks: Sequence[pe.Week], day: dt.date, ops: SportOps) -> List[Tuple[pe.Week, pe.Session]]:
    return [(w, s) for w in weeks for s in w.sessions if s.date == day and mine(s, ops)]


def _past(s: pe.Session, ctx: pe.Context) -> bool:
    return s.history or s.date <= ctx.snapshot.today


def _amount(o: pe.Override, ops: SportOps) -> Tuple[Optional[float], Optional[Refusal]]:
    """The size a cap edit names, in the plan's unit, or a refusal (the wrong unit, none given)."""
    value = getattr(o, ops.unit)
    other = [name for name in ("km", "minutes", "m") if name != ops.unit and getattr(o, name) is not None]
    if other:
        return None, ("unit", other[0], ops.unit)
    if value is None:
        return None, (f"{ops.unit}_required", None, ops.unit)
    return float(value), None


def _apply_one(weeks: List[pe.Week], ctx: pe.Context, ops: SportOps, o: pe.Override
               ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    why = _refusal(weeks, ctx, ops, o)
    for w in weeks:
        w.sessions.sort(key=lambda s: (s.date, s.key))
    if why is not None:
        return [], [pe._refuse(o, *why)]
    return [o.echo()], []


def _replace(w: pe.Week, s: pe.Session, new: Optional[pe.Session]) -> None:
    if new is None:
        w.sessions.remove(s)
    else:
        w.sessions[w.sessions.index(s)] = new


def _refusal(weeks: List[pe.Week], ctx: pe.Context, ops: SportOps, o: pe.Override) -> Optional[Refusal]:
    """Applies edit `o` and returns None, or returns why it is refused (the plan unchanged)."""
    if o.sport is not None and o.sport != ops.sport:
        return ("not_for_sport", o.sport, ops.sport)
    amount: Optional[float] = None
    if o.kind in CAP_KINDS:
        amount, bad = _amount(o, ops)
        if bad is not None:
            return bad
    else:
        # app test 7b: an edit that takes no size (easy, rest, swap, move) with the plan's own unit: the unit names
        # the sport (a ride by its minutes in a plan of several sports, as the docs say) and sizes nothing, as km on
        # such an edit in a run plan; it was refused as `unit` with no limit. Another sport's unit is still refused
        other = [name for name in ("km", "minutes", "m") if name != ops.unit and getattr(o, name) is not None]
        if other:
            return ("unit", other[0], ops.unit)
    if o.kind in ("move", "easy", "cap_km", "cap_long"):
        if o.kind == "cap_long" and o.date is not None:
            found = _find(weeks, ops, day=o.date)
        else:
            found = _find(weeks, ops, key=o.key, day=None if o.kind == "move" else o.date)
        race = pe.race_named(weeks, o, by_date=o.kind != "move") if found is None else None
        if race is not None:
            return (pe.RACE_SESSION_RULE, o.key or race.date.isoformat(), pe.RACE_SESSION_LIMIT)
        if found is None:
            return ("unknown_session", o.key or (o.date.isoformat() if o.date else None),
                    f"a session key (or a day with {pe.a_an(ops.sport)} session) of this plan")
        w, s = found
        if _past(s, ctx):
            return ("past_day", s.date.isoformat(), ctx.snapshot.today.isoformat())
        if o.kind == "move":
            if o.date is None:
                return ("date_required", None, None)
            why = ops.day_ok(s, o.date, w, ())
            if why is not None:
                return why
            s.date = o.date
            return None
        if o.kind == "easy":
            if s.role == "easy":
                return ("already_easy", s.key, None)
            new = ops.easy(s)
            if new is None or ops.size(new) > ops.size(s) + 1e-6:
                return ("raises_load", s.key, None)
            _replace(w, s, new)
            return None
        assert amount is not None
        if o.kind == "cap_long" and s.role != "long":
            return ("not_long", s.role, "long")
        if o.kind == "cap_km" and s.role not in ops.resizable:
            return ("cap_km_role", s.role, " or ".join(ops.resizable))
        if amount > ops.size(s) + 1e-6:
            return ("raises_load", amount, round(ops.size(s), 1))
        if amount < ops.min_size - 1e-6:
            return ("min_size", amount, ops.min_size)
        new = ops.resize(s, amount)
        if new is None or ops.size(new) > ops.size(s) + 1e-6:
            return ("min_size", amount, ops.min_size)
        _replace(w, s, new)
        return None
    if o.kind == "swap":
        if o.date is None or o.date_b is None or o.date == o.date_b:
            return ("two_dates_required", None, None)
        a, b = _on(weeks, o.date, ops), _on(weeks, o.date_b, ops)
        if not a and not b:
            return ("nothing_to_swap", None, None)
        moving = [s for _w, s in a + b]
        for wk, s in a:
            why = ops.day_ok(s, o.date_b, wk, moving)
            if why is not None:
                return why
        for wk, s in b:
            why = ops.day_ok(s, o.date, wk, moving)
            if why is not None:
                return why
        for _w, s in a:
            s.date = o.date_b
        for _w, s in b:
            s.date = o.date
        return None
    if o.kind == "rest":
        if o.date is None:
            return ("date_required", None, None)
        if any(s.role in ("race", "b_race") and s.date == o.date for w in weeks for s in w.sessions):
            return ("race_day", o.date.isoformat(), None)
        here = _on(weeks, o.date, ops)
        if not here:
            return ("no_session_that_day", o.date.isoformat(), ops.sport)
        if any(_past(s, ctx) for _w, s in here):
            return ("past_day", o.date.isoformat(), ctx.snapshot.today.isoformat())
        for w, s in here:
            w.sessions.remove(s)
        return None
    week = next((w for w in weeks if o.week_start is not None and w.start == o.week_start), None)
    if week is None:
        return ("unknown_week", o.week_start.isoformat() if o.week_start else None, "a Monday of this plan")
    if o.kind == "cap_week_km":
        assert amount is not None
        return _cap_week(week, amount, ctx, ops)
    # long_run_day: the week's long session moves to the weekday (an easy session there takes its day)
    if o.weekday is None:
        return ("weekday_required", None, None)
    long_s = next((s for s in week.sessions if s.role == "long" and mine(s, ops)), None)
    if long_s is None:
        return ("no_long_session", week.start.isoformat(), None)
    if _past(long_s, ctx):
        return ("past_day", long_s.date.isoformat(), ctx.snapshot.today.isoformat())
    day = week.start + dt.timedelta(days=o.weekday)
    others = [s for _w, s in _on(weeks, day, ops) if s is not long_s and s.role == "easy"]
    why = ops.day_ok(long_s, day, week, others)
    if why is not None:
        return why
    for s in others:
        s.date = long_s.date
    long_s.date = day
    return None


def _cap_week(w: pe.Week, limit: float, ctx: pe.Context, ops: SportOps,
              until: Optional[dt.date] = None) -> Optional[Refusal]:
    """Week w's sessions of the sport cut to `limit`: the easy ones first (the longest first; one that would go
    under min_size is dropped), then the long one (dropped under min_size), then the quality ones from the last.
    The sessions up to today (and up to `until`) count but are never cut."""
    def total() -> float:
        return sum(ops.size(s) for s in w.sessions if mine(s, ops))

    planned = total()
    if limit > planned + 1e-6:
        return ("raises_load", limit, round(planned, 1))
    for _ in range(100):
        excess = total() - limit
        if excess <= 1e-6:
            return None
        free = [s for s in w.sessions if mine(s, ops) and not _past(s, ctx) and (until is None or s.date > until)]
        easies = [s for s in free if s.role not in ops.quality_roles and s.role != "long"]
        longs = [s for s in free if s.role == "long"]
        quals = [s for s in free if s.role in ops.quality_roles]
        pick = max(easies, key=lambda x: (ops.size(x), x.key)) if easies else (longs[0] if longs else None)
        if pick is not None:
            new_size = ops.size(pick) - excess
            new = ops.resize(pick, new_size) if new_size >= ops.min_size - 1e-6 else None
            if new is not None and ops.size(new) >= ops.size(pick) - 1e-6:   # no smaller step: drop it
                new = None
            _replace(w, pick, new)
            continue
        if not quals:
            return None
        w.sessions.remove(quals[-1])
    return None


# --- plan_review's accepted caps on a rebuilt bike or swim plan ------------------------------------------------
#
# plan_review stores an accepted cap_week or cut_week of the rides or the swims in the patched version's plan_basis
# (its week's entry: "<sport>_cap_<unit>" and "<sport>_cap_from", the review day), as it stores a run cap in
# "cap_m" and "cap_from". A rebuild of a bike or swim plan reads them back (review_caps), cuts the week's days
# after the review day to the cap with the same order as the review's cut (apply_review_cap), counts the week at
# its cut size in the volume chain, and stores the caps again in its own plan_basis (basis_caps).

REVIEW_UNITS: Dict[str, str] = {"bike": "min", "swim": "m"}   # the review's unit per sport (SportOps.unit's)


def review_cap_keys(sport: str) -> Tuple[str, str]:
    """The plan_basis week-entry keys of a sport's review cap: (the cap in the review's unit, the review day)."""
    return f"{sport}_cap_{REVIEW_UNITS[sport]}", f"{sport}_cap_from"


def review_caps(history: Any, sport: str) -> Dict[dt.date, Tuple[float, dt.date]]:
    """Week start -> (the cap, the review day) of each week the stored version's plan_basis caps for `sport`."""
    basis = history.get("basis") if isinstance(history, dict) else None
    weeks = basis.get("weeks") if isinstance(basis, dict) else None
    if not isinstance(weeks, dict) or sport not in REVIEW_UNITS:
        return {}
    cap_key, from_key = review_cap_keys(sport)
    out: Dict[dt.date, Tuple[float, dt.date]] = {}
    for start, entry in weeks.items():
        if not isinstance(entry, dict):
            continue
        cap = pe._number(entry.get(cap_key))
        try:
            day, since = dt.date.fromisoformat(str(start)), dt.date.fromisoformat(str(entry.get(from_key)))
        except ValueError:
            continue
        if cap is not None and cap >= 0:
            out[day] = (float(cap), since)
    return out


def apply_review_cap(w: pe.Week, ctx: pe.Context, ops: SportOps) -> float:
    """Week w's sessions of the sport after its review day cut to its review cap (pe.SportWeek review_cap and
    review_from; _cap_week's order, plan_review's): the amount it took off, in the sport's unit (0 without a cap
    or when the week is already under it)."""
    sw = w.volumes.get(ops.sport)
    if sw is None or sw.review_cap is None:
        return 0.0
    before = sum(ops.size(s) for s in w.sessions if mine(s, ops))
    _cap_week(w, float(sw.review_cap), ctx, ops, until=sw.review_from)
    w.sessions.sort(key=lambda s: (s.date, s.key))
    return max(0.0, before - sum(ops.size(s) for s in w.sessions if mine(s, ops)))


def basis_caps(weeks: Sequence[pe.Week], sport: str) -> Dict[str, Dict[str, Any]]:
    """Week start -> the plan_basis keys of its review cap, for every week with one (a later rebuild keeps them)."""
    cap_key, from_key = review_cap_keys(sport)
    out: Dict[str, Dict[str, Any]] = {}
    for w in weeks:
        sw = w.volumes.get(sport)
        if sw is not None and sw.review_cap is not None and sw.review_from is not None:
            out[w.start.isoformat()] = {cap_key: float(sw.review_cap), from_key: sw.review_from.isoformat()}
    return out
