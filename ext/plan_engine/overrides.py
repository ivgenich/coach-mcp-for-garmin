"""Overrides (plan_engine, rule 11): the athlete's edits, which only move or reduce load, applied or refused.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from plan_engine.rules import _floor_m, EPS_M, km, Meters, REDUCE_ONLY_OVERRIDES, RULES, WEEKDAYS
from plan_engine.sessions import make_session, Session
from plan_engine.inputs import Override
from plan_engine.weeks import b_long_limit, Context, late_long_limit, Week
from plan_engine.cap import reenforce_acwr
from plan_engine.fill_parts import _adjacent_ok, _mini_days
from plan_engine.fill import _cap_week
from plan_engine.checks import _adjacent_hard_pairs, _classified, _hard_days, _invariant_problems, check_invariants


# --- overrides (Engine v1 item 11) ----------------------------------------------------------------------------


def _find(weeks: Sequence[Week], key: str) -> Optional[Tuple[Week, Session]]:
    for w in weeks:
        for s in w.sessions:
            if s.key == key:
                return w, s
    return None


def _on(weeks: Sequence[Week], day: dt.date) -> List[Tuple[Week, Session]]:
    return [(w, s) for w in weeks for s in w.sessions if s.date == day]


def _refuse(o: Override, rule: str, value: Any = None, limit: Any = None) -> Dict[str, Any]:
    return {"edit": o.echo(), "rule": rule, "value": value, "limit": limit}


# 1.2 (live test A13): an edit that names the A race or a B race (its key, or a day holding only the race) is
# refused with this rule, not as an unknown session
RACE_SESSION_RULE = "race_session"
RACE_SESSION_LIMIT = "the A race and the B races cannot be edited"


def race_named(weeks: Sequence[Week], o: Override, by_date: bool = True) -> Optional[Session]:
    """The A race or B race session that edit `o` names by its key (or, by_date, by its day), else None."""
    for w in weeks:
        for s in w.sessions:
            if s.role not in ("race", "b_race"):
                continue
            if (o.key and s.key == o.key) or (by_date and not o.key and o.date is not None and s.date == o.date):
                return s
    return None


def race_refusal(s: Session, o: Override) -> Dict[str, Any]:
    return _refuse(o, RACE_SESSION_RULE, o.key or s.date.isoformat(), RACE_SESSION_LIMIT)


def _day_ok_for(
    s: Session, day: dt.date, w: Week, weeks: Sequence[Week], ctx: Context, ignore: Sequence[Session] = ()
) -> Optional[Tuple[str, Any, Any]]:
    """None when session `s` may move to `day`, else (rule, value, limit)."""
    if not w.start <= day <= w.end:
        return ("move_within_week", day.isoformat(), f"{w.start.isoformat()}..{w.end.isoformat()}")
    if day.weekday() in ctx.inputs.rest_days:
        return ("rest_days", WEEKDAYS[day.weekday()], "no run on a rest day")
    if day in ctx.inputs.blocked_dates:
        return ("blocked_dates", day.isoformat(), "no run on a blocked date")
    if day <= ctx.snapshot.today:
        return ("past_day", day.isoformat(), ctx.snapshot.today.isoformat())
    if day > ctx.inputs.race_date:  # rule 2: the race week has no run after the race
        return ("after_race", day.isoformat(), ctx.inputs.race_date.isoformat())
    if ctx.event_hard(day) and (day == ctx.inputs.race_date or ctx.b_race_on(day)):
        return ("race_day", day.isoformat(), "no other run on a race day")
    if ctx.fixed_run(day):
        # a plan of several sports hands its own brick runs to the run planner as fixed sessions (own=True):
        # they are the plan's, not the calendar's (owner's second live test)
        if all(f.own for f in ctx.fixed.get(day, ()) if f.sport == "run"):
            return (
                "one_run_per_day",
                day.isoformat(),
                "the plan already has a run that day (the brick run after the long ride)",
            )
        return ("one_run_per_day", day.isoformat(), "a run is already on the calendar")
    if any(o is not s and o not in ignore and o.is_run for _, o in _on(weeks, day)):
        return ("one_run_per_day", day.isoformat(), "the plan already has a run that day")
    mini_cap = float(ctx.rules["b_race"]["mini_taper_max_km"]) * 1000.0
    if day in _mini_days(ctx) and s.distance > mini_cap + EPS_M:  # rule 7: B race week runs
        return ("b_window", km(s.distance), km(mini_cap))
    if s.hard_or_long:
        if ctx.window_factor(day) is not None:
            return ("b_window", day.isoformat(), "only easy runs and strides around a B race")
        limit = late_long_limit(ctx, day, weeks, skip=s) if s.role == "long" else None
        if limit is not None and s.distance > limit + EPS_M:
            return ("peak_long_timing", km(s.distance), km(limit))
        if s.role == "long":  # rule 7: the long runs before and after a B race
            b_limit, soon = b_long_limit(ctx, day, weeks, skip=s)
            if soon is not None:
                return (
                    "b_window",
                    day.isoformat(),
                    f"no long run within {ctx.rules['b_race']['long_after_min_days'][soon.kind]} days after the B race",
                )
            if b_limit is not None and s.distance > b_limit + EPS_M:
                return ("b_window", km(s.distance), km(b_limit))
        hard = _hard_days(weeks, ctx) - {s.date} - {x.date for x in ignore if x.hard_or_long}
        if not _adjacent_ok(day, hard):
            return ("no_adjacent_hard", day.isoformat(), "no two hard-or-long days in a row")
    return None


def checkpoint(weeks: List[Week], ctx: Context) -> Callable[[], None]:
    """What one override edit may change (each week's sessions and planned-ratio fields, the cap's basis, the
    warnings), saved now; the function returned puts it back. The run and the sport override loops share it
    (1.4.1 review R14): a new Week field an edit can change is added here once."""
    saved = [copy.deepcopy(w.sessions) for w in weeks]
    saved_from = [(w.acwr_from, w.acwr_held, copy.deepcopy(w.acwr_ops), w.acwr_first) for w in weeks]
    saved_cap = (dict(ctx.cap_as), dict(ctx.cap_ghosts))
    saved_warnings = len(ctx.warnings)

    def restore() -> None:
        for w, sessions, was_w in zip(weeks, saved, saved_from):
            w.sessions = sessions
            w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = was_w
        ctx.cap_as, ctx.cap_ghosts = saved_cap
        del ctx.warnings[saved_warnings:]

    return restore


def apply_overrides(
    weeks: List[Week], ctx: Context, relaxed: bool = True
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The coach critic's overrides, one at a time and in order. Each is checked by its own rule first; then
    every invariant runs, and an edit that adds a problem the plan did not have before it (any rule, any week:
    a rule some other week already breaks never hides a new break of it; on a rebuilt plan the problems only
    the days up to today cause are not the edit's) is undone and refused with that rule.
    ([applied edits], [{edit, rule, value, limit}]). relaxed: the warning override_relaxed on the final plan
    (False: the caller warns, plan_multi after all its sports' edits)."""
    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    base = (
        relaxed_set(weeks, ctx)
        if relaxed and any(o.kind in REDUCE_ONLY_OVERRIDES for o in ctx.inputs.overrides)
        else None
    )
    reduced: List[Tuple[Override, Optional[dt.date], Set[Tuple[str, str]]]] = []
    running = set(base) if base is not None else set()  # the relaxed problems after the edits so far
    for o in ctx.inputs.overrides:
        restore = checkpoint(weeks, ctx)
        before = _open_problems(weeks, ctx)
        reduce_only = o.kind in REDUCE_ONLY_OVERRIDES
        was = {s.key: (w, s) for w in weeks for s in w.sessions}
        ok, no = _apply_one(weeks, ctx, o)
        if ok and o.kind in REDUCE_ONLY_OVERRIDES:
            # item 12: the cap keeps counting what this edit changed or removed as it was, so easing a run never
            # makes the cap cut another one (a smaller session lowers the chronic load of the days after it)
            now = {s.key: s for w in weeks for s in w.sessions}
            for key, (w, s) in was.items():
                if key not in now:
                    old = ctx.cap_as.pop(key, s)
                    ctx.cap_ghosts[key] = (w, dataclasses.replace(old, date=s.date))
                elif now[key] is not s:
                    ctx.cap_as.setdefault(key, s)
        elif ok:
            reenforce_acwr(weeks, ctx)  # a moved session can raise a later day's planned ratio
        if ok:
            after = sorted(_open_problems(weeks, ctx) - before)
            if after:
                restore()
                rule = after[0][0]
                refused.append(_refuse(o, rule, "; ".join([p for r, p in after if r == rule][:5]), "the plan's rules"))
                continue
            if base is not None:
                # owner's second live test (N3): what this edit added, so override_relaxed names its own
                cur = relaxed_set(weeks, ctx)
                if reduce_only:
                    reduced.append((o, edit_day(o, was), cur - running))
                running = cur
            elif reduce_only:
                reduced.append((o, edit_day(o, was), set()))
            ctx.applied_overrides.append(o)
        applied += ok
        refused += no
    if base is not None and reduced:
        ctx.warnings.extend(
            relaxed_warnings(reduced, weeks, base, relaxed_set(weeks, ctx), float(ctx.rules["easy_share_min"]))
        )
    if applied:
        # re-review of the owner's second live test: a week whose long run an edit removed no longer says where
        # that long run moved (long_moved stayed after a rest on the day it had moved to)
        bare = {w.start.isoformat() for w in weeks if not any(s.role == "long" for s in w.sessions)}
        ctx.warnings[:] = [
            x for x in ctx.warnings if not (x["id"] == "long_moved" and x["dates"][:1] and x["dates"][0] in bare)
        ]
    return applied, refused


