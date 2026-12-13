"""Accepted changes on the runs: the inputs from a stored echo, the run caps and the easy-band slowdown."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Mapping, Optional, Tuple

import plan_engine as pe
import plan_fitness

from plan_review.rules import EASY_ROLES, EPS_KM, MAX_EASY_BAND_SLOWDOWN
from plan_review.sessions import _StoredPaces, _bands, _floor_m, _runs, _week_of, _weeks


# --- accepted changes -> a patched version of the stored plan ------------------------------------------------------
#
# The accepted changes patch the stored version the athlete reviewed: every stored session stays as it is (the rest
# of the current week too), and only the sessions a change targets are shortened, dropped or turned into easy runs
# at the bands the stored plan already uses. Nothing is rebuilt from today's numbers.


def overrides_from_echo(items: Any) -> Tuple[pe.Override, ...]:
    """The edits of a PlanInputs.echo()'s "overrides" list. Raises ValueError, KeyError or TypeError when they
    are not an echo."""

    def day(value: Any) -> Optional[dt.date]:
        return dt.date.fromisoformat(str(value)) if value else None

    overrides = []
    for o in items or []:
        weekday = o.get("weekday")
        km_value = o.get("km")
        overrides.append(
            pe.Override(
                kind=str(o["kind"]),
                key=str(o.get("key") or ""),
                date=day(o.get("date")),
                date_b=day(o.get("date_b")),
                week_start=day(o.get("week_start")),
                km=float(km_value) if km_value is not None else None,
                weekday=pe.WEEKDAYS.index(weekday) if isinstance(weekday, str) else None,
                # v4 (step E): a bike or swim plan's edit (its sport, minutes or metres)
                sport=str(o["sport"]) if o.get("sport") else None,
                minutes=float(o["minutes"]) if o.get("minutes") is not None else None,
                m=float(o["m"]) if o.get("m") is not None else None,
            )
        )
    return tuple(overrides)


def inputs_from_echo(echo: Mapping[str, Any]) -> pe.PlanInputs:
    """PlanInputs from PlanInputs.echo() (a stored version's inputs). Raises ValueError or KeyError when the
    stored inputs are not an echo."""

    def day(value: Any) -> Optional[dt.date]:
        return dt.date.fromisoformat(str(value)) if value else None

    overrides = overrides_from_echo(echo.get("overrides"))
    goal = echo.get("goal_time_s")
    course = echo.get("course_id")
    # v4 (step C): the swim inputs the echo lists when they are not their defaults
    swim: Dict[str, Any] = {}
    if echo.get("swim_days") is not None:
        swim["swim_days"] = tuple(pe.WEEKDAYS.index(d) for d in echo["swim_days"])
    if echo.get("long_swim_day") is not None:  # listed only when given (a Sunday too, 1.2 F6)
        swim["long_swim_day"] = pe.WEEKDAYS.index(str(echo["long_swim_day"]))
        swim["long_swim_day_given"] = True
    if echo.get("swim_quality") is not None:
        swim["swim_quality"] = int(echo["swim_quality"])
    if echo.get("max_long_swim_m") is not None:
        swim["max_long_swim_m"] = float(echo["max_long_swim_m"])
    if echo.get("swim_threshold_s") is not None:
        swim["swim_threshold_s"] = float(echo["swim_threshold_s"])
    if echo.get("pool_length_m") is not None:
        swim["pool_length_m"] = float(echo["pool_length_m"])
    # v4 (step D): the triathlon inputs, each echoed only when given
    legs = echo.get("legs_m")
    tri: Dict[str, Any] = {
        "tri_preset": str(echo["tri_preset"]) if echo.get("tri_preset") is not None else None,
        "legs_m": (float(legs[0]), float(legs[1]), float(legs[2])) if legs is not None else None,
        "brick_day": pe.WEEKDAYS.index(str(echo["brick_day"])) if echo.get("brick_day") is not None else None,
    }
    # 1.2.2: a fitness plan's echo has no race field (plan_fitness.echo): its own fields stand in for them
    fit = plan_fitness.echo_fields(echo) if echo.get("goal") == plan_fitness.GOAL else {}
    return pe.PlanInputs(
        race_date=fit.pop("race_date") if fit else dt.date.fromisoformat(str(echo["race_date"])),
        race_distance=str(fit.pop("race_distance") if fit else echo["race_distance"]),
        goal_time_s=int(goal) if goal is not None else None,
        b_races=tuple(
            pe.BRace(dt.date.fromisoformat(str(b["date"])), str(b["kind"])) for b in echo.get("b_races") or []
        ),
        run_days=tuple(pe.WEEKDAYS.index(d) for d in echo["run_days"]),
        rest_days=tuple(pe.WEEKDAYS.index(d) for d in echo["rest_days"]),
        long_run_day=pe.WEEKDAYS.index(str(echo["long_run_day"])),
        # (a fitness plan without runs echoes neither: plan_fitness.echo)
        quality_per_week=plan_fitness.run_quality_from_echo(echo) if fit else int(echo["quality_per_week"]),
        max_long_km=float(echo["max_long_km"] if "max_long_km" in echo or not fit else plan_fitness.RUN_LONG_MAX_KM),
        blocked_dates=tuple(dt.date.fromisoformat(str(d)) for d in echo.get("blocked_dates") or []),
        overrides=tuple(overrides),
        long_share=float(echo.get("long_share", 0.5)),
        course_id=int(course) if course is not None else None,
        easy_band_slowdown=float(echo.get("easy_band_slowdown") or 0.0),
        sport=str(fit.pop("sport") if fit else echo.get("sport") or "run"),
        distance_m=fit.pop("distance_m")
        if fit
        else (float(echo["distance_m"]) if echo.get("distance_m") is not None else None),
        plan_sports=tuple(str(x) for x in echo.get("plan_sports") or ()),
        bike_days=tuple(pe.WEEKDAYS.index(d) for d in echo.get("bike_days") or ()),
        long_ride_day=pe.WEEKDAYS.index(str(echo["long_ride_day"])) if echo.get("long_ride_day") else None,
        bike_quality=int(echo["bike_quality"]) if echo.get("bike_quality") is not None else None,
        max_long_ride_min=float(echo["max_long_ride_min"]) if echo.get("max_long_ride_min") is not None else None,
        quality_given=tuple(str(x) for x in echo.get("quality_given") or ()),  # 1.2 (F5), only when given
        **swim,
        **tri,
        **fit,
    )


def _remake(s: Mapping[str, Any], role: str, meters: float, paces: pe.Paces) -> Dict[str, Any]:
    """Session `s` as `role` over `meters`, at the bands `paces` gives (plan_engine's own session builder)."""
    made = pe.make_session(
        str(s["key"]), dt.date.fromisoformat(str(s["date"])), role, pe.Meters(meters), paces, pe.RULES
    )
    # rule 7's fixed notes after a half-distance triathlon: the first run's stays, the first long run's names
    # its new km (another role drops it)
    note = s.get("note")
    if note == pe.NOTE_SORE:
        made.advice = note
    elif isinstance(note, str) and note and role == "long":
        made.advice = pe.first_long_note(made.distance)
    return pe.session_json(made, paces)


def _totals(week: Dict[str, Any]) -> None:
    runs = _runs(week)
    week["planned_km"] = round(sum(float(s.get("km") or 0.0) for s in runs), 1)
    longs = [float(s.get("km") or 0.0) for s in runs if s.get("role") == "long"]
    week["long_km"] = max(longs) if longs else None
    week["sessions"] = sorted(week.get("sessions") or [], key=lambda s: (str(s.get("date")), str(s.get("key"))))


class _Refused(Exception):
    __module__ = "plan_review"  # log lines name it module.Class (log_privacy): the same in every file of the package

    def __init__(self, rule: str, value: Any, limit: Any) -> None:
        super().__init__(rule)
        self.rule, self.value, self.limit = rule, value, limit


def _week_for(body: Dict[str, Any], start: str, today: dt.date) -> Dict[str, Any]:
    week = _week_of(body, start)
    if week is None or str(week.get("end")) < today.isoformat():
        raise _Refused("past_week", start, today.isoformat())
    return week


def _cap_week(
    body: Dict[str, Any], week: Dict[str, Any], limit_km: float, today: dt.date, done: Optional[Mapping[str, float]]
) -> bool:
    """Cut the week's runs after today to `limit_km` for the whole week, the runs up to today counted as run
    (`done`: the km already run; without it, as planned). Easy runs first, the longest first (dropped below the
    easy minimum), then the long run, then the quality sessions from the last; like plan_engine's week cap."""
    paces = _StoredPaces(_bands(body))
    easy_min = float(pe.RULES["easy_min_km"]) * 1000.0
    fixed = 0.0
    for s in _runs(week):
        if str(s["date"]) < today.isoformat():
            fixed += float(s.get("km") or 0.0) if done is None else float(done.get(str(s["key"]), 0.0))
        elif str(s["date"]) == today.isoformat():
            fixed += float(s.get("km") or 0.0)
    limit = limit_km * 1000.0 - fixed * 1000.0
    changed = False
    for _ in range(40):
        future = [s for s in _runs(week) if str(s["date"]) > today.isoformat()]
        total = sum(float(s.get("km") or 0.0) * 1000.0 for s in future)
        if total <= max(limit, 0.0) + 50.0:
            break
        excess = total - max(limit, 0.0)
        easies = [s for s in future if s.get("role") in EASY_ROLES]
        longs = [s for s in future if s.get("role") == "long"]
        quality = [s for s in future if s.get("role") in pe.QUALITY_ROLES]
        pick = (
            max(easies, key=lambda x: (float(x.get("km") or 0.0), str(x["key"])))
            if easies
            else longs[0]
            if longs
            else quality[-1]
            if quality
            else None
        )
        if pick is None:
            break
        sessions = week["sessions"]
        new_m = _floor_m(float(pick.get("km") or 0.0) * 1000.0 - excess)
        if pick.get("role") in pe.QUALITY_ROLES or new_m < easy_min:
            sessions.remove(pick)
        else:
            sessions[sessions.index(pick)] = _remake(pick, str(pick["role"]), new_m, paces)
        changed = True
    _totals(week)
    return changed


def stored_inputs(body: Mapping[str, Any]) -> Optional[pe.PlanInputs]:
    """The stored plan's inputs (its echo), or None when they are not an echo (a plan of an older release: the
    plan rules then read the general rules)."""
    raw = body.get("inputs")
    try:
        return inputs_from_echo(raw) if isinstance(raw, Mapping) else None
    except (KeyError, TypeError, ValueError):
        return None


def _keep_long_steps(body: Dict[str, Any], today: dt.date, base: Optional[Mapping[str, Any]] = None) -> bool:
    """After a long run got shorter (or was dropped): each later long run the engine's step rule now holds lower
    (plan_engine.stored_run_steps: the last normal week's long run that counts + 2 km, or a reduced week's under
    the peak one) is cut to its limit, so the shortening never breaks the step further on. Only the weeks `base`
    (the stored plan; default `body` as it was) kept the rule in, and only long runs after today; a limit under the
    easy minimum is left (the check then refuses the change). Only lowers; True when a run changed."""
    inputs = stored_inputs(body)
    kept = set(pe.stored_run_steps(base if base is not None else body, inputs)[0])
    easy_min = float(pe.RULES["easy_min_km"])
    changed = False
    for _ in range(len(_weeks(body)) + 1):
        problems = pe.stored_run_steps(body, inputs)[0]
        cut = False
        for start, (_long, limit) in sorted(problems.items()):
            week = _week_of(body, start)
            longs = [s for s in _runs(week or {}) if s.get("role") == "long" and str(s.get("date")) > today.isoformat()]
            km_limit = _floor_m(limit) / 1000.0
            if start in kept or not longs or km_limit < easy_min:
                continue
            long = max(longs, key=lambda s: float(s.get("km") or 0.0))
            cut = _cap_run(body, str(long["date"]), km_limit) or cut
            break  # the next week's limit counts from this one: the chain again
        if not cut:
            break
        changed = True
    return changed


def _cap_run(body: Dict[str, Any], day: str, km: float) -> bool:
    for w in _weeks(body):
        for s in _runs(w):
            if (
                str(s.get("date")) == day
                and s.get("role") in ("easy", "strides", "long")
                and km < float(s.get("km") or 0.0) - EPS_KM
            ):
                if km < float(pe.RULES["easy_min_km"]):
                    raise _Refused("easy_min_km", km, float(pe.RULES["easy_min_km"]))
                w["sessions"][w["sessions"].index(s)] = _remake(
                    s, str(s["role"]), _floor_m(km * 1000.0), _StoredPaces(_bands(body))
                )
                _totals(w)
                return True
    return False


def _make_easy(body: Dict[str, Any], week: Dict[str, Any], s: Dict[str, Any]) -> None:
    week["sessions"][week["sessions"].index(s)] = _remake(
        s, "easy", float(s.get("km") or 0.0) * 1000.0, _StoredPaces(_bands(body))
    )
    _totals(week)


def _long_time_cap(body: Mapping[str, Any], paces: pe.Paces) -> Optional[float]:
    """The longest long run (m, 100 m down) whose minutes at the slow edge of `paces`' long band, as the answer
    shows it (whole seconds per km), stay within the plan's long_max_s (3 h; a 10K 1:45, a 5K 1:30): plan_engine's
    long_time_cap on the stored bands. None without a long band."""
    band = paces.band("long")
    if band is None or band[0] <= 0:
        return None
    try:
        rules = pe.rules_for(pe.RULES, inputs_from_echo(body.get("inputs") or {}))
    except (KeyError, TypeError, ValueError):
        rules = pe.RULES
    slow = float(band[0])
    pace_s = max(1000.0 / slow, float(round(1000.0 / slow)))
    return _floor_m(float(rules["long_max_s"]) * 1000.0 / pace_s)


def _slow_down(body: Dict[str, Any], slowdown: float, today: dt.date) -> bool:
    inputs = body.setdefault("inputs", {})
    current = float(inputs.get("easy_band_slowdown") or 0.0)
    target = min(MAX_EASY_BAND_SLOWDOWN, float(slowdown))
    if target <= current + 1e-9:
        return False
    paces = _StoredPaces(_bands(body), (1 - target) / (1 - current))
    mid = paces.mid("easy")
    # An easy run stays under easy_max_min at the slower band (plan_engine's own cap), so the daily report
    # still reads it as easy, not long.
    cap = _floor_m(mid * float(pe.RULES["easy_max_min"]) * 60.0) if mid is not None else None
    long_cap = _long_time_cap(body, paces)
    for w in _weeks(body):
        for s in _runs(w):
            if str(s["date"]) > today.isoformat() and s.get("role") in ("easy", "strides", "long"):
                meters = float(s.get("km") or 0.0) * 1000.0
                if s.get("role") == "easy" and cap is not None and meters > cap:
                    meters = cap
                if s.get("role") == "long" and long_cap is not None and meters > long_cap:
                    meters = long_cap
                new = _remake(s, str(s["role"]), meters, paces)
                if s.get("role") == "strides":
                    # the timed jogs cover less ground at the slower band and the easy part is rounded down to
                    # 100 m: give that 100 m back when it keeps the stored distance (never longer), so strides
                    # at the easy minimum stay at it
                    more = _remake(s, "strides", meters + 100.0, paces)
                    if (
                        float(new["km"]) < float(s.get("km") or 0.0)
                        and abs(float(more["km"]) - float(s.get("km") or 0.0)) < 1e-9
                    ):
                        new = more
                w["sessions"][w["sessions"].index(s)] = new
        _totals(w)
    inputs["easy_band_slowdown"] = round(target, 3)
    return True
