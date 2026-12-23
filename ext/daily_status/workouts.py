"""The calendar and workout classification: schedule entries, workout steps and their targets, hard and long
workouts, and which planned workouts are done."""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional, Tuple, cast

import status_common as sc
import text_hygiene as th

from daily_status.consts import (
    ATHLETE_FIELDS,
    THRESHOLDS,
    _EASY_STEP_TYPES,
    _HARD_NAME_RE,
    _HARD_ZONE,
    _RACE_WORD_RE,
    _RANGE_RULES,
    _SHAKEOUT_RE,
    _SOFT_NAME_RE,
    _TARGET_KINDS,
)
from daily_status.extract import (
    _first_positive,
    _fmt_threshold,
    _km,
    _minutes,
    _text,
)


# --- schedule and workout classification --------------------------------------


def schedule_query(start: str, end: str) -> Dict[str, str]:
    """The calendar query upstream's get_scheduled_workouts sends (dates are validated)."""
    return {"query": f'query{{workoutScheduleSummariesScalar(startDate:"{start}", endDate:"{end}")}}'}


def schedule_entries(payload: Any) -> Optional[List[Dict[str, Any]]]:
    """Scheduled workouts from the GraphQL answer, rest days left out.

    None when the answer carries no "data" object or any "errors" (a GraphQL error), as
    weekly_status.parse_schedule reads it: a null field beside an error is an unknown calendar, not an empty
    one (1.4.1 review C27; the plan writer reads "empty" as "none of our workouts are on it").
    """
    if not isinstance(payload, dict) or payload.get("errors") or not isinstance(payload.get("data"), dict):
        return None
    items = payload["data"].get("workoutScheduleSummariesScalar") or []
    if not isinstance(items, list):
        return None
    return [e for e in items if isinstance(e, dict) and not e.get("isRestDay")]


def _repeat_count(step: Dict[str, Any]) -> int:
    count = sc.num(step.get("repeat_count"))
    if count is None and step.get("end_condition") == "iterations":
        count = sc.num(step.get("end_condition_value"))
    return int(count) if count is not None and count >= 1 else 1


def leaf_steps(curated: Optional[Dict[str, Any]]) -> Iterator[Tuple[Dict[str, Any], int]]:
    """(step, times it runs) for every executable step of a curated workout.

    Repeat groups are flattened and their counts multiplied (nested repeats too).
    """

    def walk(steps: Any, times: int) -> Iterator[Tuple[Dict[str, Any], int]]:
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            if isinstance(step.get("steps"), list) and step["steps"]:
                yield from walk(step["steps"], times * _repeat_count(step))
            elif step.get("type") != "repeat":
                yield step, times

    for segment in (curated or {}).get("segments") or []:
        if isinstance(segment, dict):
            yield from walk(segment.get("steps"), 1)


# A workout's steps for analyze_activity (1.4.0): the same walk as leaf_steps, but in the order a watch runs them
# and with the step numbers a lap carries. No rule of this module reads them.
MAX_EXECUTED_STEPS = 500