def _open_problems(weeks: List[Week], ctx: Context) -> Set[Tuple[str, str]]:
    """(rule, problem) of every failing invariant of the plan as it stands; a rebuilt plan's: the ones
    merged_invariants fails it for (not the days up to today's own)."""
    chk = {"_check": {"weeks": weeks, "ctx": ctx}}
    if ctx.rebuilt:
        return {(i["id"], p) for i, new, _old in _classified(chk, ctx.rules) for p in new}
    return {
        (i["id"], p)
        for i in _invariant_problems(chk, ctx.rules)
        if not i["ok"]
        for p in (i.get("problems") or [i["detail"]])
    }


# Rules a reduce-only override never breaks (the invariants count what it changed as it was, _as_built_week):
# what it does to them on the plan as it is becomes the warning override_relaxed on the edited week.
RELAXED_BY_REDUCING = ("long_cap", "long_step", "easy_share")


def _relaxed_problems(weeks: Sequence[Week], ctx: Context) -> Dict[str, Set[str]]:
    """{rule: problems} of RELAXED_BY_REDUCING on the plan exactly as it is (no session counted as built)."""
    inv = check_invariants({"_check": {"weeks": weeks, "ctx": ctx}}, ctx.rules, as_built=False)
    return {
        i["id"]: set(filter(None, i["detail"].split("; ")))
        for i in inv
        if i["id"] in RELAXED_BY_REDUCING and not i["ok"]
    }


