"""Accepted changes applied to a stored version (apply_changes) and the checks that no edit raises load."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import plan_engine as pe
import plan_sport_overrides as pso

from plan_review.rules import EPS_KM, REVIEW_RULES_VERSION, SPORT_NOUN, SPORT_QUALITY, SPORT_UNITS
from plan_review.sessions import _StoredPaces, _bands, _fmt_u, _runs, _week_of, _weeks, amount_of, plan_sports_of
from plan_review.run_rules import _easy_long_m
from plan_review.run_edits import (
    _Refused,
    _cap_run,
    _cap_week,
    _keep_long_steps,
    _make_easy,
    _remake,
    _slow_down,
    _totals,
    _week_for,
    stored_inputs,
)
from plan_review.sport_edits import _apply_sport_edit, _sport_sessions, sport_cap_key


def _apply_edit(
    body: Dict[str, Any],
    e: Mapping[str, Any],
    today: dt.date,
    done: Optional[Mapping[str, float]],
    stored: Optional[Mapping[str, Any]] = None,
    caps: Optional[Dict[str, float]] = None,
) -> bool:
    """Apply one edit to `body` in place; True when it changed a session. Raises _Refused. A cut_week share is
    of the week's km in `stored` (the version reviewed, default `body`), so two cuts of one week keep the lower
    in either order. caps: week start -> the km a cap_week or cut_week that changed the week cut it to."""
    op = e.get("op")
    if e.get("sport") not in (None, "run"):  # v4: an edit of the rides or the swims, in their own unit
        return _apply_sport_edit(body, e, today, done, stored, caps)
    if op == "easy_band":
        return _slow_down(body, float(e["slowdown"]), today)
    if op == "easy_day":
        day = str(e["date"])
        if day < today.isoformat():
            raise _Refused("past_day", day, today.isoformat())
        for w in _weeks(body):
            for s in _runs(w):
                if str(s.get("date")) == day and s.get("role") in pe.QUALITY_ROLES:
                    _make_easy(body, w, s)
                    return True
        return False
    if op == "easy_long_day":  # A8 (v2): the long run that day becomes an easy run of at most the easy cap
        day = str(e["date"])
        if day < today.isoformat():
            raise _Refused("past_day", day, today.isoformat())
        for w in _weeks(body):
            for s in _runs(w):
                if str(s.get("date")) == day and s.get("role") == "long":
                    meters = _easy_long_m(body, float(s.get("km") or 0.0))
                    w["sessions"][w["sessions"].index(s)] = _remake(s, "easy", meters, _StoredPaces(_bands(body)))
                    _totals(w)
                    _keep_long_steps(body, today, stored)
                    return True
        return False
    if op not in ("cap_week", "cut_week", "cap_long", "easy_quality"):
        raise _Refused("unknown_edit", op, None)
    week = _week_for(body, str(e.get("week_start")), today)
    if op in ("cap_week", "cut_week"):
        if op == "cap_week":
            limit = float(e["km"])
        else:
            base = _week_of(stored, str(e.get("week_start"))) if stored is not None else None
            limit = float((base or week).get("planned_km") or 0.0) * (1 - float(e["share"]))
        long_before = [s for s in _runs(week) if s.get("role") == "long"]
        changed = _cap_week(body, week, round(limit, 1), today, done)
        if changed and caps is not None:
            start = str(week.get("start"))
            caps[start] = min(caps.get(start, round(limit, 1)), round(limit, 1))
        if changed and long_before != [s for s in _runs(week) if s.get("role") == "long"]:
            _keep_long_steps(body, today, stored)
        return changed
    if op == "cap_long":
        long = next((s for s in _runs(week) if s.get("role") == "long" and str(s["date"]) > today.isoformat()), None)
        if long is None or float(e["km"]) >= float(long.get("km") or 0.0) - EPS_KM:
            return False
        changed = _cap_run(body, str(long["date"]), float(e["km"]))
        return _keep_long_steps(body, today, stored) or changed
    changed = False
    for s in list(_runs(week)):
        if s.get("role") in pe.QUALITY_ROLES and str(s["date"]) > today.isoformat():
            _make_easy(body, week, s)
            changed = True
    return changed


def _hard_days(plan: Mapping[str, Any], after: dt.date) -> Set[str]:
    return {
        str(s.get("date"))
        for w in _weeks(plan)
        for s in _runs(w)
        if s.get("hard_or_long", s.get("role") in pe.HARD_ROLES) and str(s.get("date")) > after.isoformat()
    }


def _by_date(plan: Mapping[str, Any], after: dt.date) -> Dict[str, Tuple[float, Optional[float], int]]:
    """Calendar week (Monday) -> (km of runs after `after`, the long run's km, quality sessions)."""
    out: Dict[str, Tuple[float, Optional[float], int]] = {}
    for w in _weeks(plan):
        for s in _runs(w):
            if str(s.get("date")) <= after.isoformat():
                continue
            monday = pe.monday(dt.date.fromisoformat(str(s["date"]))).isoformat()
            total, long, quality = out.get(monday, (0.0, None, 0))
            km = float(s.get("km") or 0.0)
            if s.get("role") == "long":
                long = max(long or 0.0, km)
            out[monday] = (total + km, long, quality + (1 if s.get("role") in pe.QUALITY_ROLES else 0))
    return out


def no_raise(base: Mapping[str, Any], new: Mapping[str, Any], today: dt.date) -> List[str]:
    """Problems when `new` has more load than `base` after today: a calendar week with more km, a longer long
    run or more quality sessions, or a hard-or-long day `base` does not have. Empty: it only holds or
    reduces."""
    problems = []
    a, b = _by_date(base, today), _by_date(new, today)
    for monday, (km, long, quality) in sorted(b.items()):
        km0, long0, quality0 = a.get(monday, (0.0, None, 0))
        if km > km0 + EPS_KM:
            problems.append(f"week of {monday}: {round(km, 1)} km > {round(km0, 1)} km")
        if long is not None and long > (long0 or 0.0) + EPS_KM:
            problems.append(f"week of {monday}: long run {long} km > {long0} km")
        if quality > quality0:
            problems.append(f"week of {monday}: {quality} quality sessions > {quality0}")
    extra = sorted(_hard_days(new, today) - _hard_days(base, today))
    if extra:
        problems.append("new hard or long days: " + ", ".join(extra[:5]))
    return problems


ProblemKey = Tuple[str, str]  # (rule, the week start or the session date it is in)
RUN_RULES = ("long_step", "easy_min_km", "easy_share")


def rule_problems(body: Mapping[str, Any]) -> Dict[ProblemKey, str]:
    """The plan rules a patch that only shortens, drops or eases sessions can break, checked on the stored session
    JSON by the planners' own rules (plan_engine.stored_run_problems, plan_ride.stored_ride_problems,
    plan_swim.stored_swim_problems; review 1.2.4: the review's own copies disagreed with the engine on 6 of the 19
    golden plans), week by week: {(rule, week start or date): detail}. The runs' rules are long_step, easy_min_km
    and easy_share; a ride's and a swim's are named after the sport (bike_long_step, swim_session_min, ...)."""
    import plan_ride
    import plan_swim

    out: Dict[ProblemKey, str] = {}
    for sport in plan_sports_of(body):
        if sport == "run":
            found = pe.stored_run_problems(body, stored_inputs(body))
        elif sport == "bike":
            found = {f"bike_{k}": v for k, v in plan_ride.stored_ride_problems(body).items()}
        else:
            found = {f"swim_{k}": v for k, v in plan_swim.stored_swim_problems(body).items()}
        for rule, items in found.items():
            for key, detail in items.items():
                out[(rule, key)] = detail
    return out


def _later_keys(body: Mapping[str, Any], sport: str, today: dt.date) -> Set[str]:
    """The week starts with a session of `sport` after today, and the dates after today."""
    out: Set[str] = set()
    for w in _weeks(body):
        own = _runs(w) if sport == "run" else _sport_sessions(w, sport)
        for s in own:
            if str(s.get("date")) > today.isoformat():
                out.update({str(w.get("start")), str(s.get("date"))})
    return out


def _joined(problems: Mapping[ProblemKey, str], rules: Iterable[str], later: Set[str]) -> Dict[str, str]:
    grouped: Dict[str, List[str]] = {}
    for (rule, key), detail in sorted(problems.items()):
        if rule in rules and key in later:
            grouped.setdefault(rule, []).append(detail)
    return {k: "; ".join(v[:5]) for k, v in grouped.items()}


def patch_problems(body: Mapping[str, Any], today: dt.date) -> Dict[str, str]:
    """rule_problems of the runs in the weeks with a run after today: {rule: detail} (long_step: a long run over
    the engine's step; easy_min_km: a long run under the easy minimum; easy_share: quality work over 20% of a week's
    time, by distance without paces)."""
    found = {k: v for k, v in rule_problems(body).items() if k[0] in RUN_RULES}
    return _joined(found, RUN_RULES, _later_keys(body, "run", today))


def _review_basis(work: Dict[str, Any], stored: Mapping[str, Any], caps: Mapping[str, float], today: dt.date) -> None:
    """The patched version's plan_basis (what a rebuild grows from, plan_engine.plan_basis): a week the review
    cut counts as planned at its cut size (its base less the km taken off; review_cut_m), and a cap_week or
    cut_week stays with the week (cap_m from the day after cap_from), so a rebuild keeps it and the weeks after
    it never grow from the km it had before the cut."""
    raw = work.get("basis")
    basis: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    raw_weeks = basis.get("weeks")
    weeks: Dict[str, Any] = dict(raw_weeks) if isinstance(raw_weeks, dict) else {}
    before = {str(w.get("start")): w for w in _weeks(stored)}
    for w in _weeks(work):
        start = str(w.get("start"))
        old = before.get(start)
        if old is None:
            continue
        entry: Dict[str, Any] = dict(weeks.get(start) or {})
        planned_before = float(old.get("planned_km") or 0.0)
        removed = (planned_before - float(w.get("planned_km") or 0.0)) * 1000.0
        if removed > EPS_KM * 1000.0:
            entry["review_cut_m"] = float(entry.get("review_cut_m") or 0.0) + removed
            if w.get("kind") == "normal":
                base = entry.get("base_m")
                if isinstance(base, bool) or not isinstance(base, (int, float)):
                    # a plan stored before plan_basis: its target, less what it did not place
                    target = float(w.get("target_km") or 0.0)
                    base = min(target, planned_before + 0.1 * len(_runs(old))) * 1000.0
                # at most the km it has after the cut (what rule 7 or the ACWR cap took off stays no shortfall)
                kept = {str(s.get("key")): float(s.get("km") or 0.0) * 1000.0 for s in _runs(old)}
                raw_built = entry.get("built_m")
                built: Dict[str, Any] = raw_built if isinstance(raw_built, dict) else {}
                no_shortfall = float(entry.get("b_cut_m") or 0.0) + sum(
                    (
                        max(0.0, float(m) - kept.get(str(k), 0.0))
                        for k, m in built.items()
                        if isinstance(m, (int, float)) and not isinstance(m, bool)
                    ),
                    0.0,
                )
                after = float(w.get("planned_km") or 0.0) * 1000.0 + no_shortfall
                entry["base_m"] = max(0.0, min(float(base) - removed, after))
        if start in caps:
            cap = caps[start] * 1000.0
            old_cap = entry.get("cap_m")
            if isinstance(old_cap, (int, float)) and not isinstance(old_cap, bool):
                cap = min(cap, float(old_cap))
            entry.update(cap_m=cap, cap_from=today.isoformat())
        _review_basis_sport(entry, basis, old, w, caps, today)
        if entry:
            weeks[start] = entry
    if weeks:
        basis["weeks"] = weeks
        work["basis"] = basis


def changed_weeks(old: Mapping[str, Any], new: Mapping[str, Any]) -> List[str]:
    """The starts of the weeks whose sessions differ between two versions of a plan."""
    before = {str(w.get("start")): w.get("sessions") for w in _weeks(old)}
    return [str(w.get("start")) for w in _weeks(new) if before.get(str(w.get("start"))) != w.get("sessions")]


def applied_weeks(body: Mapping[str, Any], change_ids: Iterable[str]) -> Dict[str, List[str]]:
    """{change_id: the starts of the weeks it changed} of a patched version (apply_changes' review "weeks"), for
    `change_ids`, so an answer names every week a change alters."""
    review = body.get("review")
    raw = review.get("weeks") if isinstance(review, dict) else None
    weeks: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
    return {c: list(weeks[c]) for c in change_ids if isinstance(weeks.get(c), list)}


def for_day(edits: Iterable[Mapping[str, Any]], day: dt.date) -> bool:
    """Whether a change's edits change the session of `day` itself (rule A8's swap of today): only such an edit names a
    date, every other one names a week and changes later days."""
    return any(str(e.get("date")) == day.isoformat() for e in edits)


def apply_changes(
    body: Mapping[str, Any],
    changes: Sequence[Mapping[str, Any]],
    today: dt.date,
    done: Optional[Mapping[str, float]] = None,
) -> Tuple[Dict[str, Any], List[str], List[Dict[str, Any]], List[str]]:
    """(the stored plan `body` patched with the accepted changes, accepted ids, refused [{change_id, rule,
    value, limit}], applied ids). Each change is tried in order on the plan patched so far: its edits change
    only the sessions after today they target (today's only for an easy_day edit of today); a change whose
    patch breaks a plan rule the stored plan kept (patch_problems) or has more load than the stored plan
    (no_raise: rule raises_load) is undone and refused. Accepted are the applied changes and the ones that
    needed no edit (advice, or the plan already at or below them); applied only those that changed a session.
    A lower cap refused leaves the next one of the same week to apply. The new content_hash covers the patched
    weeks and the inputs (with the easy-band slowdown)."""
    import copy

    stored = dict(body)
    work: Dict[str, Any] = copy.deepcopy(stored)
    before = rule_problems(stored)
    accepted: List[str] = []
    applied: List[str] = []
    refused: List[Dict[str, Any]] = []
    caps: Dict[str, float] = {}
    weeks: Dict[str, List[str]] = {}
    for c in changes:
        cid = str(c["change_id"])
        trial = copy.deepcopy(work)
        trial_caps = dict(caps)
        try:
            changed = False
            for e in c.get("edits") or []:
                changed = _apply_edit(trial, e, today, done, stored, trial_caps) or changed
        except _Refused as exc:
            refused.append({"change_id": cid, "rule": exc.rule, "value": exc.value, "limit": exc.limit})
            continue
        except (KeyError, TypeError, ValueError):
            refused.append({"change_id": cid, "rule": "bad_edit", "value": None, "limit": None})
            continue
        if changed:
            # week by week (review 1.2.4): a rule another week already breaks still holds this one
            new = sorted((k, v) for k, v in rule_problems(trial).items() if k not in before)
            raised = no_raise_all(stored, trial, today)
            if new:
                rule = new[0][0][0]
                refused.append(
                    {
                        "change_id": cid,
                        "rule": rule,
                        "value": "; ".join([v for k, v in new if k[0] == rule][:5]),
                        "limit": "the plan's rules",
                    }
                )
                continue
            if raised:
                refused.append(
                    {"change_id": cid, "rule": "raises_load", "value": raised[0], "limit": "never above the plan"}
                )
                continue
            weeks[cid] = changed_weeks(work, trial)
            work = trial
            caps = trial_caps
            applied.append(cid)
        accepted.append(cid)
    if applied:
        review = dict(work.get("review") or {}) if isinstance(work.get("review"), dict) else {}
        review["rules_version"] = REVIEW_RULES_VERSION
        review["applied"] = list(review.get("applied") or []) + applied
        # every week each change altered: its own target and the later long sessions the step rule held lower
        earlier = review.get("weeks")
        review["weeks"] = {**(earlier if isinstance(earlier, dict) else {}), **weeks}
        work["review"] = review
        _review_basis(work, stored, caps, today)
        work["content_hash"] = pe.content_hash(
            int(work.get("rules_version") or pe.RULES_VERSION), work.get("inputs") or {}, work.get("weeks") or []
        )
    return work, accepted, refused, applied


def _review_basis_sport(
    entry: Dict[str, Any],
    basis: Mapping[str, Any],
    old: Mapping[str, Any],
    week: Mapping[str, Any],
    caps: Mapping[str, float],
    today: dt.date,
) -> None:
    """_review_basis for a bike or swim plan (a plan_basis of that sport alone): the week's accepted cap of the
    rides or swims (pso.review_cap_keys: the cap in minutes or metres, the review day; the lower of an earlier
    cap and this one), so a rebuild keeps it on the days after the review day; and a swim week's base at its cut
    size (base_m less the metres the review took off, at most the metres left), so the weeks after it grow from
    the week as cut (a bike plan's rebuilt weeks grow from the recorded rides)."""
    sport = basis.get("sport")
    if sport not in SPORT_UNITS or "by_sport" in basis:
        return
    key = sport_cap_key(str(sport), str(week.get("start")))
    if key in caps:
        cap_key, from_key = pso.review_cap_keys(str(sport))
        cap = float(caps[key])
        old_cap = entry.get(cap_key)
        if isinstance(old_cap, (int, float)) and not isinstance(old_cap, bool):
            cap = min(cap, float(old_cap))
        entry.update({cap_key: cap, from_key: today.isoformat()})
    base = entry.get("base_m")
    if (
        sport == "swim"
        and week.get("kind") == "normal"
        and isinstance(base, (int, float))
        and not isinstance(base, bool)
    ):
        after = sum(amount_of(s, "swim") for s in _sport_sessions(week, "swim"))
        removed = sum(amount_of(s, "swim") for s in _sport_sessions(old, "swim")) - after
        if removed > EPS_KM * 1000.0:  # as a run week's: at most the metres it has after the cut
            entry["base_m"] = max(0.0, min(float(base) - removed, after))


def sport_patch_problems(body: Mapping[str, Any], sport: str, today: dt.date) -> Dict[str, str]:
    """patch_problems for the rides or swims, in the weeks with one after today: {<sport>_long_step,
    <sport>_session_min, <sport>_easy_share: detail} (the engine's long-session step, a session under the planner's
    smallest, quality work above the sport's share of a week: a ride's time 20%, a swim's metres 30%)."""
    rules = tuple(f"{sport}_{k}" for k in ("long_step", "session_min", "easy_share"))
    found = {k: v for k, v in rule_problems(body).items() if k[0] in rules}
    return _joined(found, rules, _later_keys(body, sport, today))


def all_patch_problems(body: Mapping[str, Any], today: dt.date) -> Dict[str, str]:
    """patch_problems and, for a plan with rides or swims, sport_patch_problems of each (a run-only plan: exactly
    patch_problems)."""
    out = patch_problems(body, today)
    for sport in plan_sports_of(body):
        if sport in SPORT_UNITS:
            out.update(sport_patch_problems(body, sport, today))
    return out


def sport_no_raise(base: Mapping[str, Any], new: Mapping[str, Any], today: dt.date, sport: str) -> List[str]:
    """no_raise for the rides or swims, in their unit: a calendar week with more volume, a longer long session or
    more quality sessions after today, or a hard-or-long day of that sport `base` does not have."""

    def by_week(plan: Mapping[str, Any]) -> Tuple[Dict[str, Tuple[float, Optional[float], int]], Set[str]]:
        weeks: Dict[str, Tuple[float, Optional[float], int]] = {}
        hard: Set[str] = set()
        for w in _weeks(plan):
            for s in _sport_sessions(w, sport):
                if str(s.get("date")) <= today.isoformat():
                    continue
                monday = pe.monday(dt.date.fromisoformat(str(s["date"]))).isoformat()
                total, long, quality = weeks.get(monday, (0.0, None, 0))
                amount = amount_of(s, sport)
                if s.get("role") == "long":
                    long = max(long or 0.0, amount)
                weeks[monday] = (total + amount, long, quality + (1 if s.get("role") in SPORT_QUALITY[sport] else 0))
                if s.get("hard_or_long", s.get("role") in pe.HARD_ROLES):
                    hard.add(str(s.get("date")))
        return weeks, hard

    (a, hard_a), (b, hard_b) = by_week(base), by_week(new)
    problems = []
    eps = 0.05
    noun, nouns = SPORT_NOUN[sport]
    for monday, (amount, long, quality) in sorted(b.items()):
        amount0, long0, quality0 = a.get(monday, (0.0, None, 0))
        if amount > amount0 + eps:
            problems.append(f"week of {monday}: {_fmt_u(amount, sport)} of {nouns} > {_fmt_u(amount0, sport)}")
        if long is not None and long > (long0 or 0.0) + eps:
            problems.append(f"week of {monday}: long {noun} {_fmt_u(long, sport)} > {_fmt_u(long0 or 0.0, sport)}")
        if quality > quality0:
            problems.append(f"week of {monday}: {quality} quality {nouns} > {quality0}")
    extra = sorted(hard_b - hard_a)
    if extra:
        problems.append(f"new hard or long {noun} days: " + ", ".join(extra[:5]))
    return problems


def no_raise_all(base: Mapping[str, Any], new: Mapping[str, Any], today: dt.date) -> List[str]:
    """no_raise and, for a plan with rides or swims, sport_no_raise of each (a run-only plan: exactly no_raise)."""
    out = no_raise(base, new, today)
    for sport in plan_sports_of(base):
        if sport in SPORT_UNITS:
            out += sport_no_raise(base, new, today, sport)
    return out