def executed_steps(curated: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The executable steps of a curated workout in the order they run: a repeat group's steps once per round
    (nested repeats too), at most MAX_EXECUTED_STEPS."""
    out: List[Dict[str, Any]] = []

    def walk(steps: Any) -> None:
        for step in steps if isinstance(steps, list) else []:
            if len(out) >= MAX_EXECUTED_STEPS:
                return
            if not isinstance(step, dict):
                continue
            if isinstance(step.get("steps"), list) and step["steps"]:
                for _ in range(min(_repeat_count(step), MAX_EXECUTED_STEPS)):
                    walk(step["steps"])
            elif step.get("type") != "repeat":
                out.append(step)

    for segment in (curated or {}).get("segments") or []:
        if isinstance(segment, dict):
            walk(segment.get("steps"))
    return out


def step_index_maps(curated: Optional[Dict[str, Any]]) -> Dict[str, Dict[int, Dict[str, Any]]]:
    """{ordering: {step number: executable step}} for the step number Garmin puts on a lap (wktStepIndex).

    Two orderings, since Garmin does not document which one a lap uses: "fit", the FIT file's workout_step list
    (0-based; a repeat group's steps first, then the repeat step itself), and "garmin", Garmin's stepOrder less
    one (0-based, the repeat group before its steps)."""
    fit: Dict[int, Dict[str, Any]] = {}
    garmin: Dict[int, Dict[str, Any]] = {}
    counter = {"fit": 0, "garmin": 0}

    def walk(steps: Any) -> None:
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            order = sc.num(step.get("order"))
            group = isinstance(step.get("steps"), list) and bool(step["steps"])
            if order is not None and order >= 1 and not group and step.get("type") != "repeat":
                garmin[int(order) - 1] = step
            if group:
                walk(step["steps"])
                counter["fit"] += 1  # the repeat step comes after the steps it repeats
            elif step.get("type") == "repeat":
                counter["fit"] += 1
            else:
                fit[counter["fit"]] = step
                counter["fit"] += 1

    for segment in (curated or {}).get("segments") or []:
        if isinstance(segment, dict):
            walk(segment.get("steps"))
    return {"fit": fit, "garmin": garmin}


def step_range_bounds(step: Dict[str, Any], label: str) -> Tuple[Optional[float], Optional[float]]:
    """(low, high) of the range step_ranges() yielded with this label: the step's own two values, low first."""
    prefix = "secondary_" if label else ""
    low = sc.num(step.get(f"{prefix}target_value_low"))
    high = sc.num(step.get(f"{prefix}target_value_high"))
    if low is None or high is None:
        return None, None
    return (low, high) if low <= high else (high, low)


def _sum_distance_m(leaves: List[Tuple[Dict[str, Any], int]]) -> Optional[float]:
    """Meters of the steps that end on distance (status_common.step_distance_m: meters in every pool),
    or None when no step does."""
    values = [
        (sc.step_distance_m(step) or 0.0) * times
        for step, times in leaves
        if step.get("end_condition") == "distance" and sc.num(step.get("end_condition_value")) is not None
    ]
    return sum(values) if values else None


def _rests_counted_as_meters(meters: Optional[float], leaves: List[Tuple[Dict[str, Any], int]]) -> Optional[float]:
    """A swim's real meters when its estimate also counts the seconds of its timed steps, else None.

    TrainingPeaks sends such swims: 2,800 m of steps with 1,025 s of rests arrive as 3,825 m. Only that exact sum
    (within 1 m) is corrected; any other difference leaves Garmin's estimate as it is.
    """
    swum = _sum_distance_m(leaves)
    timed = sum(
        (sc.num(step.get("end_condition_value")) or 0.0) * times
        for step, times in leaves
        if step.get("end_condition") == "time"
    )
    if meters is None or not swum or timed <= 1.0 or abs(meters - swum - timed) > 1.0:
        return None
    return swum


def _total_seconds(leaves: List[Tuple[Dict[str, Any], int]]) -> Optional[float]:
    """A workout's duration from its steps, only when every step ends on time.

    The timed steps alone are not the duration: a swim of distance repeats
    with timed rests would show just its rests, and a lap-button step has no
    length at all. Then the duration is unknown.
    """
    total = 0.0
    for step, times in leaves:
        value = sc.num(step.get("end_condition_value"))
        if step.get("end_condition") != "time" or value is None:
            return None
        total += value * times
    return total if leaves else None


def _target_kind(table: Dict[str, str], value: Any) -> Optional[str]:
    return table.get(value) if isinstance(value, str) else None


def step_ranges(step: Dict[str, Any]) -> Iterator[Tuple[str, str, float, Optional[str]]]:
    """(label, kind, midpoint, unit) of each explicit low/high target of a step, primary first."""
    for prefix, label in (("", ""), ("secondary_", "secondary ")):
        kind = _target_kind(_TARGET_KINDS, step.get(f"{prefix}target_type"))
        if not kind or step.get(f"{prefix}target_zone") is not None:
            continue
        low = sc.num(step.get(f"{prefix}target_value_low"))
        high = sc.num(step.get(f"{prefix}target_value_high"))
        if low is None or high is None or low <= 0 or high <= 0:
            continue
        yield label, kind, (low + high) / 2, _text(step.get(f"{prefix}target_value_unit"))


def range_reference(kind: str, sport: str, unit: Optional[str]) -> Optional[str]:
    """What a range target is compared with.

    An athlete threshold key, "percent_ftp" (a range already in % FTP), or
    None when no threshold applies and the repeat fallback decides: swim
    pace, speed on a bike, watts outside cycling (cycling FTP does not fit
    running power), heart rate in percent.
    """
    if unit == "percent":
        return "percent_ftp" if kind == "power" else None
    if kind == "power":
        return "ftp_w" if sport == "bike" else None
    if kind == "HR":
        return "lt_hr"
    return "lt_speed_mps" if sport == "run" else None


def _counted_steps(cur: Optional[Dict[str, Any]]) -> Iterator[Tuple[Dict[str, Any], int]]:
    for step, times in leaf_steps(cur):
        if step.get("type") not in _EASY_STEP_TYPES:
            yield step, times


def thresholds_needed(workouts: List[Tuple[str, Optional[Dict[str, Any]]]]) -> List[str]:
    """Athlete thresholds the range targets of these (sport, curated workout) pairs need."""
    found = {
        range_reference(kind, sport, unit)
        for sport, cur in workouts
        for step, _ in _counted_steps(cur)
        for _, kind, _, unit in step_ranges(step)
    }
    return [key for key, _ in ATHLETE_FIELDS if key in found]


def _has_valueless_target(step: Dict[str, Any]) -> bool:
    """An intensity target (primary or secondary) with no zone number and no usable low/high pair.

    Swim workouts arrive like this (pace.zone, nothing else): the step's
    intensity is unknown, not easy.
    """
    for prefix in ("", "secondary_"):
        if not _target_kind(_TARGET_KINDS, step.get(f"{prefix}target_type")):
            continue
        if step.get(f"{prefix}target_zone") is not None:
            continue
        low = sc.num(step.get(f"{prefix}target_value_low"))
        high = sc.num(step.get(f"{prefix}target_value_high"))
        if low is None or high is None or low <= 0 or high <= 0:
            return True
    return False


def _work_text(seconds: float, metres: float) -> str:
    return " + ".join(f"{int(round(v))} {unit}" for v, unit in ((seconds, "s"), (metres, "m")) if v)


def hard_from_steps(
    leaves: List[Tuple[Dict[str, Any], int]],
    sport: str = "other",
    athlete: Optional[Dict[str, Any]] = None,
    thresholds: Dict[str, Any] = THRESHOLDS,
) -> Tuple[bool, str]:
    """(hard, reason); rules a-e above.

    The reason names the rule that holds the most work of the qualifying steps
    (with that work, when several rules qualify) and how much work they all add
    up to. They must reach hard_min_work_s
    seconds or hard_min_work_m metres (step value x repeat iterations); a
    qualifying step that ends on the lap button, or any other open end, is
    enough by itself. A distance step's value is meters in every pool
    (status_common.step_distance_m).
    """
    athlete = athlete or {}
    best: Optional[Tuple[float, str]] = None  # highest range below its threshold, for the reason
    parts_by_rule: Dict[str, List[float]] = {}  # rule text -> [seconds, metres], in the workout's order
    seconds = metres = 0.0
    open_ended = False
    valueless = 0  # steps with an intensity target that carries no zone and no low/high values
    for step, times in leaves:
        step_type = step.get("type")
        if step_type in _EASY_STEP_TYPES:
            continue
        if _has_valueless_target(step):
            valueless += 1
        rule: Optional[str] = None
        for prefix, label in (("", ""), ("secondary_", "secondary ")):
            kind = _target_kind(_TARGET_KINDS, step.get(f"{prefix}target_type"))
            zone_number = sc.num(step.get(f"{prefix}target_zone"))
            if kind and zone_number is not None and zone_number >= _HARD_ZONE:
                rule = f"{label}{kind} zone {int(zone_number)}"
                break
        if rule is None:
            for label, kind, mid, unit in step_ranges(step):
                ref = range_reference(kind, sport, unit)
                base = 100.0 if ref == "percent_ftp" else (sc.num(athlete.get(ref)) if ref else None)
                if base:
                    factor_key, words = _RANGE_RULES[cast(str, ref)]  # base is set only when ref is
                    # Rounded so that a range exactly at the threshold counts.
                    ratio = round(mid / base, 4)
                    text = f"{label}{kind} range at {round(ratio * 100)}% of {words}"
                    if ratio >= thresholds[factor_key]:
                        rule = text
                        break
                    if best is None or ratio > best[0]:
                        best = (ratio, text)
                elif step_type == "interval" and times >= 2:
                    why = "swim pace" if sport == "swim" and kind == "pace" else "no threshold"
                    rule = f"{label}{kind} range inside a repeat ({why})"
                    break
        if rule is None:
            continue
        part = parts_by_rule.setdefault(f"{step_type} step {rule}", [0.0, 0.0])
        value = sc.num(step.get("end_condition_value"))
        if step.get("end_condition") == "time" and value is not None:
            seconds += value * times
            part[0] += value * times
        elif step.get("end_condition") == "distance" and value is not None:
            length = (sc.step_distance_m(step) or 0.0) * times
            metres += length
            part[1] += length
        else:
            open_ended = True

    if not parts_by_rule:
        if valueless:
            reason = "intensity unknown: targets without values"
        else:
            reason = f"no step at zone {_HARD_ZONE}+ or at threshold intensity"
        return False, reason + (f"; highest {best[1]}" if best else "")
    min_s, min_m = thresholds["hard_min_work_s"], thresholds["hard_min_work_m"]
    # Seconds and metres are weighed by the two minimums; on a tie the earlier part stays.
    main = max(parts_by_rule, key=lambda r: parts_by_rule[r][0] / min_s + parts_by_rule[r][1] / min_m)
    own = _work_text(*parts_by_rule[main])
    if len(parts_by_rule) > 1 and own:
        main += f" ({own})"
    work = " + ".join(filter(None, (_work_text(seconds, metres), "an open-ended step" if open_ended else ""))) or "0 s"
    if open_ended or seconds >= min_s or metres >= min_m:
        return True, f"{main}; hard work {work}"
    return False, (
        f"{main}, but only {work} of hard work (under {_fmt_threshold(min_s)} s and {_fmt_threshold(min_m)} m)"
    )


def hard_from_name(name: Optional[str]) -> Tuple[bool, str]:
    text = _SOFT_NAME_RE.sub(" ", name or "")
    if _SHAKEOUT_RE.search(text):
        text = _RACE_WORD_RE.sub(" ", text)
    match = _HARD_NAME_RE.search(text)
    if match:
        return True, f"name keyword '{match.group(0)}'"
    return False, "no hard keyword in the name"


def long_check(
    sport: str, minutes: Optional[int], km: Optional[float], thresholds: Dict[str, Any] = THRESHOLDS
) -> Tuple[bool, str]:
    long_min = thresholds["long_min"].get(sport, thresholds["long_min"]["other"])
    if minutes is not None and minutes >= long_min:
        return True, f"{minutes} min >= {_fmt_threshold(long_min)} min ({sport})"
    long_km = thresholds["long_km"].get(sport)
    if long_km is not None and km is not None and km >= long_km:
        return True, f"{km} km >= {_fmt_threshold(long_km)} km ({sport})"
    return False, f"below {_fmt_threshold(long_min)} min" + (
        f" and {_fmt_threshold(long_km)} km" if long_km is not None else ""
    )


def workout_sport(entry: Optional[Dict[str, Any]], curated: Optional[Dict[str, Any]]) -> str:
    e = entry if isinstance(entry, dict) else {}
    c = curated if isinstance(curated, dict) else {}
    return sc.sport_group(e.get("workoutType") or c.get("sport"))


def classify_workout(
    entry: Optional[Dict[str, Any]],
    curated: Optional[Dict[str, Any]],
    thresholds: Dict[str, Any] = THRESHOLDS,
    *,
    athlete: Optional[Dict[str, Any]] = None,
    unavailable: str = "workout details unavailable",
) -> Dict[str, Any]:
    """One planned workout: estimate, class and why.

    entry is the calendar summary (workoutScheduleSummariesScalar item),
    curated upstream's _curate_workout_details() of the workout, or None when
    the details could not be read. Without details the workout is judged like
    an unstructured one (name keywords and the estimate) and `structured` is
    null. athlete holds the thresholds range targets are compared with
    (athlete_thresholds()). "completed" here is Garmin's own link only;
    mark_completed() settles it with the day's activities.
    """
    entry = entry if isinstance(entry, dict) else {}
    cur = curated if isinstance(curated, dict) else None
    # Cleaned before the keyword match: "tem<U+200B>po" reads "tempo" (hard), as the user sees it.
    name = th.name_or_none(entry.get("workoutName")) or th.name_or_none((cur or {}).get("name"))
    sport = workout_sport(entry, cur)
    leaves = list(leaf_steps(cur)) if cur is not None else []
    structured = None if cur is None else bool(leaves)

    seconds = _first_positive(
        entry.get("estimatedDurationInSecs"),
        (cur or {}).get("estimated_duration_seconds"),
        _total_seconds(leaves),
    )
    meters = _first_positive(
        entry.get("estimatedDistanceInMeters"),
        (cur or {}).get("estimated_distance_meters"),
        _sum_distance_m(leaves),
    )
    swum = _rests_counted_as_meters(meters, leaves) if sport == "swim" else None
    minutes = _minutes(seconds)
    km = _km(swum or meters)

    if structured:
        hard, hard_reason = hard_from_steps(leaves, sport, athlete, thresholds)
    else:
        hard, hard_reason = hard_from_name(name)
    long_, long_reason = long_check(sport, minutes, km, thresholds)

    reasons = [r for r, on in ((hard_reason, hard), (long_reason, long_)) if on] or [hard_reason, long_reason]
    if swum:
        reasons.append(f"Garmin's {_km(meters)} km counts the rests' seconds as meters; the steps add up to {km} km")
    if structured is None:
        reasons.insert(0, unavailable)
    return {
        "name": name,
        "sport": sport,
        "km": km,
        "minutes": minutes,
        "class": "hard_or_long" if hard or long_ else "easy",
        "hard": hard,
        "long": long_,
        "structured": structured,
        "reason": "; ".join(reasons),
        "completed": sc.path_int_id(entry.get("associatedActivityId")) is not None,
    }


def mark_completed(
    workouts: List[Dict[str, Any]], entries: List[Dict[str, Any]], activities: List[Dict[str, Any]]
) -> None:
    """Set each classified workout's "completed" with status_common.match_completions.

    Done = linked by Garmin, or an activity of the same sport group on the
    same local date (one activity per workout; "other" sports pair by type
    key, see status_common.completion_sport). entries are the calendar items the workouts
    were classified from, in the same order; activities come from
    completion_activities(). With DONE_BY_SIZE=on the activity must also be of a
    fitting size (status_common.match_sized_completions); without it, one log
    line says when that rule would answer otherwise.
    """
    scheduled = [
        {
            "date": e.get("scheduleDate"),
            "sport": w.get("sport")
            if w.get("sport") in ("run", "bike", "swim")
            else sc.completion_sport(e.get("workoutType")),
            "activity_id": sc.path_int_id(e.get("associatedActivityId")),
            # The calendar's own estimate, else the one the answer shows (from the workout's details).
            "seconds": _first_positive(e.get("estimatedDurationInSecs"), (sc.num(w.get("minutes")) or 0) * 60),
            "meters": _first_positive(e.get("estimatedDistanceInMeters"), (sc.num(w.get("km")) or 0) * 1000),
            "hard": w.get("class") == "hard_or_long",
        }
        for e, w in zip(entries, workouts)
    ]
    if sc.done_by_size():
        matched = sc.match_sized_completions(scheduled, activities)
    else:
        matched = sc.match_completions(scheduled, activities)
        try:
            day = next((d for d in (sc.strict_date(s["date"]) for s in scheduled) if d), None)
            sc.log_size_difference(day, matched, sc.match_sized_completions(scheduled, activities))
        except Exception as exc:  # noqa: BLE001 - the answer is made; the comparison never fails it
            sc.log_soft_failure(sc.log, "done by size: the comparison failed", exc)
    for w, done in zip(workouts, matched):
        w["completed"] = bool(done)