def relaxed_set(weeks: Sequence[Week], ctx: Context) -> Set[Tuple[str, str]]:
    """(rule, problem) of RELAXED_BY_REDUCING on the plan exactly as it is."""
    return {(rule, p) for rule, problems in _relaxed_problems(weeks, ctx).items() for p in problems}


def edit_day(o: Override, was: Mapping[str, Tuple[Week, Session]]) -> Optional[dt.date]:
    """The day (or week's Monday) edit `o` names: its week_start or date, else the day of the session its key
    named before the edit (`was`)."""
    day = o.week_start or o.date
    if day is None and o.key:
        found = was.get(o.key)
        day = found[1].date if found is not None else None
    return day


# 1.2 (live test A12, B13): each rule override_relaxed names, in plain words; {pct}: the sport's easy share
RELAXED_LABELS = {
    "long_cap": "the long session over its cap",
    "long_step": "the long session's step from the last one",
    "easy_share": "under {pct}% of the week easy",
    "growth_cap": "the week's growth over its cap",
    "no_makeup": "the week after a reduced one over its cap",
    "deload_depth": "the deload week over its share",
    "a_taper": "the taper or race week over its share",
    "peak_ceiling": "over the peak week's ceiling",
    "peak_long_timing": "a long session too close to the race",
    "deload_cadence": "too many normal weeks in a row",
    "acwr_cap": "the acute:chronic ratio over its limit",
    "b_windows": "over the B race week's share",
}
_PROBLEM_WEEK = re.compile(r"week (\d+):")
_PROBLEM_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})")
_PROBLEM_WHERE = re.compile(r"^(week \d+|\d{4}-\d{2}-\d{2}):")


def _same_problem(rule: str, p: str) -> Tuple[str, str, str]:
    """(rule, where, what) of an invariant's problem with its numbers left out: the same break of the same week
    or day whatever its value and limit, so a later edit that changed its numbers did not add it."""
    m = _PROBLEM_WHERE.match(p)
    where = m.group(1) if m else ""
    return rule, where, re.sub(r"[0-9.]+", "#", p[m.end() :] if m else p)


def relaxed_warnings(
    reduced: Sequence[Tuple[Any, ...]],
    weeks: Sequence[Week],
    before: Set[Tuple[str, str]],
    now: Set[Tuple[str, str]],
    easy_share_min: float,
) -> List[Dict[str, Any]]:
    """The warnings override_relaxed of the reduce-only edits that applied (each with its day, edit_day), from the
    plan as it is once every edit applied (`now`; `before`: before the first edit): one per edited week, naming
    the problems the edits added in the weeks they touch, the edited week up to the next normal week and the next
    normal week with a long session (the weekly growth and the long session's step count from the edited week
    there). A problem of a later week only follows
    from the chain counted from the reduced week as it is, which the plan does not do (it counts the session as
    built), so it is not named. Live test A12: the warning was computed after each edit, so a later edit could
    make it untrue ("no easy run" in a week a later edit had given one); B13: weeks the edit does not touch.
    Each entry of `reduced` is (edit, its day) or (edit, its day, the problems applying it added, in order): a
    problem goes to the first edit that added it (the same break of the same week, _same_problem) whose weeks
    reach it (owner's second live test N3: it went to the
    latest edited week whose weeks reached it, so a rest took the long step a week cap made the week before, and an
    easy edit that changed no minutes the growth a rest made two weeks before); one an edit added beyond its weeks
    is not named (the chain above); one no edit added alone goes to the latest edited week that reaches it."""
    new = sorted(now - before)
    if not new:
        return []
    numbers = {w.number: n for n, w in enumerate(weeks)}

    def index_of(day: Optional[dt.date]) -> Optional[int]:
        return next((n for n, w in enumerate(weeks) if day is not None and w.start <= day <= w.end), None)

    edited: Dict[int, List[Override]] = {}
    added: List[Tuple[int, Set[Tuple[str, str]]]] = []  # (edited week, what the edit added), in edit order
    for entry in reduced:
        o, day = entry[0], entry[1]
        n = index_of(day)
        if n is not None:
            edited.setdefault(n, []).append(o)
            if len(entry) > 2:
                added.append((n, set(entry[2])))
    if not edited:
        return []

    def nxt(t: int, need_long: bool) -> int:
        return next(
            (
                n
                for n in range(t + 1, len(weeks))
                if weeks[n].kind == "normal" and (not need_long or any(s.role == "long" for s in weeks[n].sessions))
            ),
            t,
        )

    # the next normal week (growth) and the next normal week with a long session (its step: after a gap too)
    span = {t: max(nxt(t, False), nxt(t, True)) for t in edited}
    found: Dict[int, List[str]] = {}
    pct = int(round(100 * easy_share_min))
    for rule, p in new:
        m = _PROBLEM_WEEK.match(p)
        if m:
            j = numbers.get(int(m.group(1)))
        else:
            d = _PROBLEM_DAY.match(p)
            j = index_of(dt.date.fromisoformat(d.group(1))) if d else max(edited)
        causes = [t for t, adds in added if _same_problem(rule, p) in {_same_problem(*x) for x in adds}]
        if causes:
            owner = next((t for t in causes if j is not None and t <= j <= span[t]), None)
        else:
            owner = max((t for t in edited if j is not None and t <= j <= span[t]), default=None)
        if owner is not None:
            plain = (
                ""
                if rule == "easy_share" and "% easy" not in p
                else f" ({RELAXED_LABELS.get(rule, rule).format(pct=pct)})"
            )  # "no easy run" says it already
            found.setdefault(owner, []).append(f"{rule}: {p}{plain}")
    out = []
    for t in sorted(found):
        kinds = ", ".join(dict.fromkeys(o.kind for o in edited[t]))
        out.append(
            {
                "id": "override_relaxed",
                "dates": [weeks[t].start.isoformat(), weeks[t].end.isoformat()],
                "detail": f"{kinds} below the plan's rules, as the plan now is (the weeks after count the "
                f"sessions as built): " + "; ".join(found[t][:5]),
            }
        )
    return out


def _history_refusal(o: Override, weeks: Sequence[Week], ctx: Context) -> Optional[Dict[str, Any]]:
    """A rebuilt plan's days up to today are history: an edit of one of their sessions (or of a week that
    ended by today) is refused (past_day)."""
    hit: List[Session] = []
    if o.key:
        found = _find(weeks, o.key)
        hit += [found[1]] if found is not None else []
    for day in (o.date, o.date_b):
        if day is not None and o.kind != "move":
            hit += [s for _w, s in _on(weeks, day)]
    if o.kind in ("cap_week_km", "long_run_day") and o.week_start is not None:
        hit += [s for w in weeks if w.start == o.week_start and w.history for s in w.sessions]
        if o.kind == "long_run_day":
            hit += [s for w in weeks if w.start == o.week_start for s in w.sessions if s.role == "long"]
    past = next((s for s in hit if s.history), None)
    if past is None:
        return None
    return _refuse(o, "past_day", past.date.isoformat(), ctx.snapshot.today.isoformat())


def _apply_one(weeks: List[Week], ctx: Context, edit: Override) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    paces, r = ctx.paces, ctx.rules
    past = _history_refusal(edit, weeks, ctx)
    if past is not None:
        return applied, [past]
    if edit.sport not in (None, "run") or edit.minutes is not None or edit.m is not None:  # v4 (step E)
        return applied, [
            _refuse(
                edit,
                "not_for_sport",
                edit.sport or ("bike" if edit.minutes is not None else "swim"),
                "run (this plan's sport; km)",
            )
        ]
    for o in (edit,):
        if o.kind == "cap_long":
            found = _run_on(weeks, o.date) if o.date is not None else (_find(weeks, o.key) if o.key else None)
            race = race_named(weeks, o) if found is None or found[1].role in ("race", "b_race") else None
            if race is not None:
                refused.append(race_refusal(race, o))
                continue
            if found is None or found[1].role in ("race", "b_race"):
                refused.append(
                    _refuse(
                        o,
                        "unknown_session",
                        o.date.isoformat() if o.date else (o.key or None),
                        "a day with a long run (or its key) of this plan",
                    )
                )
                continue
            w, s = found
            why_long = _cap_long_refusal(o, s)
            if why_long:
                refused.append(_refuse(o, *why_long))
                continue
            assert o.km is not None
            # this long run only: the week's other sessions keep their km (no cut, no make-up)
            w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, "long", _floor_m(o.km * 1000.0), paces, r)
            applied.append(o.echo())
        elif o.kind in ("move", "easy", "cap_km"):
            found = _find(weeks, o.key) if o.key or o.kind == "move" else _run_on(weeks, o.date)
            race = (
                race_named(weeks, o, by_date=o.kind != "move")
                if found is None or found[1].role in ("race", "b_race")
                else None
            )
            if race is not None:
                refused.append(race_refusal(race, o))
                continue
            if found is None or found[1].role in ("race", "b_race"):
                refused.append(
                    _refuse(
                        o,
                        "unknown_session",
                        o.key or (o.date.isoformat() if o.date else None),
                        "a session key (or a day with a run) of this plan",
                    )
                )
                continue
            w, s = found
            if o.kind == "move":
                if o.date is None:
                    refused.append(_refuse(o, "date_required"))
                    continue
                why = _day_ok_for(s, o.date, w, weeks, ctx)
                if why:
                    refused.append(_refuse(o, *why))
                    continue
                s.date = o.date
            elif o.kind == "cap_km":
                why_cap = _cap_km_refusal(o, s)
                if why_cap:
                    refused.append(_refuse(o, *why_cap))
                    continue
                assert o.km is not None
                w.sessions[w.sessions.index(s)] = make_session(s.key, s.date, s.role, _floor_m(o.km * 1000.0), paces, r)
            else:
                if s.role in ("easy",):
                    refused.append(_refuse(o, "already_easy", s.key))
                    continue
                cap = Meters(float(r["easy_max_km"]) * 1000.0)
                mid = paces.mid("easy")
                if mid is not None:
                    cap = Meters(min(cap, mid * float(r["easy_max_min"]) * 60.0))
                new = make_session(s.key, s.date, "easy", _floor_m(min(s.distance, cap)), paces, r)
                w.sessions[w.sessions.index(s)] = new
            applied.append(o.echo())
        elif o.kind == "swap":
            if o.date is None or o.date_b is None or o.date == o.date_b:
                refused.append(_refuse(o, "two_dates_required"))
                continue
            a = [(w, s) for w, s in _on(weeks, o.date) if s.role not in ("race", "b_race")]
            b = [(w, s) for w, s in _on(weeks, o.date_b) if s.role not in ("race", "b_race")]
            if not a and not b:
                refused.append(_refuse(o, "nothing_to_swap"))
                continue
            moving = [s for _, s in a + b]
            problem = None
            for wk, s in a:
                problem = problem or _day_ok_for(s, o.date_b, wk, weeks, ctx, ignore=moving)
            for wk, s in b:
                problem = problem or _day_ok_for(s, o.date, wk, weeks, ctx, ignore=moving)
            if problem is None:
                # adjacency once both moved: only a pair the swap creates (owner's Claude-app test, 3b: every pair
                # of the week was counted, so a swap of two easy runs failed for the hard days already beside each
                # other). A plan of several sports (ctx.layout) leaves it to the plan-wide no_adjacent_hard, with
                # D5's groups and the long pair: this planner's calendar holds the other sports' sessions with no
                # groups (a swap of two easy runs between a long swim and a quality swim was refused, while the
                # same swap of the swims alone was applied)
                pairs_before = set(_adjacent_hard_pairs(weeks, ctx))
                for _, s in a:
                    s.date = o.date_b
                for _, s in b:
                    s.date = o.date
                if ctx.layout is None and set(_adjacent_hard_pairs(weeks, ctx)) - pairs_before:
                    for _, s in a:
                        s.date = o.date
                    for _, s in b:
                        s.date = o.date_b
                    problem = (
                        "no_adjacent_hard",
                        f"{o.date.isoformat()},{o.date_b.isoformat()}",
                        "no two hard-or-long days in a row",
                    )
            if problem:
                refused.append(_refuse(o, *problem))
                continue
            applied.append(o.echo())
        elif o.kind == "rest":
            if o.date is None:
                refused.append(_refuse(o, "date_required"))
                continue
            if any(s.role in ("race", "b_race") for _w, s in _on(weeks, o.date)):
                refused.append(_refuse(o, "race_day", o.date.isoformat()))
                continue
            here = [(w, s) for w, s in _on(weeks, o.date) if s.role not in ("race", "b_race")]
            if not here:
                refused.append(_refuse(o, "no_run_that_day", o.date.isoformat()))
                continue
            for w, s in here:
                w.sessions.remove(s)
            applied.append(o.echo())
        elif o.kind == "cap_week_km":
            w2 = next((w for w in weeks if o.week_start is not None and w.start == o.week_start), None)
            if w2 is None or o.km is None:
                refused.append(
                    _refuse(
                        o, "unknown_week", o.week_start.isoformat() if o.week_start else None, "a Monday of this plan"
                    )
                )
                continue
            planned = km(sum(s.distance for s in w2.sessions if s.counts))
            if o.km > planned:
                refused.append(_refuse(o, "raises_load", o.km, planned))
                continue
            _cap_week(w2, Meters(o.km * 1000.0), ctx)
            applied.append(o.echo())
        else:  # long_run_day
            w3 = next((w for w in weeks if o.week_start is not None and w.start == o.week_start), None)
            if w3 is None or o.weekday is None:
                refused.append(
                    _refuse(
                        o, "unknown_week", o.week_start.isoformat() if o.week_start else None, "a Monday of this plan"
                    )
                )
                continue
            long_s = next((s for s in w3.sessions if s.role == "long"), None)
            if long_s is None:
                refused.append(_refuse(o, "no_long_run", o.week_start.isoformat() if o.week_start else None))
                continue
            day = w3.start + dt.timedelta(days=o.weekday)
            others = [s for _, s in _on(weeks, day) if s is not long_s and s.role in ("easy", "strides")]
            why = _day_ok_for(long_s, day, w3, weeks, ctx, ignore=others)
            if why:
                refused.append(_refuse(o, *why))
                continue
            for s in others:  # the easy run that day changes place with the long run
                s.date = long_s.date
            long_s.date = day
            applied.append(o.echo())
    for w in weeks:
        w.sessions.sort(key=lambda s: (s.date, s.key))
    return applied, refused


def _run_on(weeks: Sequence[Week], day: Optional[dt.date]) -> Optional[Tuple[Week, Session]]:
    """The plan's run on `day` (an override that names a day instead of a key), or None."""
    if day is None:
        return None
    return next(((w, s) for w, s in _on(weeks, day) if s.is_run and s.role not in ("race", "b_race")), None)


def _cap_km_refusal(o: Override, s: Session) -> Optional[Tuple[str, Any, Any]]:
    """None when cap_km may shorten session `s` to o.km, else (rule, value, limit): only easy, strides and long
    runs, never longer than planned, never under the easy minimum (a rest override drops a run)."""
    if o.km is None:
        return ("km_required", None, None)
    if s.role not in ("easy", "strides", "long"):
        return ("cap_km_role", s.role, "easy, strides or long")
    if o.km * 1000.0 > s.distance + EPS_M:
        return ("raises_load", o.km, km(s.distance))
    if o.km < float(RULES["easy_min_km"]):
        return ("easy_min_km", o.km, float(RULES["easy_min_km"]))
    return None


def _cap_long_refusal(o: Override, s: Session) -> Optional[Tuple[str, Any, Any]]:
    """None when cap_long may shorten session `s` to o.km, else (rule, value, limit): a long run only, never
    longer than planned, never under the easy minimum (the shortest run the engine plans)."""
    if o.km is None:
        return ("km_required", None, None)
    if s.role != "long":
        return ("not_long_run", s.role, "long")
    if o.km * 1000.0 > s.distance + EPS_M:
        return ("raises_load", o.km, km(s.distance))
    if o.km < float(RULES["easy_min_km"]):
        return ("easy_min_km", o.km, float(RULES["easy_min_km"]))
    return None
